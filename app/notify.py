"""Desktop notifications: Bench tells you when a question waits, a task fails, or your work
is done, while you are in your editor.

On a Mac it uses `osascript` (Notification Center); elsewhere it does nothing. The page's tab
title and icon also carry the count of what needs you (static/js/notify.js).
"""

import asyncio
import platform
import shutil
from collections import deque

from app.workspace import Workspace, WorkspaceError


def _quote(text: str) -> str:
    """A string literal for AppleScript."""
    clean = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    return f'"{clean[:220]}"'


class Notifier:
    def __init__(self, ws: Workspace) -> None:
        self.ws = ws
        self.sent: deque[tuple[str, str]] = deque(maxlen=20)  # the last few, for tests

    def wants(self, kind: str) -> bool:
        try:
            n = self.ws.settings().notify
        except WorkspaceError:
            return False
        return n.desktop and kind in n.on

    async def send(self, kind: str, title: str, text: str) -> None:
        if not self.wants(kind):
            return
        self.sent.append((title, text))
        if platform.system() != "Darwin" or shutil.which("osascript") is None:
            return
        script = f"display notification {_quote(text)} with title {_quote('Bench')} subtitle {_quote(title)}"
        try:
            proc = await asyncio.create_subprocess_exec(
                "osascript",
                "-e",
                script,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), 5)
        except OSError:  # TimeoutError is an OSError
            pass
