"""One Bench per workspace: `bench serve` (or the server, without the supervisor) takes a lock
on `.bench/serve.lock` and holds it while it runs. A second one stops at once with a clear
line, not after the database's 30 s claim with a traceback. The OS drops the lock when the
process ends, so a crash leaves no stale lock."""

import fcntl
import os
from pathlib import Path

from stario.json import dumps, loads


class AlreadyRunning(Exception):
    pass


def take(state: Path, port: int | str) -> int:
    """Take the lock; return its file descriptor (keep it open). Raises AlreadyRunning."""
    state.mkdir(parents=True, exist_ok=True)
    path = state / "serve.lock"
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise AlreadyRunning(holder(path)) from None
    os.ftruncate(fd, 0)
    os.write(fd, dumps({"pid": os.getpid(), "port": str(port)}).encode())
    return fd


def holder(path: Path) -> str:
    try:
        info = loads(path.read_text())
    except OSError, ValueError:
        info = {}
    d = info if isinstance(info, dict) else {}
    return (
        f"Bench already runs on this workspace (pid {d.get('pid', '?')}, port {d.get('port', '?')})."
        " Stop it first, or use another workspace (BENCH_HOME)."
    )


def release(fd: int) -> None:
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
