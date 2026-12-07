"""Connect an agent CLI in one step: find it (or run its installer), add it to bench.toml,
sign in, and check it with one test prompt. Settings → Connections runs this in the background
and shows each step live; `bench connect <kind>` runs it in your terminal.

Signing in is the CLI's own command (`copilot login`, `grok login`, `claude auth login`,
`cursor-agent login`). It opens the browser; Bench shows the link and the one-time code too,
in case it does not.
"""

import asyncio
import contextlib
import os
import pty
import re
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from app import catalog, tomledit
from app.workspace import Workspace, WorkspaceError

URL = re.compile(r"https?://[^\s'\"<>)]+")
CODE = re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{4}\b")
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*(\x07|\x1b\\)|\x1b[()][A-Z0-9]")
PROMPT = re.compile(r"press (enter|return|any key)", re.IGNORECASE)
INSTALL_TIMEOUT = 600.0
LOGIN_TIMEOUT = 600.0


@dataclass(slots=True)
class Job:
    """One connect, as the page shows it."""

    kind: str
    step: str = "looking"  # looking | confirm | installing | testing | signing in | done | failed
    lines: deque[str] = field(default_factory=lambda: deque(maxlen=30))
    url: str = ""  # the sign-in page the CLI printed
    code: str = ""  # the one-time code it printed
    detail: str = ""
    install: str = ""  # the installer line, shown before it runs
    version: str = ""  # the CLI's version once it is there

    @property
    def running(self) -> bool:
        return self.step not in ("done", "failed", "confirm")


def provider_for(ws: Workspace, kind: str, path: str) -> str:
    """The provider of this kind in bench.toml, with `path` as its command: the one that is
    there, or a new [providers.<kind>]. Returns its name."""
    text = ws.toml.read_text()
    found = [p.name for p in ws.settings().providers.values() if p.kind == kind]
    name = found[0] if found else kind
    table = f"providers.{name}"
    if tomledit.has_table(text, table):
        text = tomledit.set_key(text, table, "command", path)
    else:
        text = tomledit.add_table(text, table, {"kind": kind, "command": path})
    tomledit.write(ws.toml, text)
    return name


async def run_in_pty(
    argv: list[str], job: Job, changed: Callable[[], None], timeout: float
) -> int | None:
    """Run a command in a pseudo-terminal (CLIs print their sign-in prompts only to a
    terminal). Keep its last lines, the link and the code it prints, and press Enter when it
    asks for that. Returns the exit code, or None after `timeout`."""
    master, slave = pty.openpty()
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=slave, stdout=slave, stderr=slave, start_new_session=True
        )
    finally:
        os.close(slave)
    loop = asyncio.get_running_loop()
    eof = loop.create_future()
    buffer = ""

    def readable() -> None:
        nonlocal buffer
        try:
            chunk = os.read(master, 4096).decode(errors="replace")
        except OSError:
            chunk = ""
        if not chunk:
            loop.remove_reader(master)
            if not eof.done():
                eof.set_result(None)
            return
        buffer += ANSI.sub("", chunk).replace("\r\n", "\n").replace("\r", "\n")
        *lines, buffer = buffer.split("\n")
        if PROMPT.search(buffer):  # a prompt waits on its line for a key
            lines, buffer = [*lines, buffer], ""
        for line in lines:
            if line.strip():
                job.lines.append(line.strip()[:300])
            if (m := URL.search(line)) and not job.url:
                job.url = m[0].rstrip(".,")
            if (m := CODE.search(line)) and not job.code:
                job.code = m[0]
            if PROMPT.search(line):
                with contextlib.suppress(OSError):
                    os.write(master, b"\r")
        changed()

    loop.add_reader(master, readable)
    try:
        await asyncio.wait_for(proc.wait(), timeout)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(eof, 2)
        return proc.returncode
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        return None
    finally:
        with contextlib.suppress(Exception):
            loop.remove_reader(master)
        os.close(master)


async def connect(
    ws: Workspace,
    kind: str,
    job: Job,
    test: Callable[[str], Awaitable[tuple[str, str]]],
    changed: Callable[[], None],
    confirmed: bool = False,
) -> None:
    """Find or install, add to bench.toml, test; sign in only when the test fails. A missing
    CLI first shows its exact installer line and waits for your yes (`confirmed`)."""
    known = catalog.CATALOG[kind]

    def step(name: str, detail: str = "") -> None:
        job.step, job.detail = name, detail
        changed()

    path = await asyncio.to_thread(catalog.find, kind)
    job.install = known.install
    if path is None and not confirmed:
        step("confirm", f"{known.title} is not installed. Bench runs its official installer:")
        return
    if path is None:
        step("installing", known.install)
        code = await run_in_pty(["bash", "-lc", known.install], job, changed, INSTALL_TIMEOUT)
        path = await asyncio.to_thread(catalog.find, kind)
        if path is None:
            why = "the installer failed" if code else f"Bench cannot find `{known.command}`"
            step("failed", f"{why}. Install it by hand: {known.install}")
            return
    job.version = await asyncio.to_thread(catalog.version, path)
    try:
        name = await asyncio.to_thread(provider_for, ws, kind, path)
    except WorkspaceError as e:
        step("failed", str(e))
        return
    step("testing", f"{path}: one test prompt")
    status, detail = await test(name)
    if status != "ok":
        job.url = job.code = ""
        step("signing in", f"{path} {' '.join(known.login)}: finish in the browser")
        code = await run_in_pty([path, *known.login], job, changed, LOGIN_TIMEOUT)
        if code is None:
            step("failed", "No sign-in within 10 minutes. Press Connect to try again.")
            return
        step("testing", "one test prompt")
        status, detail = await test(name)
    shown = f"{detail} · {job.version}" if job.version else detail
    step("done" if status == "ok" else "failed", shown)
