import re
import shutil
import subprocess
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel

from . import db, llm, pipeline, proc, render, share, visual, worker, youtube
from .config import CLAUDE, PYTHON, hms


@asynccontextmanager
async def lifespan(_):
    worker.start()
    try:
        share.start(app)
    except Exception as e:  # this computer can still use the app
        print("other devices cannot connect:", e, flush=True)
    yield
    share.stop()
    proc.stop_all()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def guard(request: Request, call_next):
    """Other websites open in the browser must not be able to use this server, and other devices need the password."""
    host, origin, path = request.headers.get("host", ""), request.headers.get("origin"), request.url.path
    outside = request.scope.get("from_outside", False)
    if (origin and origin != f"http://{host}") or (not outside and host.rsplit(":", 1)[0] not in ("127.0.0.1", "localhost")):
        return JSONResponse({"detail": "Not allowed"}, 403)
    if outside and path not in ("/", "/api/login"):
        if not share.valid_session(request.cookies.get("session")):
            return JSONResponse({"detail": "Please log in."}, 401)
        if path.startswith("/api/share"):
            return JSONResponse({"detail": "This can only be changed on the computer with Video Report."}, 403)
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data:; "
        "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


class Login(BaseModel):
    password: str


@app.post("/api/login")
def login(data: Login, request: Request):
    if share.blocked(request.client.host):
        raise HTTPException(429, "Too many wrong passwords. Try again in 15 minutes.")
    if not share.right_password(request.client.host, data.password):
        raise HTTPException(401, "Wrong password.")
    response = JSONResponse({"ok": True})
    response.set_cookie("session", share.new_session(), max_age=share.DAYS * 86400, httponly=True, samesite="lax")
    return response


class Share(BaseModel):
    on: bool
    new_password: bool = False


@app.get("/api/share")
def sharing():
    return share.view()


@app.post("/api/share")
def change_sharing(change: Share):
    try:
        if change.new_password:
            state = share.load()
            share.new_password(state)
            share.save(state)
        share.turn_on(app) if change.on else share.turn_off()
    except share.Refused as e:
        raise HTTPException(409, str(e))
    return share.view()


class NewJob(BaseModel):
    url: str
    better: bool = False


def get_job(job_id):
    job = db.one("select * from jobs where id=?", job_id)
    if not job:
        raise HTTPException(404, "This video is not in the history.")
    return job


def view(job):
    tasks = {t["kind"]: {k: t[k] for k in ("status", "stage", "detail", "frac", "error", "retry_at")}
             for t in db.q("select * from tasks where job_id=?", job["id"])}
    return {**{k: job[k] for k in ("id", "url", "video_id", "quality", "title", "channel", "duration", "created_at")},
            "has_transcript": bool(db.one("select 1 from steps where job_id=? and key='transcript'", job["id"])), "tasks": tasks}


@app.get("/")
def page():
    return FileResponse(Path(__file__).with_name("index.html"), headers={"Cache-Control": "no-cache"})


@app.get("/api/jobs")
def jobs():
    return [view(j) for j in db.q("select * from jobs order by created_at desc")]


@app.post("/api/jobs")
def add(new: NewJob):
    vid = youtube.video_id(new.url)
    if not vid:
        raise HTTPException(400, "That is not a link to a YouTube video.")
    quality = "better" if new.better else "normal"
    same = db.one("select j.id from jobs j join tasks t on t.job_id=j.id where j.video_id=? and j.quality=? "
                  "and t.kind='report' and t.status in ('queued','running','waiting')", vid, quality)
    job_id = same["id"] if same else db.add_job(f"https://www.youtube.com/watch?v={vid}", vid, quality)
    worker.wake.set()
    return {"id": job_id}


@app.get("/api/jobs/{job_id}")
def detail(job_id: str):
    return view(get_job(job_id))


@app.delete("/api/jobs/{job_id}")
def delete(job_id: str):
    get_job(job_id)
    worker.delete(job_id)
    return {"ok": True}


@app.post("/api/jobs/{job_id}/retry")
def retry(job_id: str):
    get_job(job_id)
    db.q("update tasks set status='queued', error='', retry_at=null where job_id=? and status in ('failed','waiting','needs_file')",
         job_id)
    worker.wake.set()
    return {"ok": True}


