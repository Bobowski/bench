"""A client for the Agent Client Protocol: JSON-RPC 2.0, one message per line, on the stdin
and stdout of an agent CLI (https://agentclientprotocol.com).

One run is: `initialize`, `session/load` (resume) or `session/new`, then one `session/prompt`.
The MCP servers Bench signed in to (`RunRequest.mcp`) go in `mcpServers` of `session/new` and
`session/load`, with their `Authorization` header, when the agent's `initialize` says
`mcpCapabilities.http`; otherwise none go, and the live log says the CLI must sign in itself.
While the prompt runs the agent sends `session/update` notifications (text, tool calls, plans)
and asks `session/request_permission` before a tool call; `Hooks.permit` answers. Bench offers
no file system and no terminal to the agent: it uses its own tools in its working folder.
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, cast

from stario.json import dumps, loads

from app import procs
from app.mcpaccess import acp_servers
from app.providers import MODEL_FLAG, RunRequest, RunState

PROTOCOL = 1
HANDSHAKE = 90.0  # seconds for initialize and a new session: a CLI that waits for a login stops
AUTH_REQUIRED = -32000
LOGIN = 15.0  # seconds for `authenticate` with a stored login


class AcpError(Exception):
    def __init__(self, message: str, code: int = 0) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class Hooks:
    show: Callable[[str], None]  # a short line for the live log
    record: Callable[[str], None]  # a raw line for the run file (`.bench/runs/<id>.jsonl`)
    permit: Callable[[dict[str, Any]], Awaitable[bool]]  # may the agent use this tool?
    sent: Callable[[str], None] | None = None  # each line Bench sends (`bench doctor --live`)


def _d(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _content_text(content: object) -> str:
    """Text of a content block, or of a tool call's content list."""
    if isinstance(content, list):
        return "\n".join(_content_text(c) for c in cast(list[object], content)).strip()
    c = _d(content)
    if c.get("type") == "content":
        return _content_text(c.get("content"))
    return str(c.get("text", "")) if c.get("type") == "text" else ""


