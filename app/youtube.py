"""Everything that talks to YouTube, always through yt-dlp."""
import json
import re
import sys
import time

from . import proc
from .config import HOME

STAMP = HOME / "ytdlp-updated"


class NeedsFile(Exception):
    """YouTube will not give us the video: the user has to drop in a file."""


REFUSALS = [
    (r"confirm you.?re not a bot|Sign in to confirm that|LOGIN_REQUIRED",
     "YouTube asked this server to sign in to prove it is not a bot. It often does that to servers in data centres."),
    (r"confirm your age|age.restricted", "This video is age-restricted, so YouTube wants a sign-in."),
    (r"Private video|video is private", "This video is private."),
    (r"members.only|Join this channel", "This video is for channel members only."),
    (r"not available in your country|blocked it in your country", "This video is blocked in your country."),
    (r"Premieres in|live event will begin", "This video has not started yet."),
    (r"Video unavailable|has been removed|account.*terminated", "YouTube says this video is unavailable."),
    (r"HTTP Error 403|HTTP Error 429|Too Many Requests", "YouTube refused the download (too many requests or blocked)."),
    (r"Sign in", "YouTube asked for a sign-in."),
]


def video_id(url):
    m = re.match(r"^(?:https?://)?(?:www\.|m\.|music\.)?"
                 r"(?:youtube\.com/(?:watch\?(?:[^#]*&)?v=|live/|shorts/|embed/)|youtu\.be/)"
                 r"([\w-]{11})(?![\w-])", (url or "").strip())
    return m and m.group(1)


def explain(stderr):
    """Turn yt-dlp's stderr into the right exception."""
    errors = [l for l in stderr.splitlines() if l.startswith("ERROR")]
    text = "\n".join(errors) or stderr
    for pattern, message in REFUSALS:
        if re.search(pattern, text, re.I):
            return NeedsFile(message + " I did not try to get around it. Drop in an audio or video file instead.")
    if re.search(r"Failed to resolve|Unable to connect|Connection (refused|reset)|timed out|Network is unreachable", text, re.I):
        return RuntimeError("The server could not reach YouTube. Check its internet connection and try again.")
    last = (errors or stderr.strip().splitlines() or ["unknown error"])[-1]
    return RuntimeError("yt-dlp failed: " + last[:250])


def update(job_id, force=False):
    """YouTube changes often, so refresh yt-dlp once a day. A failed update is not fatal."""
    if not force and STAMP.exists() and time.time() - STAMP.stat().st_mtime < 86400:
        return
    try:
        code, _, err = proc.run(job_id, [sys.executable, "-m", "pip", "install", "-qU", "yt-dlp[default,deno]"], timeout=300)
        if code == 0:
            STAMP.touch()
        else:
            print("yt-dlp update failed:", err[-300:], flush=True)
    except TimeoutError as e:
        print("yt-dlp update failed:", e, flush=True)


def ytdlp(job_id, *args, on_line=None, timeout=7200):
    cmd = [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist", *args]
    code, out, err = proc.run(job_id, cmd, on_line=on_line, timeout=timeout)
    if code:
        e = explain(err)
        if isinstance(e, NeedsFile):
            raise e
        # An outdated yt-dlp is the usual reason: update once and try again.
        update(job_id, force=True)
        code, out, err = proc.run(job_id, cmd, on_line=on_line, timeout=timeout)
        if code:
            raise explain(err)
    return out


def info(job_id, url):
    return json.loads(ytdlp(job_id, "-J", "--skip-download", url, timeout=300))


def pick_captions(meta, allow_auto=True):
    """(language key, is_auto) of the best Russian caption track, or None."""
    human = [k for k in meta.get("subtitles") or {} if re.match(r"ru(-|$)", k)]
    if human:
        return sorted(human, key=len)[0], False
    auto = meta.get("automatic_captions") or {}
    if allow_auto:
        if "ru-orig" in auto:
            return "ru-orig", True
        # Plain "ru" can be a machine translation of another language: only trust it for Russian videos.
        if "ru" in auto and (meta.get("language") or "").startswith("ru"):
            return "ru", True
    return None


def parse_json3(data):
    out = []
    for ev in data.get("events", []):
        text = " ".join("".join(s.get("utf8", "") for s in ev.get("segs") or []).split())
        if text:
            t = ev.get("tStartMs", 0) / 1000
            out.append({"t": t, "e": t + ev.get("dDurationMs", 0) / 1000, "x": text})
    for a, b in zip(out, out[1:]):  # rolling auto captions overlap
        a["e"] = min(a["e"], b["t"]) if b["t"] > a["t"] else a["e"]
    return out


def captions(job_id, url, meta, folder, allow_auto):
    """Russian captions as segments, or None if there are none worth using."""
    pick = pick_captions(meta, allow_auto)
    if not pick:
        return None
    lang, auto = pick
    try:
        ytdlp(job_id, "--skip-download", "--write-auto-subs" if auto else "--write-subs", "--sub-langs", lang,
              "--sub-format", "json3", "-o", folder / "subs", url, timeout=300)
        path = next(folder.glob("subs*.json3"), None)
        segs = parse_json3(json.loads(path.read_text("utf-8"))) if path else []
    except (RuntimeError, NeedsFile, ValueError) as e:
        print("captions failed, using audio:", e, flush=True)
        return None
    if not segs or segs[-1]["e"] < 0.8 * (meta.get("duration") or 0):
        return None  # empty or incomplete track
    return {"segments": segs, "source": f"YouTube {'automatic ' if auto else ''}captions ({lang})"}


def audio(job_id, url, folder, on_progress):
    done = next((p for p in folder.glob("audio.*") if p.suffix not in (".part", ".ytdl")), None)
    if done:
        return done

    def line(text):
        if text.startswith("PROG "):
            try:
                got, total = (float(x) if x != "NA" else 0 for x in text.split()[1:3])
                on_progress(got / total if total else 0)
            except ValueError:
                pass

    ytdlp(job_id, "-f", "bestaudio[ext=m4a]/bestaudio/best", "--newline", "--progress-template",
          "PROG %(progress.downloaded_bytes)s %(progress.total_bytes,progress.total_bytes_estimate)s",
          "-o", folder / "audio.%(ext)s", url, on_line=line)
    return next(p for p in folder.glob("audio.*") if p.suffix not in (".part", ".ytdl"))