@app.put("/api/jobs/{job_id}/file")
async def upload(job_id: str, name: str, request: Request):
    get_job(job_id)
    task = db.one("select status from tasks where job_id=? and kind='report'", job_id)
    if task["status"] not in ("needs_file", "failed"):
        raise HTTPException(409, "This job does not need a file.")
    suffix = re.sub(r"[^a-z0-9.]", "", Path(name).suffix.lower())[:6] or ".bin"
    path = worker.folder(job_id) / f"upload{suffix}"
    with open(path, "wb") as f:
        async for part in request.stream():
            f.write(part)
    _, sound, _ = await run_in_threadpool(proc.output, ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                                                        "stream=index", "-of", "csv=p=0", path])
    if not sound.strip():
        path.unlink()
        raise HTTPException(400, "There is no sound in this file. Drop in an audio or video file.")
    db.q("delete from steps where job_id=? and (key='asr-plan' or key like 'asr:%')", job_id)
    db.update("jobs", job_id, file=str(path), title=get_job(job_id)["title"] or Path(name).stem)
    db.add_task(job_id, "report")
    worker.wake.set()
    return {"ok": True}


@app.post("/api/jobs/{job_id}/translate")
def translate(job_id: str):
    if not view(get_job(job_id))["has_transcript"]:
        raise HTTPException(409, "There is no transcript yet.")
    task = db.one("select status from tasks where job_id=? and kind='translate'", job_id)
    if not task or task["status"] == "failed":
        db.add_task(job_id, "translate")
        worker.wake.set()
    return {"ok": True}


@app.get("/api/jobs/{job_id}/transcript")
def transcript(job_id: str):
    get_job(job_id)
    data = db.get_step(job_id, "transcript")
    if not data:
        raise HTTPException(409, "There is no transcript yet.")
    translated = {r["t"]: r["en"] for part in db.steps(job_id, "translation:").values() for r in part}
    rows = pipeline.to_lines(data["segments"], max_sec=35, max_chars=600)
    return {"source": data["source"], "rows": [{"t": int(r["t"]), "time": hms(r["t"]), "ru": r["x"], "en": translated.get(r["t"], "")}
                                               for r in rows]}


def finished(job_id):
    job = get_job(job_id)
    if db.get_step(job_id, "sections") is None:
        raise HTTPException(409, "The report is not finished yet.")
    return job


@app.get("/api/jobs/{job_id}/report")
def report(job_id: str):
    md = render.markdown(finished(job_id))
    html, toc = render.html(md)
    return {"markdown": md, "html": html, "toc": toc, "is_interview": db.get_step(job_id, "bounds")["is_interview"]}


@app.get("/api/jobs/{job_id}/visual")
def visuals(job_id: str):
    return visual.view(finished(job_id))


@app.post("/api/jobs/{job_id}/visual")
def make_visuals(job_id: str):
    finished(job_id)
    if not db.get_step(job_id, "bounds")["is_interview"]:
        raise HTTPException(409, "Only an interview has questions to practise.")
    task = db.one("select status from tasks where job_id=? and kind='visual'", job_id)
    if not task or task["status"] in ("failed", "done"):
        db.add_task(job_id, "visual")
        worker.wake.set()
    return {"ok": True}


@app.get("/api/jobs/{job_id}/report.md")
def download(job_id: str):
    job = finished(job_id)
    name = re.sub(r"[^\w -]+", "", job["title"] or "report").strip()[:80] or "report"
    return PlainTextResponse(render.markdown(job), media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": f"attachment; filename=\"report.md\"; filename*=UTF-8''{quote(name)}.md"})


@app.get("/api/health")
def health(deep: bool = False):
    """What this process can really reach. In the background that is not the same as from a terminal."""
    def version(*cmd):
        try:
            code, stdout, stderr = proc.output(cmd, timeout=60)
            text = (stdout or stderr).strip().splitlines()
            return {"ok": code == 0, "info": text[0][:120] if text else "", "path": shutil.which(cmd[0]) or cmd[0]}
        except (OSError, subprocess.TimeoutExpired) as e:
            return {"ok": False, "info": str(e)[:200]}

    out = {"claude": version(CLAUDE, "--version"), "yt-dlp": version(PYTHON, "-m", "yt_dlp", "--version"),
           "ffmpeg": version("ffmpeg", "-version"), "ffprobe": version("ffprobe", "-version"), "deno": version("deno", "--version"),
           "whisper": version(PYTHON, "-m", "app.speech", "--device")}
    if deep:
        try:
            began = time.time()
            r = llm.self_test()
            # "none" = no API key anywhere, so the subscription login was used
            out["claude login"] = {"ok": r["api_key_source"] in (None, "none"),
                                   "info": f"{r['model']}, API key: {r['api_key_source']}, {time.time() - began:.0f} s"}
        except Exception as e:
            out["claude login"] = {"ok": False, "info": f"{type(e).__name__}: {e}"[:300]}
    return {"ok": all(v["ok"] for v in out.values()), "checks": out}
