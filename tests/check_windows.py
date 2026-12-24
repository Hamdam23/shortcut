"""Uses the installed app on a real Windows machine: python tests\\check_windows.py [recording]
Nobody is logged in to Claude there, so a job has to stop with that message after the transcript is finished."""
import ctypes
import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path.home() / ".video-report"
PYTHON = ROOT / "python" / "python.exe"
failed = []


def check(name, ok, info=""):
    print("  ok  " if ok else " FAIL ", name, "-", info, flush=True)
    if not ok:
        failed.append(name)


def api(path, data=None, method=None):
    url = f"http://127.0.0.1:{(ROOT / 'port').read_text()}{path}"
    with urllib.request.urlopen(urllib.request.Request(url, data, method=method), timeout=200) as r:
        body = r.read()
        return json.loads(body) if "json" in r.headers["Content-Type"] else body.decode()


def db(sql, *args):
    con = sqlite3.connect(ROOT / "data" / "app.db", timeout=20)
    try:
        with con:
            return con.execute(sql, args).fetchall()
    finally:
        con.close()


def launch():
    subprocess.run([PYTHON, "-s", "-m", "app.launch", "--no-page"], cwd=ROOT, check=True)
    return int((ROOT / "pid").read_text())


def programs(text):
    """Running programs that have this text in their command line."""
    out = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' } "
                          "| ForEach-Object { $_.CommandLine }"], capture_output=True, text=True).stdout
    return [line for line in out.splitlines() if text in line]


def new_job(sound):
    """As if YouTube had refused the download."""
    job = uuid.uuid4().hex[:10]
    db("insert into jobs(id,url,video_id,quality,created_at) values(?,'https://www.youtube.com/watch?v=xxxxxxxxxxx','xxxxxxxxxxx','normal',?)",
       job, time.time())
    db("insert into tasks(job_id,kind,status,created_at) values(?,'report','needs_file',?)", job, time.time())
    api(f"/api/jobs/{job}/file?name=%D0%B7%D0%B0%D0%BF%D0%B8%D1%81%D1%8C.wav", sound, "PUT")
    return job


def wait(job, done, seconds=240):
    end = time.time() + seconds
    while time.time() < end:
        task = api(f"/api/jobs/{job}")["tasks"]["report"]
        if done(task):
            return task
        time.sleep(0.2)
    raise SystemExit(f"Nothing happened: {task}")


def parts(job):
    return len(db("select 1 from steps where job_id=? and key like 'asr:%'", job))


health = api("/api/health?deep=1")["checks"]
for name, c in health.items():
    if name == "claude login":
        check("claude starts and says that nobody is logged in", "not logged in" in c["info"], c["info"])
    else:
        check(name, c["ok"], c["info"])
check("page", "Video Report" in api("/"))
check("one app, however often the icon is used", launch() == launch() and len(programs("--log")) == 1, str(programs("--log")))
for kind in ("Desktop", "Programs", "Startup"):
    folder = subprocess.run(["powershell", "-NoProfile", "-Command", f"[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
                             f"[Environment]::GetFolderPath('{kind}')"], capture_output=True, text=True, encoding="utf-8").stdout.strip()
    check(f"icon in {kind}", (Path(folder) / "Video Report.lnk").exists(), folder)

old = int((ROOT / "pid").read_text())
subprocess.run(["taskkill", "/F", "/T", "/PID", str(old)], check=True, capture_output=True)
time.sleep(1)
os.startfile(Path(folder) / "Video Report.lnk")  # the same as a double click, on the one that opens no browser
for _ in range(100):
    time.sleep(0.3)
    if len(programs("--log")) == 1 and int((ROOT / "pid").read_text()) != old:
        break
time.sleep(3)
check("the icon starts the app", len(programs("--log")) == 1 and "Video Report" in api("/"), str(programs("--log")))




def status(url, data=None):
    request = urllib.request.Request(url, json.dumps(data).encode() if data else None, {"Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except OSError:
        return "closed"


def share(on):
    url = f"http://127.0.0.1:{(ROOT / 'port').read_text()}/api/share"
    request = urllib.request.Request(url, json.dumps({"on": on}).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=90) as r:
        return json.load(r)


s = share(True)
check("opens for other devices", s["on"] and s["urls"] and s["code"].startswith("data:image/svg"), str(s["urls"]))
url = s["urls"][0]
check("they need the password", (status(url), status(url + "/api/jobs"), status(url + "/api/login", {"password": "wrong"}),
                                 status(url + "/api/login", {"password": s["password"]})) == (200, 401, 401, 200))
rule = subprocess.run(["netsh", "advfirewall", "firewall", "show", "rule", "name=Video Report", "verbose"], capture_output=True).stdout.decode("oem")
check("Windows lets them in, only from the home network", "LocalSubnet" in rule and "pythonw.exe" in rule and rule.count("Rule Name") == 1, rule)
subprocess.run(["taskkill", "/F", "/T", "/PID", (ROOT / "pid").read_text()], check=True, capture_output=True)
time.sleep(1)
launch()
check("stays open after a restart", status(url) == 200, url)
share(False)
time.sleep(1)
check("closed again when turned off", status(url) == "closed")

if len(sys.argv) > 1:
    import ctranslate2, onnxruntime  # noqa: E401, F401
    kernel, name = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.create_unicode_buffer(500)
    kernel.GetModuleHandleW.restype = ctypes.c_void_p
    kernel.GetModuleFileNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint]
    kernel.GetModuleFileNameW(kernel.GetModuleHandleW("msvcp140.dll"), name, 500)
    check("brings its own C++ runtime", name.value.lower().startswith(str(ROOT / "python").lower()), name.value)

    sound = Path(sys.argv[1]).read_bytes()
    job = new_job(sound)
    task = wait(job, lambda t: t["status"] == "failed")
    rows = api(f"/api/jobs/{job}/transcript")["rows"]
    check("transcript of a dropped file", len(rows) > 1, f"{len(rows)} rows, last at {rows[-1]['time']}: {rows[0]['ru'][:80]}")
    check("then stops because nobody is logged in", "not logged in" in task["error"], task["error"])

    long = ROOT / "long.wav"
    subprocess.run([ROOT / "bin" / "ffmpeg.exe", "-v", "error", "-y", "-stream_loop", "8", "-i", sys.argv[1], long], check=True)
    job = new_job(long.read_bytes())
    wait(job, lambda t: parts(job) >= 3 or t["status"] == "failed")
    before = db("select key, value, rowid from steps where job_id=? and key like 'asr:%' order by key", job)
    subprocess.run(["taskkill", "/F", "/T", "/PID", (ROOT / "pid").read_text()], check=True, capture_output=True)
    time.sleep(1)
    check("nothing is left running after a crash", not programs("app.speech") and not programs("--log"))
    launch()
    wait(job, lambda t: t["status"] == "failed")
    after = db("select key, value, rowid from steps where job_id=? and key like 'asr:%' order by key", job)
    check("continues after a crash and repeats nothing", after[:len(before)] == before and len(after) > len(before),
          f"{len(before)} parts before, {len(after)} at the end")

    job = new_job(long.read_bytes())
    wait(job, lambda t: parts(job) >= 1 or t["status"] == "failed")
    check("is transcribing", len(programs("app.speech")) == 1)
    api(f"/api/jobs/{job}", method="DELETE")
    time.sleep(3)
    check("delete stops the work and removes the file", not programs("app.speech") and not (ROOT / "data" / "media" / job).exists())
    os.remove(long)
if failed:
    sys.exit("\nFailed: " + ", ".join(failed))
