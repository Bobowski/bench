"""One conversation with a running agent CLI, for both drivers: ACP (`app/acp.py`) or
Claude Code's stream-json. The engine and the connection test use it."""

import asyncio
import contextlib

from app import acp
from app.acp import Hooks
from app.providers import RunRequest, RunState, is_acp, parse_claude


async def talk(proc: asyncio.subprocess.Process, req: RunRequest, hooks: Hooks) -> RunState:
    """Send the prompt, read the run until the CLI ends, return what it said."""
    if is_acp(req.provider):
        return await acp.drive(proc, req, hooks)
    state = RunState()
    assert proc.stdin is not None and proc.stdout is not None
    if hooks.sent is not None:
        hooks.sent(req.prompt)
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        proc.stdin.write(req.prompt.encode())  # on stdin: `ps` would show a command-line prompt
        await proc.stdin.drain()
    proc.stdin.close()
    async for line_b in proc.stdout:
        line = line_b.decode(errors="replace")
        hooks.record(line)
        if shown := parse_claude(line, state):
            hooks.show(shown)
    return state
