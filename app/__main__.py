import os
import sys

from .config import HOME, PORT_FILE, WINDOWS
from .share import free


def choose():
    """The same port as last time if possible. 8080 is taken by another app and is not in the range."""
    last = [int(PORT_FILE.read_text())] if PORT_FILE.exists() else []
    port = next(p for p in last + list(range(8765, 8800)) if free(p))
    PORT_FILE.write_text(str(port))
    return port


def only_one():
    """A Mac starts the app once by itself. On Windows two icons can start it, and two would work on the same queue."""
    import msvcrt
    lock = open(HOME / "running", "w")
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        sys.exit()
    return lock


def log_to_file():
    """On a Mac the system does this."""
    (HOME / "logs").mkdir(exist_ok=True)
    sys.stdout = sys.stderr = open(HOME / "logs" / "server.log", "a", encoding="utf-8", buffering=1)


if __name__ == "__main__":
    if WINDOWS:
        if "--log" in sys.argv:
            log_to_file()
        lock = only_one()
        (HOME / "pid").write_text(str(os.getpid()))
    import uvicorn
    port = choose()
    print(f"Video Report on http://127.0.0.1:{port}", flush=True)
    uvicorn.run("app.server:app", host="127.0.0.1", port=port, log_level="warning", timeout_graceful_shutdown=3)
