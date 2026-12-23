"""Code on screen: fetch short pieces of the video, pick distinct frames, let Claude read the code. Optional."""
import json
import shutil
import subprocess

import numpy as np

from . import db, llm, proc, youtube
from .config import hms, parse_hms
from .pipeline import STR, arr, obj

MAX_RANGE = 480   # seconds looked at per piece of code
MAX_FRAMES = 6


def has_video(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=codec_name:stream_disposition=attached_pic", "-of", "json", path], capture_output=True, text=True)
    streams = json.loads(r.stdout or "{}").get("streams") or []
    return bool(streams) and not (streams[0].get("disposition") or {}).get("attached_pic")


def groups(questions, answers, duration):
    """Questions about the same code share one time range: [(from, to, [question ids])]"""
    spans = []
    for x in questions:
        a = answers.get(f"answer:{x['id']}") or {}
        s, e = parse_hms(a.get("screen_from") or ""), parse_hms(a.get("screen_to") or "")
        if s is None:
            continue
        s = max(0, s - 5)
        e = min(max(e or 0, s + 40), s + MAX_RANGE, duration)
        if e > s:
            spans.append((s, e, x["id"]))
    out = []
    for s, e, qid in sorted(spans):
        if out and s < out[-1][1] and e - out[-1][0] <= MAX_RANGE:
            out[-1][1] = max(out[-1][1], e)
            out[-1][2].append(qid)
        else:
            out.append([s, e, [qid]])
    return out


def pick(folder, count=MAX_FRAMES):
    """Keep frames that differ from the last kept one, then spread them evenly."""
    kept, last = [], None
    for path in sorted(folder.glob("*.jpg")):
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vf", "scale=96:54,format=gray", "-f", "rawvideo", "-"],
                             capture_output=True).stdout
        img = np.frombuffer(raw, np.uint8).astype(np.int16)
        if last is None or len(img) != len(last) or np.mean(np.abs(img - last) > 24) > 0.03:
            kept.append(path)
            last = img
    if len(kept) > count:
        kept = [kept[round(i * (len(kept) - 1) / (count - 1))] for i in range(count)]
    return kept


def read(ctx, group, folder, upload):
    start, end, _ = group
    work = folder / f"screen-{int(start)}"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    try:
        if upload:
            source, seek = upload, ["-ss", str(start), "-t", str(end - start)]
        else:
            youtube.ytdlp(ctx.id, "-f", "bv*[height<=1080][vcodec^=avc1]/bv*[height<=1080]/b", "--download-sections",
                          f"*{int(start)}-{int(end)}", "-o", work / "clip.%(ext)s", ctx.job["url"], timeout=900)
            source, seek = next(p for p in work.glob("clip.*") if p.suffix != ".part"), []
        code, _, err = proc.run(ctx.id, ["ffmpeg", "-nostdin", "-v", "error", *seek, "-i", source, "-vf",
                                         "fps=1/5,scale='min(1600,iw)':-2", "-q:v", "3", work / "%04d.jpg"], timeout=600)
        shots = pick(work)
        if not shots:
            raise RuntimeError("no frames: " + err[-200:])
        return llm.ask(ctx.id, f"""These {len(shots)} frames were taken in order from the video between {hms(start)} and \
{hms(end)}. Copy the source code or SQL that is visible on screen.
- Copy exactly what you can read, bugs included. Do not fix, complete or guess. Write [unreadable] for parts you cannot read.
- If the code scrolls or changes, join the frames into the fullest version; list a clearly different file separately.
- found: false if no code is visible (faces, slides without code, chat). Then snippets is empty.""",
                       "(the frames are attached)",
                       obj(found={"type": "boolean"}, snippets=arr(obj(name=STR, language=STR, code=STR, notes=STR))),
                       images=shots)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def add_code(ctx, questions, folder, upload, duration):
    """Never raises for its own problems: the report is finished without the code then."""
    todo = groups(questions, db.steps(ctx.id, "answer:"), duration)
    if upload and not has_video(upload):
        return
    for i, g in enumerate(todo):
        ctx.stage("Reading code on screen", f"{i} of {len(todo)}", i / len(todo))
        key = f"screen:{int(g[0]):06d}"
        if db.get_step(ctx.id, key):
            continue
        try:
            result = read(ctx, g, folder, upload)
        except (proc.Cancelled, llm.UsageLimit, llm.LoginNeeded):
            raise
        except Exception as e:
            print(f"code on screen {hms(g[0])}: {e}", flush=True)
            result = {"found": False, "snippets": [], "error": str(e)[:300]}
        db.put_step(ctx.id, key, {**result, "from": g[0], "to": g[1], "questions": g[2]})
