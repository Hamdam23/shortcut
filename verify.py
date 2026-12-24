#!/usr/bin/env python3
"""The real test, through the running service: sudo ./verify.py
Uses the finished report if there is one, otherwise it creates it first."""
import json
import random
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

VIDEO = "Lyw2rz4m-Nw"
ROOT = Path("/opt/video-report")
SETTINGS = dict(line.split("=", 1) for line in Path("/etc/video-report.env").read_text().splitlines() if "=" in line)
URL, PUBLIC = f"http://127.0.0.1:{SETTINGS['PORT']}", f"https://{SETTINGS['DOMAIN']}"
failed = []


def api(path, data=None):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(URL + "/api" + path, body, {"Content-Type": "application/json", "Authorization": "Bearer " + SETTINGS["APP_PASSWORD"]})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.load(r)


def check(name, ok, info=""):
    print(" ok  " if ok else "FAIL ", name, "-", info, flush=True)
    if not ok:
        failed.append(name)


def sec(t):
    h, m, s = map(int, t.split(":"))
    return h * 3600 + m * 60 + s


def words(text):
    return [w for w in re.findall(r"\w+", text.lower()) if len(w) > 2]


state = subprocess.run(["systemctl", "is-active", "video-report"], capture_output=True, text=True).stdout.strip()
check("runs as a service", state == "active", state)
try:
    with urllib.request.urlopen(PUBLIC, timeout=20) as r:
        check("public address", b"Video Report" in r.read(), PUBLIC)
except OSError as e:
    check("public address", False, f"{PUBLIC}: {e}")
for name, c in api("/health?deep=1")["checks"].items():
    check(name, c["ok"], c["info"])

job = next((j for j in api("/jobs") if j["video_id"] == VIDEO), None)
job_id = job["id"] if job else api("/jobs", {"url": f"https://www.youtube.com/watch?v={VIDEO}"})["id"]
if job and job["tasks"]["report"]["status"] in ("failed", "needs_file"):
    api(f"/jobs/{job_id}/retry", {})  # finished steps are kept
last, began = "", time.time()
while True:
    try:
        task = api(f"/jobs/{job_id}")["tasks"]["report"]
    except urllib.error.URLError:  # restarting
        time.sleep(5)
        continue
    now = f"{task['status']}: {task['stage']} {task['detail']} {task['error']}".strip()
    if now != last:
        print(f"  {int(time.time() - began) // 60:3d} min  {now}", flush=True)
        last = now
    if task["status"] == "done":
        break
    if task["status"] in ("failed", "needs_file"):
        sys.exit(f"\nStopped. Open {PUBLIC} to retry or to drop in a file.")
    time.sleep(5)

md = api(f"/jobs/{job_id}/report")["markdown"]
rows = api(f"/jobs/{job_id}/transcript")["rows"]
out = Path(f"report-{VIDEO}.md").resolve()
out.write_text(md)

check("transcript reaches the end", rows[-1]["t"] >= sec("2:20:00"), f"last line at {rows[-1]['time']}, expected about 2:24:00")
m = re.search(r"^- Interview: \[([\d:]+)\]\S+ to \[([\d:]+)\]", md, re.M)
check("interview found", bool(m) and abs(sec(m[1]) - 23 * 60) <= 300 and abs(sec(m[2]) - 81 * 60) <= 300,
      f"{m[1]} to {m[2]}, expected about 0:23 to 1:21" if m else "not recognised as an interview")
questions = re.findall(r"^### Q\d+\. \[([\d:]+)\]\S+ (.*?)\n(.*?)(?=^##)", md, re.M | re.S)
review = [(t, q) for t, q, text in questions if sec("0:28:00") <= sec(t) <= sec("0:45:00")
          and re.search("birthday", q + text, re.I) and "500" in q + text]
check("BirthdayJob code review", bool(review), "; ".join(f"{t} {q}" for t, q in review[:3]) or "not found at about 0:33")
check("code read from the screen", "**Code on screen**" in md, "optional: the report is complete without it")
check("audio deleted", not (ROOT / "data/media" / job_id).exists(), "nothing left in data/media")

print("\n5 random questions against the transcript:")
for t, q, text in random.sample(questions, min(5, len(questions))):
    ru = re.search(r"\*\*In Russian:\*\* (.*)", text)[1]
    i = max((k for k, r in enumerate(rows) if r["t"] <= sec(t)), default=0)
    said = " ".join(r["ru"] for r in rows[i:i + 2])
    share = sum(w in words(said) for w in words(ru)) / max(1, len(words(ru)))
    check(f"{t} {q}", share >= 0.5, f"{share:.0%} of the words found\n        report:     {ru}\n        transcript: {said[:300]}")

print(f"\n{len(questions)} questions. Report: {PUBLIC}/#/{job_id}\nMarkdown: {out}")
if failed:
    sys.exit("\nFailed: " + ", ".join(failed))
print("\nEverything passed.")
