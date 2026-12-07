"""`bench backup [path]` and `bench restore <archive>`.

A backup is one `.tar.gz` of the workspace: bench.toml, BENCH.md, agents, memory, projects,
tasks, skills, drop, the run logs, and the database. It leaves out the git worktrees (they are
in your repos), the releases and helpers Bench can build again, and every secret: the private
store is outside the workspace, and old token files are skipped. The database goes in through
SQLite's online backup, so a running Bench is safe to back up.

Restore unpacks into a new folder (or an empty one). Sign-ins and secrets are not in the
backup: set them again on the new machine (Settings → Accounts and Secrets).
"""

import tarfile
import tempfile
from datetime import datetime
from pathlib import Path

# Paths under the workspace that never go in a backup.
SKIP_DIRS = (
    ".bench/worktrees",
    ".bench/releases",
    ".bench/bin",
    ".bench/hooks",
    ".bench/smoke",
    ".bench/dictation",
    ".bench/supervisor",
    ".bench/live",
)
SKIP_NAMES = {
    "token",
    "secrets.json",
    "graph.json",
    ".env",
    "lock",
    "bench.lock",
    ".DS_Store",
}
DB_NAME = "bench.sqlite3"


class BackupError(Exception):
    pass


def default_path(home: Path, now: datetime | None = None) -> Path:
    """Next to the workspace, not in it: ~/Bench-backup-20261207-1430.tar.gz."""
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M")
    return home.parent / f"{home.name}-backup-{stamp}.tar.gz"


def _skip(rel: str) -> bool:
    parts = rel.split("/")
    if parts[-1] in SKIP_NAMES or parts[-1].startswith(f"{DB_NAME}"):
        return True
    return any(rel == d or rel.startswith(d + "/") for d in SKIP_DIRS)


def snapshot_db(src: Path, dest: Path) -> None:
    """A consistent copy of a live SQLite database (the online backup API)."""
    import apsw

    source = apsw.Connection(str(src))
    source.set_busy_timeout(10_000)
    target = apsw.Connection(str(dest))
    try:
        b = target.backup("main", source, "main")
        try:
            while not b.done:
                b.step(512)
        finally:
            b.finish()
    finally:
        target.close()
        source.close()


def backup(home: Path, dest: Path, db_path: Path | None = None) -> tuple[Path, int]:
    """Write the archive. Returns its path and the number of files in it."""
    home = home.expanduser().resolve()
    dest = dest.expanduser().resolve()
    if dest.is_dir() or not dest.name.endswith((".tar.gz", ".tgz")):
        # A path that is no archive name is a folder (`bench backup /Volumes/USB/`): make it.
        dest = dest / default_path(home).name
    if dest.is_relative_to(home):
        raise BackupError(f"write the backup outside the workspace, not in {home}")
    db = db_path or home / ".bench" / DB_NAME
    dest.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    tmp = dest.with_name(dest.name + ".part")
    with tempfile.TemporaryDirectory() as scratch:
        with tarfile.open(tmp, "w:gz") as tar:
            for path in sorted(home.rglob("*")):
                rel = path.relative_to(home).as_posix()
                if path.is_dir() or path.is_symlink() or _skip(rel):
                    continue
                tar.add(path, arcname=f"{home.name}/{rel}", recursive=False)
                count += 1
            if db.is_file():
                copy = Path(scratch) / DB_NAME
                snapshot_db(db, copy)
                tar.add(copy, arcname=f"{home.name}/.bench/{DB_NAME}")
                count += 1
        tmp.chmod(0o600)  # your chats and run logs: only you read the archive
        tmp.replace(dest)
    return dest, count


def restore(archive: Path, target: Path, force: bool = False) -> int:
    """Unpack a backup into `target` (a new or empty folder). Returns the number of files."""
    archive = archive.expanduser()
    target = target.expanduser()
    if not archive.is_file():
        raise BackupError(f"no such file: {archive}")
    if target.exists() and any(target.iterdir()) and not force:
        raise BackupError(f"{target} is not empty: pick a new folder (or --force)")
    target.mkdir(parents=True, exist_ok=True)
    count = 0
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        tops = {m.name.split("/", 1)[0] for m in members}
        if len(tops) != 1:
            raise BackupError("this is not a Bench backup (one top folder expected)")
        top = tops.pop()
        for m in members:
            rel = m.name.split("/", 1)[1] if "/" in m.name else ""
            if not rel or not m.isfile():
                continue
            m.name = rel
            tar.extract(m, target, filter="data")  # no absolute paths, no .., no links out
            count += 1
    if not (target / "bench.toml").is_file():
        raise BackupError(f"{archive} has no bench.toml under {top}/")
    return count
