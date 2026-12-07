"""Housekeeping: old run logs go, logs rotate, and a full disk pauses the runs.

- `.bench/runs/` keeps `[bench] keep_runs` (default 30 days) of run files (prompt, raw
  output, log, rules). The runs table keeps its rows; a run page without its files says so.
- `server.log` and `service.log` rotate at 5 MB (copy, then truncate: the server writes in
  append mode, so it goes on at the new end), keeping three old copies.
- Before each run Bench checks the free space of the workspace's disk. Under `MIN_FREE`, no
  new run starts, and a card in Needs you says so; runs go on by themselves when space is back.
"""

import shutil
import time
from pathlib import Path

MAX_LOG = 5 * 1024 * 1024
KEEP_LOGS = 3
MIN_FREE = 200 * 1024 * 1024  # bytes


def prune_runs(runs_dir: Path, keep_seconds: float, now: float | None = None) -> int:
    """Delete run files older than `keep_seconds`. Returns how many files went."""
    if not runs_dir.is_dir() or keep_seconds <= 0:
        return 0
    limit = (now or time.time()) - keep_seconds
    gone = 0
    for path in runs_dir.iterdir():
        try:
            if path.is_file() and path.stat().st_mtime < limit:
                path.unlink()
                gone += 1
        except OSError:
            continue
    return gone


def rotate(path: Path, max_bytes: int = MAX_LOG, keep: int = KEEP_LOGS) -> bool:
    """Copy a big log to `<name>.1` (older ones move up) and empty it. True when it rotated."""
    try:
        if not path.is_file() or path.stat().st_size < max_bytes:
            return False
        for n in range(keep - 1, 0, -1):
            older = path.with_name(f"{path.name}.{n}")
            if older.exists():
                older.replace(path.with_name(f"{path.name}.{n + 1}"))
        shutil.copyfile(path, path.with_name(f"{path.name}.1"))
        with path.open("r+b") as f:
            f.truncate(0)
        return True
    except OSError:
        return False


def free_bytes(path: Path) -> int:
    """Free space on the disk that holds `path` (a large number when Bench cannot tell)."""
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return 1 << 62


def is_disk_full(error: BaseException) -> bool:
    import errno

    return isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.EDQUOT)


def size_words(n: int) -> str:
    return f"{n / 1024 / 1024:.0f} MB" if n < 10 * 1024**3 else f"{n / 1024**3:.1f} GB"