@dataclass(slots=True)
class Client:
    proc: asyncio.subprocess.Process
    hooks: Hooks
    next_id: int = 0
    pending: dict[int, asyncio.Future[dict[str, Any]]] = field(default_factory=dict)
    replaying: bool = False  # session/load replays the old conversation: not this run's
    servers: list[dict[str, Any]] = field(default_factory=list)  # mcpServers for the session
    segments: list[str] = field(default_factory=lambda: [""])  # text between tool calls
    cost: float | None = None

    async def send(self, msg: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        line = dumps({"jsonrpc": "2.0", **msg})
        if self.hooks.sent is not None:
            self.hooks.sent(line)
        self.proc.stdin.write((line + "\n").encode())
        with contextlib.suppress(ConnectionResetError, BrokenPipeError):
            await self.proc.stdin.drain()

    async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.next_id += 1
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self.pending[self.next_id] = future
        await self.send({"id": self.next_id, "method": method, "params": params})
        return await future

    async def read_loop(self) -> None:
        """Read the agent's lines. However it ends (also a line over the limit or a broken
        stream), every call that waits gets an error, so the conversation ends too."""
        try:
            await self._read()
        finally:
            for f in self.pending.values():
                if not f.done():
                    f.set_exception(AcpError("the agent stopped"))
            self.pending.clear()

    async def _read(self) -> None:
        assert self.proc.stdout is not None
        async for raw in self.proc.stdout:
            line = raw.decode(errors="replace").strip()
            try:
                msg = _d(loads(line)) if line else {}
            except ValueError:
                self.hooks.show(line[:300])  # a CLI that prints a note on stdout
                continue
            method = msg.get("method")
            if not (self.replaying and method == "session/update"):
                self.hooks.record(line)
            if method and "id" in msg:
                await self.on_request(msg)  # the agent waits for the answer anyway
            elif method:
                self.on_update(_d(msg.get("params")))
            elif isinstance(msg.get("id"), int) and (f := self.pending.pop(msg["id"], None)):
                if "error" in msg:
                    err = _d(msg["error"])
                    f.set_exception(AcpError(str(err.get("message", err)), int(err.get("code", 0))))
                else:
                    f.set_result(_d(msg.get("result")))

    async def on_request(self, msg: dict[str, Any]) -> None:
        params = _d(msg.get("params"))
        if msg["method"] != "session/request_permission":
            await self.send({"id": msg["id"], "error": {"code": -32601, "message": "not offered"}})
            return
        tool = _d(params.get("toolCall"))
        allowed = await self.hooks.permit(tool)
        want = ("allow_once", "allow_always") if allowed else ("reject_once", "reject_always")
        options = [_d(o) for o in cast(list[object], params.get("options") or [])]
        pick = next((o for k in want for o in options if o.get("kind") == k), None)
        outcome = (
            {"outcome": "selected", "optionId": pick["optionId"]}
            if pick
            else {"outcome": "cancelled"}
        )
        self.hooks.record(dumps({"bench": "permission", "toolCall": tool, "allowed": allowed}))
        await self.send({"id": msg["id"], "result": {"outcome": outcome}})

    def on_update(self, params: dict[str, Any]) -> None:
        if self.replaying:
            return
        u = _d(params.get("update"))
        kind = u.get("sessionUpdate")
        if kind == "agent_message_chunk":
            self.segments[-1] += _content_text(u.get("content"))
        elif kind == "tool_call":
            self.flush()
            self.segments.append("")
            self.hooks.show(f"tool {u.get('title') or u.get('kind') or ''}"[:300])
        elif kind == "tool_call_update" and u.get("status") in ("completed", "failed"):
            body = _content_text(u.get("content")).splitlines()
            mark = "✕" if u.get("status") == "failed" else "→"
            self.hooks.show(f"  {mark} {body[-1][:200] if body else u['status']}")
        elif kind == "plan":
            steps = cast(list[object], u.get("entries") or [])
            self.hooks.show(f"plan: {len(steps)} step(s)")
        elif kind == "usage_update" and isinstance(_d(u.get("cost")).get("amount"), (int, float)):
            self.cost = float(_d(u.get("cost"))["amount"])

    def flush(self) -> None:
        text = self.segments[-1].strip()
        if text:
            self.hooks.show(text.splitlines()[0][:300])

    def answer(self) -> str:
        """The text after the last tool call: what the agent ends with, not its narration."""
        return next((s.strip() for s in reversed(self.segments) if s.strip()), "")

    async def new_session(self, req: RunRequest, auth: list[dict[str, Any]]) -> dict[str, Any]:
        """A new session. A CLI that wants a login gets one try with its stored login (the
        `authenticate` call); a CLI that would open a browser for it fails fast instead."""
        params = {"cwd": str(req.cwd), "mcpServers": self.servers}
        try:
            return await self.call("session/new", params)
        except AcpError as e:
            if e.code != AUTH_REQUIRED or not auth:
                raise
            first = e
        try:
            await asyncio.wait_for(
                self.call("authenticate", {"methodId": auth[0].get("id", "")}), LOGIN
            )
            return await self.call("session/new", params)
        except AcpError, TimeoutError:
            raise AcpError(
                f"not signed in: run `{req.provider.command} login` in a terminal once ({first})"
            ) from None

    async def pick_model(self, session: str, new: dict[str, Any], req: RunRequest) -> None:
        """A model that the CLI takes over ACP (Grok); Copilot and Cursor take a flag."""
        if not req.model or req.provider.kind in MODEL_FLAG:
            return
        offered = [
            _d(m) for m in cast(list[object], _d(new.get("models")).get("availableModels") or [])
        ]
        found = next((m for m in offered if req.model in (m.get("modelId"), m.get("name"))), None)
        if found is None:
            self.hooks.show(f"model {req.model} is not offered: the CLI's default runs")
            return
        with contextlib.suppress(AcpError):
            await self.call(
                "session/set_model", {"sessionId": session, "modelId": found["modelId"]}
            )


async def drive(proc: asyncio.subprocess.Process, req: RunRequest, hooks: Hooks) -> RunState:
    """One run over ACP. The process ends when this returns."""
    client = Client(proc, hooks)
    state = RunState()

    async def converse() -> None:
        try:
            await _converse(client, req, hooks, state)
        finally:
            await _close(proc)

    await asyncio.gather(client.read_loop(), converse())
    return state


async def _converse(client: Client, req: RunRequest, hooks: Hooks, state: RunState) -> None:
    try:
        init = await asyncio.wait_for(
            client.call(
                "initialize",
                {
                    "protocolVersion": PROTOCOL,
                    "clientCapabilities": {
                        "fs": {"readTextFile": False, "writeTextFile": False},
                        "terminal": False,
                    },
                    "clientInfo": {"name": "bench", "version": "1"},
                },
            ),
            HANDSHAKE,
        )
        caps = _d(init.get("agentCapabilities"))
        auth = [_d(m) for m in cast(list[object], init.get("authMethods") or [])]
        client.servers = mcp_servers(req, caps, hooks)
        session = ""
        if req.session_id and caps.get("loadSession"):
            client.replaying = True
            try:
                params = {
                    "sessionId": req.session_id,
                    "cwd": str(req.cwd),
                    "mcpServers": client.servers,
                }
                await asyncio.wait_for(client.call("session/load", params), HANDSHAKE)
                session = req.session_id
            except (AcpError, TimeoutError) as e:
                hooks.show(f"could not resume the session ({e}): a fresh one starts")
            finally:
                client.replaying = False
        if not session:
            new = await asyncio.wait_for(client.new_session(req, auth), HANDSHAKE)
            session = str(new.get("sessionId", ""))
            await client.pick_model(session, new, req)
        state.session_id = session
        prompt = [{"type": "text", "text": req.prompt}]
        done = await client.call("session/prompt", {"sessionId": session, "prompt": prompt})
        client.flush()
        state.final = client.answer()
        state.cost = client.cost
        usage = _d(done.get("usage"))
        total = usage.get("totalTokens")
        if not isinstance(total, int) and usage:
            total = sum(int(usage.get(k) or 0) for k in ("inputTokens", "outputTokens"))
        state.tokens = total if isinstance(total, int) else None
        stop = done.get("stopReason", "end_turn")
        if stop != "end_turn":
            state.errors.append(f"the agent stopped: {stop}")
    except TimeoutError:
        state.errors.append("the agent did not answer the handshake (is it signed in?)")
    except AcpError as e:
        state.errors.append(str(e))


def mcp_servers(req: RunRequest, caps: dict[str, Any], hooks: Hooks) -> list[dict[str, Any]]:
    """The run's Bench-managed MCP servers, when the agent takes HTTP MCP servers."""
    if not req.mcp:
        return []
    if _d(caps.get("mcpCapabilities")).get("http") is True:
        return acp_servers(req.mcp)
    names = ", ".join(g.name for g in req.mcp)
    hooks.show(f"this CLI takes no HTTP MCP servers from Bench ({names}): sign in inside the CLI")
    return []


async def _close(proc: asyncio.subprocess.Process) -> None:
    if proc.stdin is not None and not proc.stdin.is_closing():
        proc.stdin.close()
    try:
        await asyncio.wait_for(proc.wait(), 3)
    except TimeoutError:
        await procs.stop(proc, 3)  # the CLI and what it started
