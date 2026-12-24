"""The Windows icon: start the app if it is not running, then open the page. A Mac uses open.sh for this."""
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

from .config import HOME, PORT_FILE


def address():
    try:
        url = f"http://127.0.0.1:{PORT_FILE.read_text()}"
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=2) as r:
            return url if b"Video Report" in r.read() else None
    except (OSError, ValueError):
        return None


def start(wait=60):
    if not address():
        subprocess.Popen([Path(sys.executable).with_name("pythonw.exe"), "-s", "-m", "app", "--log"], cwd=HOME, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    end = time.time() + wait
    while time.time() < end:
        url = address()
        if url:
            return url
        time.sleep(0.3)


if __name__ == "__main__":
    url = start()
    if not url:
        sys.exit(f"The app did not start. Look at {HOME / 'logs' / 'server.log'}")
    if "--no-page" not in sys.argv:
        webbrowser.open(url)
