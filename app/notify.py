"""Notifications: Bench tells you when a question waits, a task fails, or your work is done.

Four ways out, each optional (`[notify]` in bench.toml):

- The desktop (`desktop = true`): `osascript` on a Mac (Notification Center), `notify-send`
  on Linux when it is installed. Elsewhere (WSL without notify-send) nothing, and Settings →
  Connections says "not on this system".
- The open browser tab: each notification is also a row in `notices`; the top bar's live
  stream gives the newest one to the tab, and `static/js/notify.js` shows it with the
  Notification API after you press "Allow in this browser".
- Your phone (`ntfy = "https://ntfy.sh/<topic>"`): a POST to the ntfy URL you set. There is no
  default: a public topic name is a secret, so you pick one.
- The tab title and icon carry the count of what needs you (static/js/notify.js).
"""

import asyncio
import platform
import shutil
import time
from collections import deque

import httpx
from litewriter import LiteWriter, Tx

from app.config import notify_allowed
from app.workspace import Workspace, WorkspaceError

NTFY_TIMEOUT = 10.0


def _quote(text: str) -> str:
    """A string literal for AppleScript."""
    clean = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    return f'"{clean[:220]}"'


def desktop_command(title: str, text: str, system: str = "") -> list[str] | None:
    """The command that shows a desktop notification on this system, or None."""
    system = system or platform.system()
    if system == "Darwin" and shutil.which("osascript"):
        script = (
            f"display notification {_quote(text)} with title {_quote('Bench')}"
            f" subtitle {_quote(title)}"
        )
        return ["osascript", "-e", script]
    if system == "Linux" and shutil.which("notify-send"):
        return ["notify-send", "--app-name=Bench", f"Bench: {title[:120]}", text[:400]]
    return None


def desktop_status(system: str = "") -> tuple[str, str]:
    """(status, detail) for Settings → Connections."""
    system = system or platform.system()
    if system == "Darwin":
        return "ok", "Notification Center (osascript)"
    if system == "Linux":
        if shutil.which("notify-send"):
            return "ok", "notify-send"
        return (
            "off",
            "not on this system: install libnotify (`notify-send`) for desktop notifications",
        )
    return "off", "not on this system"


def _add_notice(tx: Tx, kind: str, title: str, text: str) -> int:
    tx.execute("DELETE FROM notices WHERE created < datetime('now', '-2 days')")
    return tx.value(
        "INSERT INTO notices (kind, title, text) VALUES (:k, :t, :x) RETURNING id",
        k=kind,
        t=title[:200],
        x=text[:400],
    )


PER_KEY = 120.0  # seconds: at most one notification per task (or chat) in this time
BURST = 60.0  # seconds: what comes within this of the last one goes out as one group


class Notifier:
    def __init__(self, ws: Workspace, db: LiteWriter | None = None) -> None:
        self.ws = ws
        self.db = db
        self.sent: deque[tuple[str, str]] = deque(maxlen=20)  # what went out, for tests
        self.pushed: deque[str] = deque(maxlen=20)  # ntfy URLs Bench posted to, for tests
        self.transport: httpx.AsyncBaseTransport | None = None  # the tests' seam for ntfy
        self.allowed = notify_allowed  # off under pytest and with BENCH_NOTIFY=0
        self.last_key: dict[str, float] = {}
        self.last_out = 0.0
        self.held: list[tuple[str, str, str]] = []  # (kind, title, text) for the next group
        self.flush_at = 0.0

    def wants(self, kind: str) -> bool:
        try:
            n = self.ws.settings().notify
        except WorkspaceError:
            return False
        return kind == "test" or kind in n.on

    async def send(self, kind: str, title: str, text: str, key: str = "") -> None:
        """The one way out. Nothing is dropped: a second notice for the same `key` (a task or
        a chat) within PER_KEY seconds, and what comes in a burst, wait for the next group
        ("3 things need you"). The open browser tab gets each one at once."""
        if not self.wants(kind):
            return
        now = time.monotonic()
        again = bool(key) and now - self.last_key.get(key, -PER_KEY) < PER_KEY
        if self.db is not None:
            await self.db.write(_add_notice, kind, title, text)  # the browser tab shows it
        await self.flush_due()
        if kind != "test" and (again or now - self.last_out < BURST):
            self.held.append((kind, title, text))
            due = self.last_key[key] + PER_KEY if again else self.last_out + BURST
            # The scheduler's turn sends the group, at the earliest time one of them may go.
            self.flush_at = min(self.flush_at, due) if self.flush_at else due
            return
        if key:
            self.last_key[key] = now
            if len(self.last_key) > 500:  # old keys: their window is long over
                self.last_key = {k: t for k, t in self.last_key.items() if now - t < PER_KEY}
        self.last_out = now
        await self._out(kind, title, text)

    async def flush_due(self) -> None:
        """Send the held group once its window is over (the scheduler calls this)."""
        if self.held and time.monotonic() >= self.flush_at:
            await self.flush()

    async def flush(self) -> None:
        """Send what came during a burst as one notification."""
        held, self.held, self.flush_at = self.held, [], 0.0
        if not held:
            return
        self.last_out = time.monotonic()
        if len(held) == 1:
            await self._out(*held[0])
            return
        kind = "question" if any(k == "question" for k, _, _ in held) else held[0][0]
        titles = "; ".join(t for _, t, _ in held)[:300]
        await self._out(kind, f"{len(held)} things need you", titles)

    async def _out(self, kind: str, title: str, text: str) -> None:
        """Desktop and phone. Nothing leaves under pytest or with BENCH_NOTIFY=0."""
        self.sent.append((title, text))  # what would go out (the tests read it)
        if not self.allowed():
            return
        try:
            n = self.ws.settings().notify
        except WorkspaceError:
            return
        jobs = []
        if n.desktop:
            jobs.append(self._desktop(title, text))
        if n.ntfy:
            jobs.append(self._ntfy(n.ntfy, title, text, kind))
        await asyncio.gather(*jobs)

    async def _desktop(self, title: str, text: str) -> None:
        argv = desktop_command(title, text)
        if argv is None or not self.allowed():
            return
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), 5)
        except OSError:  # TimeoutError is an OSError
            pass

    async def _ntfy(self, url: str, title: str, text: str, kind: str) -> None:
        """A push to your phone through the ntfy URL you set. A failure is quiet: the
        desktop and the tab still have it."""
        headers = {"Title": f"Bench: {title}"[:200].encode("ascii", "replace").decode()}
        if kind in ("question", "failed"):
            headers["Priority"] = "high"
        if not self.allowed():
            return
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=NTFY_TIMEOUT) as c:
                await c.post(url, content=text[:1000].encode(), headers=headers)
            self.pushed.append(url)
        except httpx.HTTPError:
            pass
