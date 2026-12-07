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
from collections import deque

import httpx
from litewriter import LiteWriter, Tx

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


class Notifier:
    def __init__(self, ws: Workspace, db: LiteWriter | None = None) -> None:
        self.ws = ws
        self.db = db
        self.sent: deque[tuple[str, str]] = deque(maxlen=20)  # the last few, for tests
        self.pushed: deque[str] = deque(maxlen=20)  # ntfy URLs Bench posted to, for tests
        self.transport: httpx.AsyncBaseTransport | None = None  # the tests' seam for ntfy

    def wants(self, kind: str) -> bool:
        try:
            n = self.ws.settings().notify
        except WorkspaceError:
            return False
        return kind in n.on

    async def send(self, kind: str, title: str, text: str) -> None:
        if not self.wants(kind):
            return
        n = self.ws.settings().notify
        self.sent.append((title, text))
        if self.db is not None:
            await self.db.write(_add_notice, kind, title, text)  # the browser tab shows it
        jobs = []
        if n.desktop:
            jobs.append(self._desktop(title, text))
        if n.ntfy:
            jobs.append(self._ntfy(n.ntfy, title, text, kind))
        await asyncio.gather(*jobs)

    async def _desktop(self, title: str, text: str) -> None:
        argv = desktop_command(title, text)
        if argv is None:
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
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=NTFY_TIMEOUT) as c:
                await c.post(url, content=text[:1000].encode(), headers=headers)
            self.pushed.append(url)
        except httpx.HTTPError:
            pass
