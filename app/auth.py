"""One user, one password. The session is a signed cookie, so there is nothing to store."""
import hashlib
import hmac
import time

from .config import PASSWORD

DAYS = 90
TRIES, PERIOD = 10, 900   # wrong passwords per address in 15 minutes
_key = hashlib.sha256(b"video-report session" + PASSWORD.encode()).digest()  # a new password ends all sessions
_wrong = {}


def _sign(expires):
    return hmac.new(_key, str(expires).encode(), hashlib.sha256).hexdigest()


def new_session():
    expires = int(time.time()) + DAYS * 86400
    return f"{expires}.{_sign(expires)}"


def valid_session(cookie):
    expires, _, signature = (cookie or "").partition(".")
    return bool(PASSWORD) and expires.isdigit() and int(expires) > time.time() and hmac.compare_digest(signature, _sign(expires))


def blocked(address):
    _wrong[address] = [t for t in _wrong.get(address, []) if t > time.time() - PERIOD]
    if not _wrong[address]:
        del _wrong[address]
        return False
    return len(_wrong[address]) >= TRIES


def right_password(address, password):
    if PASSWORD and hmac.compare_digest(password.encode(), PASSWORD.encode()):
        return True
    _wrong.setdefault(address, []).append(time.time())
    return False
