"""Agent avatars: one friendly body for everyone; what an agent wears on its head says its job.

The drawing lives in `app/headgear.py` (flat, ink-outlined, no lighting): a gumdrop body, eyes
that show the state, and a hat from a library (a conductor's cap for the lead, a hard hat for
the head of engineering, a forked antenna for GitHub, a visor for finance...). The agent's name
and description pick the hat and colour; `avatars.json` in the workspace keeps what you change
(hat, colour, eyes).

The eyes carry the state: idle eyes blink and glance; running eyes look down at the work while
the body bobs; waiting eyes look up; done eyes turn into happy arcs and the body hops; failed
eyes droop, the body slumps and greys out, and the hat slips.
"""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from stario.json import dumps, loads
from stario.markup import HtmlElement, SafeString

from app import headgear

PALETTE = headgear.PALETTE
HATS = headgear.HATS
EYES = ("capsule", "pupil")
STATES = ("idle", "running", "waiting", "done", "failed")
PARTS: dict[str, tuple[str, ...]] = {"hat": tuple(HATS), "color": tuple(PALETTE), "eyes": EYES}


@dataclass(frozen=True, slots=True)
class Look:
    role: str
    hat: str
    color: str
    eyes: str


def default_look(name: str, description: str = "") -> Look:
    """The look an agent gets before you change it: from its name and description."""
    role = headgear.role_of(name, description)
    _label, _job, color, hat = headgear.ROLES[role]
    return Look(role, hat, color, "pupil")


def state_of(status: str) -> str:
    """A task or run status -> an avatar state."""
    return {
        "running": "running",
        "queued": "idle",
        "waiting": "waiting",
        "done": "done",
        "ok": "done",
        "failed": "failed",
    }.get(status, "idle")


def draw(
    look: Look,
    state: str = "idle",
    size: int = 32,
    label: str = "",
    track: bool = False,
    seed: str = "",
) -> HtmlElement:
    """One avatar. `label` names it for screen readers; `track` lets its eyes follow the cursor."""
    delay = int(hashlib.sha256((seed or look.hat).encode()).hexdigest()[:4], 16) % 5000
    svg = headgear.draw(
        look.role,
        state if state in STATES else "idle",
        size,
        color=look.color,
        eyes=look.eyes,
        hat=look.hat,
        label=label,
        extra_class=" ".join(
            c for c in ("av-track" if track else "", "av-sm" if size < 48 else "") if c
        ),
        style=f"--blink-delay: -{delay}ms",
    )
    return SafeString(svg)


class Avatars:
    """Reads and writes `avatars.json`: only what differs from the default look is stored."""

    def __init__(self, home: Path, describe: Callable[[str], str] | None = None) -> None:
        self.path = home / "avatars.json"
        self.describe = describe or (lambda _name: "")
        self._cache: dict[str, dict[str, Any]] = {}
        self._mtime = -1.0

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            return {}
        if mtime != self._mtime:
            try:
                raw = loads(self.path.read_text())
            except OSError, ValueError:
                raw = {}
            self._cache = cast(dict[str, dict[str, Any]], raw) if isinstance(raw, dict) else {}
            self._mtime = mtime
        return self._cache

    def default(self, name: str) -> Look:
        return default_look(name, self.describe(name))

    def look(self, name: str) -> Look:
        base = self.default(name)
        saved = self._load().get(name, {})

        def part(key: str, value: str) -> str:
            got = saved.get(key)
            return got if isinstance(got, str) and got in PARTS[key] else value

        return Look(
            base.role, part("hat", base.hat), part("color", base.color), part("eyes", base.eyes)
        )

    def draw(
        self,
        name: str,
        state: str = "idle",
        size: int = 32,
        label: bool = False,
        track: bool = False,
    ) -> HtmlElement:
        return draw(self.look(name), state, size, name if label else "", track, seed=name)

    def _save(self, name: str, entry: dict[str, Any]) -> None:
        data = dict(self._load())
        if entry:
            data[name] = entry
        else:
            data.pop(name, None)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(dumps(data))
        tmp.replace(self.path)
        self._mtime = -1.0

    def set_part(self, name: str, part: str, value: str) -> Look:
        if part not in PARTS or value not in PARTS[part]:
            return self.look(name)
        entry = {k: v for k, v in self._load().get(name, {}).items() if k in PARTS}
        entry[part] = value
        self._save(name, entry)
        return self.look(name)

    def reset(self, name: str) -> Look:
        self._save(name, {})
        return self.look(name)
