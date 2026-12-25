"""One background thread that works through the queue, one task at a time."""
import json
import os
import shutil
import subprocess
import threading
import time
import traceback

from . import db, frames, llm, pipeline, proc, speech, visual, youtube
from .config import MAC, MEDIA, PYTHON, WHISPER, WINDOWS, hms

wake = threading.Event()


def folder(job_id):
    path = MEDIA / job_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def start():
    db.q("update tasks set status='queued' where status='running'")  # we were restarted in the middle
    known = {r["id"] for r in db.q("select id from jobs")}
    for path in MEDIA.iterdir():
        if path.name not in known:
            shutil.rmtree(path, ignore_errors=True)
    threading.Thread(target=loop, daemon=True, name="worker").start()


def loop():
    while not proc.stopping.is_set():
        task = db.one("select * from tasks where status='queued' or (status='waiting' and retry_at<=?) "
                      "order by created_at limit 1", time.time())
        if not task:
            wake.wait(5)
            wake.clear()
            continue
        work(task)


def work(task):
    job = db.one("select * from jobs where id=?", task["job_id"])
    ctx = pipeline.Ctx(job, task["id"])

    def finish(status, error="", **more):
        db.update("tasks", task["id"], status=status, error=error, finished_at=time.time(), **more)

    db.update("tasks", task["id"], status="running", error="", retry_at=None)
    awake = keep_awake()
    try:
        if task["kind"] == "translate":
            pipeline.translate(ctx, db.get_step(job["id"], "transcript"))
        elif task["kind"] == "visual":
            visual.make(ctx)
        else:
            transcript = ctx.cached("transcript", lambda: get_transcript(ctx))
            job = ctx.job = db.one("select * from jobs where id=?", job["id"])
            pipeline.report(ctx, transcript, lambda questions: frames.add_code(
                ctx, questions, folder(job["id"]), job["file"], transcript["duration"]))
            shutil.rmtree(MEDIA / job["id"], ignore_errors=True)  # audio is only needed until here
            if db.get_step(job["id"], "bounds")["is_interview"]:  # the report can be read while the pictures are made
                db.add_task(job["id"], "visual")
        finish("done", stage="Done", detail="", frac=1)
    except proc.Cancelled:
        if not proc.stopping.is_set():
            shutil.rmtree(MEDIA / job["id"], ignore_errors=True)
    except youtube.NeedsFile as e:
        finish("needs_file", str(e))
    except llm.UsageLimit as e:
        again = max(e.reset_at + 60 if e.reset_at else 0, time.time() + 600) if e.reset_at else time.time() + 1800
        finish("waiting", f"Claude usage limit reached. Everything so far is saved and the job continues by itself. ({e})",
               retry_at=again)
    except Exception as e:
        if proc.stopping.is_set():
            return
        traceback.print_exc()
        finish("failed", str(e)[:600] or type(e).__name__)
    finally:
        awake()


def keep_awake():
    """The computer does not go to sleep by itself until the returned function is called."""
    if MAC:
        return subprocess.Popen(["caffeinate", "-ims", "-w", str(os.getpid())]).terminate
    if WINDOWS:
        import ctypes
        state = ctypes.windll.kernel32.SetThreadExecutionState  # counts for this thread, so call both from the same one
        continuous, system_required = 0x80000000, 1
        state(ctypes.c_uint(continuous | system_required))
        return lambda: state(ctypes.c_uint(continuous))
    return lambda: None


def get_transcript(ctx):
    job, path = ctx.job, folder(ctx.id)
    if not job["file"]:
        ctx.stage("Checking the video")
        youtube.update(ctx.id)
        meta = ctx.cached("meta", lambda: slim(youtube.info(ctx.id, job["url"])))
        db.update("jobs", ctx.id, title=meta["title"], channel=meta["channel"], duration=meta["duration"])
        ctx.stage("Looking for Russian captions")
        found = youtube.captions(ctx.id, job["url"], meta, path, allow_auto=job["quality"] == "normal")
        if found:
            return {**found, "duration": meta["duration"] or found["segments"][-1]["e"]}
        ctx.stage("Downloading the audio")
        audio = youtube.audio(ctx.id, job["url"], path, lambda f: ctx.stage("Downloading the audio", f"{f:.0%}", f))
    else:
        audio = job["file"]
    return transcribe(ctx, audio, WHISPER[job["quality"]])


def slim(meta):
    def ru(tracks):
        return {k: 1 for k in tracks or {} if k.startswith("ru")}
    return {**{k: meta.get(k) for k in ("title", "channel", "duration", "language")},
            "subtitles": ru(meta.get("subtitles")), "automatic_captions": ru(meta.get("automatic_captions"))}


def transcribe(ctx, audio, model):
    ctx.stage("Transcribing", "loading the model")
    plan = db.get_step(ctx.id, "asr-plan")
    done = len(db.q("select 1 from steps where job_id=? and key like 'asr:%'", ctx.id)) if plan else 0
    state = dict(plan or {})

    def line(text):
        try:
            ev = json.loads(text)
        except ValueError:
            return
        if "windows" in ev:
            state.update(ev)
            db.put_step(ctx.id, "asr-plan", ev)
        elif "note" in ev:
            ctx.stage("Transcribing", ev["note"])
        elif "i" in ev:
            db.put_step(ctx.id, f"asr:{ev['i']:06d}", {"segments": ev["segments"], "redone": ev["redone"]})
            total = state["duration"]
            ctx.stage("Transcribing", f"{hms(ev['to'])} of {hms(total)}", min(ev["to"] / total, 1))

    request = json.dumps({"audio": str(audio), "model": model, "windows": state.get("windows"), "done": done})
    code, _, err = proc.run(ctx.id, [PYTHON, "-m", "app.speech"], input=request, on_line=line)
    if code:
        raise RuntimeError("Transcription failed: " + (err.strip().splitlines() or ["no output"])[-1][:400])
    if not ctx.job["duration"]:
        db.update("jobs", ctx.id, duration=state["duration"])
    parts = db.steps(ctx.id, "asr:").values()
    segments = [s for p in parts for s in p["segments"]]
    if not segments:
        raise RuntimeError("No speech was found in this audio.")
    if len(list(parts)) >= 3 and speech.is_loop([s["x"] for s in segments[:3]]) and len(segments) <= 3:
        raise RuntimeError("The transcript is only repeated text. Try the better quality option.")
    return {"segments": segments, "duration": state["duration"], "source": model.split("/")[-1],
            "unclear": sum(p["redone"] == 3 for p in parts)}


def delete(job_id):
    proc.cancel(job_id)
    db.q("delete from jobs where id=?", job_id)
    shutil.rmtree(MEDIA / job_id, ignore_errors=True)
