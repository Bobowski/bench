"""The files between the supervisor and the server, under .bench/supervisor/.

- `requests/<n>.json`: the server asks the supervisor for an upgrade or a rollback.
- `notes/<n>.json`: the supervisor tells the server how an upgrade went. The server applies
  each note once and deletes it, so a note written while the server restarts is not lost.
- `drain`: while this file exists, the server starts no new run.
- `release.json`: the release that runs now and the one before it.

Files, not HTTP: the supervisor must reach the server's state even when the server is down.
"""

import os
import time
from pathlib import Path
from typing import Any, cast

from stario.json import dumps, loads


def _write(folder: Path, payload: dict[str, Any]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{time.time_ns()}-{os.getpid()}.json"
    tmp = folder / f".{name}"
    tmp.write_text(dumps(payload))
    path = folder / name
    tmp.replace(path)
    return path


def _take(folder: Path) -> list[dict[str, Any]]:
    if not folder.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(folder.glob("*.json")):
        try:
            value = loads(path.read_text())
        except OSError, ValueError:
            value = None
        path.unlink(missing_ok=True)
        if isinstance(value, dict):
            out.append(cast(dict[str, Any], value))
    return out


def write_request(root: Path, payload: dict[str, Any]) -> Path:
    return _write(root / "requests", payload)


def take_requests(root: Path) -> list[dict[str, Any]]:
    return _take(root / "requests")


def write_note(root: Path, payload: dict[str, Any]) -> Path:
    return _write(root / "notes", payload)


def read_notes(root: Path) -> list[dict[str, Any]]:
    return _take(root / "notes")


def load_release(root: Path) -> dict[str, Any]:
    path = root / "release.json"
    if path.exists():
        try:
            value = loads(path.read_text())
            if isinstance(value, dict):
                return cast(dict[str, Any], value)
        except ValueError:
            pass
    return {"current": "installed", "previous": "", "history": []}


def save_release(root: Path, state: dict[str, Any]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / ".release.json"
    tmp.write_text(dumps(state))
    tmp.replace(root / "release.json")
