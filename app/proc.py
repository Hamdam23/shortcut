"""Run child processes that can be cancelled per job."""
import os
import signal
import subprocess
import threading

_lock = threading.Lock()
_running = {}      # Popen -> job_id
_cancelled = set()
stopping = threading.Event()


class Cancelled(Exception):
    pass


def check(job_id):
    if stopping.is_set() or job_id in _cancelled:
        raise Cancelled()


def _kill(p):
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def cancel(job_id):
    with _lock:
        _cancelled.add(job_id)
        for p, j in _running.items():
            if j == job_id:
                _kill(p)


def stop_all():
    stopping.set()
    with _lock:
        for p in _running:
            _kill(p)


def run(job_id, cmd, input=None, on_line=None, timeout=None, env=None, cwd=None):
    """Returns (exit code, stdout, stderr). on_line gets each stdout line as it arrives."""
    with _lock:
        check(job_id)
        p = subprocess.Popen(
            [str(c) for c in cmd], env=env, cwd=cwd, start_new_session=True,
            stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace")
        _running[p] = job_id
    err, timed_out = [], threading.Event()

    def feed():
        try:
            p.stdin.write(input)
            p.stdin.close()
        except OSError:
            pass

    def on_timeout():
        timed_out.set()
        _kill(p)

    threads = [threading.Thread(target=lambda: err.append(p.stderr.read()), daemon=True)]
    if input is not None:
        threads.append(threading.Thread(target=feed, daemon=True))
    timer = threading.Timer(timeout, on_timeout) if timeout else None
    for t in threads:
        t.start()
    if timer:
        timer.start()
    out = []
    try:
        for line in p.stdout:
            out.append(line)
            if on_line:
                on_line(line)
        p.wait()
    except BaseException:
        _kill(p)
        p.wait()
        raise
    finally:
        if timer:
            timer.cancel()
        with _lock:
            _running.pop(p, None)
    for t in threads:
        t.join(timeout=5)
    check(job_id)
    if timed_out.is_set():
        raise TimeoutError(f"{os.path.basename(str(cmd[0]))} took longer than {timeout:.0f} s")
    return p.returncode, "".join(out), "".join(err)
