"""Opening the app on other devices in the home network. Off until it is turned on in the page on this computer.
Other devices come in through their own port and need a password. This computer keeps its own address without one."""
import hashlib
import hmac
import ipaddress
import json
import secrets
import socket
import sys
import threading
import time
from pathlib import Path

from . import proc
from .config import HOME, PORT_FILE, WINDOWS

FILE = HOME / "share.json"
RULE = "Video Report"
LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"  # nothing that looks like something else
DAYS = 90
TRIES, PERIOD = 10, 900   # wrong passwords per device in 15 minutes
_lock = threading.Lock()
_wrong = {}
_server = None


class Refused(Exception):
    pass


def load():
    return json.loads(FILE.read_text("utf-8")) if FILE.exists() else {"on": False, "port": None, "password": "", "key": ""}


def save(state):
    FILE.touch(mode=0o600)
    FILE.write_text(json.dumps(state), "utf-8")


def new_password(state):
    """A new key as well, which logs out every device."""
    state["password"], state["key"] = "".join(secrets.choice(LETTERS) for _ in range(8)), secrets.token_hex(32)


# ---------- login ----------

def _sign(expires):
    return hmac.new(load()["key"].encode(), str(expires).encode(), hashlib.sha256).hexdigest()


def new_session():
    expires = int(time.time()) + DAYS * 86400
    return f"{expires}.{_sign(expires)}"


def valid_session(cookie):
    expires, _, signature = (cookie or "").partition(".")
    return expires.isdigit() and int(expires) > time.time() and hmac.compare_digest(signature.encode(), _sign(expires).encode())


def blocked(address):
    _wrong[address] = [t for t in _wrong.get(address, []) if t > time.time() - PERIOD]
    if not _wrong[address]:
        del _wrong[address]
        return False
    return len(_wrong[address]) >= TRIES


def right_password(address, password):
    right = load()["password"]
    if right and hmac.compare_digest(password.strip().lower().encode(), right.encode()):
        return True
    _wrong.setdefault(address, []).append(time.time())
    return False


# ---------- network ----------

def free(port, host="127.0.0.1"):
    with socket.socket() as s:
        if not WINDOWS:  # there this option would allow a port that is in use
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError:
            return False
    with socket.socket() as s:  # someone listening on all interfaces also counts
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) != 0


def addresses():
    """This computer in the home network, the most likely address first."""
    found = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))  # sends nothing, only finds out which connection would be used
            found.append(s.getsockname()[0])
        except OSError:
            pass
    try:
        found += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    found = [ipaddress.ip_address(a) for a in dict.fromkeys(found)]
    return [str(a) for a in found if a.is_private and not a.is_loopback and not a.is_link_local]


def allow_in_firewall():
    """Windows blocks other devices until an administrator allows the app, so this opens the usual question once."""
    if not WINDOWS or proc.output(["netsh", "advfirewall", "firewall", "show", "rule", f"name={RULE}"])[0] == 0:
        return
    program = Path(sys.executable).with_name("pythonw.exe")
    if not run_as_admin("netsh.exe", f'advfirewall firewall add rule name="{RULE}" dir=in action=allow program="{program}" '
                                     "protocol=TCP remoteip=localsubnet profile=any"):
        raise Refused("Windows did not get your permission, so other devices stay blocked. Try again and choose Yes.")


def run_as_admin(program, arguments):
    import ctypes
    from ctypes import wintypes

    class Info(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG), ("hwnd", wintypes.HWND), ("lpVerb", wintypes.LPCWSTR),
                    ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR), ("lpDirectory", wintypes.LPCWSTR),
                    ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                    ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY), ("dwHotKey", wintypes.DWORD),
                    ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]

    kernel = ctypes.WinDLL("kernel32")
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    info = Info(fMask=0x40, lpVerb="runas", lpFile=program, lpParameters=arguments, nShow=0)  # 0x40: keep the process handle
    info.cbSize = ctypes.sizeof(info)
    if not ctypes.WinDLL("shell32").ShellExecuteExW(ctypes.byref(info)) or not info.hProcess:
        return False
    code = wintypes.DWORD(1)
    kernel.WaitForSingleObject(info.hProcess, 60000)
    kernel.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
    kernel.CloseHandle(info.hProcess)
    return code.value == 0


# ---------- on and off ----------

def start(app):
    """Runs next to the server for this computer, if sharing is on."""
    global _server
    import uvicorn

    async def from_outside(scope, receive, send):
        await app({**scope, "from_outside": True}, receive, send)

    with _lock:
        state = load()
        if not state["on"] or _server:
            return
        own = int(PORT_FILE.read_text()) if PORT_FILE.exists() else 0
        ports = [p for p in [state["port"], *range(8765, 8800)] if p and p != own]
        state["port"] = next(p for p in ports if free(p, "0.0.0.0"))
        save(state)
        _server = uvicorn.Server(uvicorn.Config(from_outside, host="0.0.0.0", port=state["port"], log_level="warning",
                                                lifespan="off", timeout_graceful_shutdown=2))
        threading.Thread(target=_server.run, daemon=True, name="share").start()
        for _ in range(100):
            if _server.started:
                return
            time.sleep(0.05)
        _server = None
        raise Refused("The app could not open a port for other devices.")


def stop():
    global _server
    with _lock:
        if _server:
            _server.should_exit = True
            _server = None


def turn_on(app):
    allow_in_firewall()
    state = load()
    if not state["password"]:
        new_password(state)
    state["on"] = True
    save(state)
    try:
        start(app)
    except Refused:
        save({**state, "on": False})
        raise


def turn_off():
    save({**load(), "on": False})
    stop()


def view():
    state = load()
    if not state["on"] or not _server:
        return {"on": False}
    import segno
    urls = [f"http://{a}:{state['port']}" for a in addresses()]
    # The part after # is not sent over the network. The page logs in with it.
    code = segno.make(f"{urls[0]}/#login={state['password']}", error="m").svg_data_uri(scale=5, border=3, light="#fff") if urls else ""
    return {"on": True, "urls": urls, "password": state["password"], "code": code}
