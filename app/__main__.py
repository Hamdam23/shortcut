import socket

import uvicorn

from .config import PORT_FILE


def free(port):
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    with socket.socket() as s:  # someone listening on all interfaces also counts
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) != 0


def choose():
    """The same port as last time if possible. 8080 is taken by another app and is not in the range."""
    last = [int(PORT_FILE.read_text())] if PORT_FILE.exists() else []
    port = next(p for p in last + list(range(8765, 8800)) if free(p))
    PORT_FILE.write_text(str(port))
    return port


if __name__ == "__main__":
    port = choose()
    print(f"Video Report on http://127.0.0.1:{port}", flush=True)
    uvicorn.run("app.server:app", host="127.0.0.1", port=port, log_level="warning", timeout_graceful_shutdown=3)
