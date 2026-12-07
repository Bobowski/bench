"""Stop an agent CLI and every process it started.

Bench starts each CLI in a new session (`start_new_session=True`), so the CLI leads its own
process group. A stop, a cancel, a timeout or Bench's shutdown signals the whole group: TERM
first, KILL after a grace period. A test runner or a dev server that the agent started stops
with it.
"""

import asyncio
import contextlib
import os
import signal

GRACE = 5.0  # seconds between TERM and KILL


def signal_group(proc: asyncio.subprocess.Process, sig: int) -> None:
    """Send `sig` to the process group the CLI leads (to the CLI alone if it leads none)."""
    try:
        os.killpg(proc.pid, sig)  # the group keeps the CLI's pid as its id, even after it exits
        return
    except ProcessLookupError, PermissionError:
        pass
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.send_signal(sig)


def kill_group_now(pgid: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, signal.SIGKILL)


def stop_soon(proc: asyncio.subprocess.Process, grace: float = GRACE) -> None:
    """TERM the group now and KILL it after `grace`, without waiting (for sync callers)."""
    signal_group(proc, signal.SIGTERM)
    asyncio.get_running_loop().call_later(grace, kill_group_now, proc.pid)


async def stop(proc: asyncio.subprocess.Process, grace: float = GRACE) -> None:
    """TERM the group, wait up to `grace` for the CLI, then KILL what is left of the group."""
    signal_group(proc, signal.SIGTERM)
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(proc.wait(), grace)
    kill_group_now(proc.pid)
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(proc.wait(), grace)
