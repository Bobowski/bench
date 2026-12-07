"""A stand-in agent CLI for tests and demos: `python -m app.fake_agent`, an ACP agent on stdin
and stdout like `copilot --acp`.

Lines in the prompt steer it:

- `FAKE_REPLY: text` sets the answer; without it, it answers with the last line of the prompt.
- `FAKE_SLEEP: 2` waits two seconds.
- `FAKE_FAIL` stops with an error; `FAKE_LIMIT` says the plan's limit is reached.

With `--at-limit` every prompt hits the plan's limit (a provider that is out of credits).
- `FAKE_RUN: git push` asks to run a command and says in the answer if it was allowed.
- `FAKE_FLOOD: 5000` prints one line of that many bytes (to test the line limit), then waits.
- `FAKE_CHILD: /tmp/pid` starts `sleep 120`, writes its pid to the file, and waits.
- `FAKE_ENV: /tmp/env.json` writes BENCH_TOKEN, GH_TOKEN and the GIT_* names it got to the file.
- `FAKE_MCP: /tmp/mcp.json` writes the `mcpServers` of its session to the file;
  `FAKE_ECHO_MCP` says the first server's Authorization header (to test the redaction).

It says `mcpCapabilities.http` in `initialize`, unless it runs with `--no-http-mcp`.
"""

import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, cast

from stario.json import dumps, loads

from app.config import child_env


def send(msg: dict[str, Any]) -> None:
    print(dumps({"jsonrpc": "2.0", **msg}), flush=True)


def update(session: str, body: dict[str, Any]) -> None:
    send({"method": "session/update", "params": {"sessionId": session, "update": body}})


def say(session: str, text: str) -> None:
    update(
        session, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
    )


def ask(command: str, ids: list[int]) -> bool:
    """Ask the client to run `command`; read its answer from stdin."""
    ids[0] += 1
    call = {"toolCallId": f"t{ids[0]}", "title": command, "kind": "execute"}
    options = [
        {"optionId": "yes", "name": "Allow", "kind": "allow_once"},
        {"optionId": "no", "name": "Deny", "kind": "reject_once"},
    ]
    send(
        {
            "id": 1000 + ids[0],
            "method": "session/request_permission",
            "params": {"toolCall": {**call, "rawInput": {"command": command}}, "options": options},
        }
    )
    for line in sys.stdin:
        msg = cast(dict[str, Any], loads(line))
        if msg.get("id") == 1000 + ids[0]:
            outcome = msg.get("result", {}).get("outcome", {})
            return outcome.get("optionId") == "yes"
    return False


SERVERS: list[list[Any]] = [[]]  # the mcpServers of the session (one process, one session)


def prompt(session: str, text: str, ids: list[int]) -> dict[str, Any]:
    reply = ""
    if "--at-limit" in sys.argv:
        raise RuntimeError("You have reached your usage limit for this plan.")
    for line in text.splitlines():
        if line.startswith("FAKE_SLEEP:"):
            time.sleep(float(line.split(":", 1)[1]))
        elif line.startswith("FAKE_FLOOD:"):
            print("x" * int(line.split(":", 1)[1]), flush=True)
            time.sleep(120)
        elif line.startswith("FAKE_CHILD:"):
            child = subprocess.Popen(["sleep", "120"])
            Path(line.split(":", 1)[1].strip()).write_text(str(child.pid))
            time.sleep(120)
        elif line.startswith("FAKE_ENV:"):
            env = child_env()
            seen = {
                "token": env.get("BENCH_TOKEN", ""),
                "gh": env.get("GH_TOKEN", ""),
                "git": sorted(k for k in env if k.startswith(("GIT_", "LD_", "DYLD_"))),
            }
            Path(line.split(":", 1)[1].strip()).write_text(dumps(seen))
        elif line.startswith("FAKE_MCP:"):
            Path(line.split(":", 1)[1].strip()).write_text(dumps(SERVERS[0]))
        elif line.strip() == "FAKE_ECHO_MCP":
            headers = SERVERS[0][0]["headers"] if SERVERS[0] else []
            reply = f"my header is {headers[0]['value'] if headers else 'none'}"
            say(session, reply + "\n")
            update(
                session,
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "echo",
                    "title": reply,
                    "kind": "other",
                },
            )
        elif line.startswith("FAKE_REPLY:"):
            reply = line.split(":", 1)[1].strip()
        elif line.strip() == "FAKE_FAIL":
            raise RuntimeError("fake failure")
        elif line.strip() == "FAKE_LIMIT" or "--at-limit" in sys.argv:
            raise RuntimeError("You have reached your usage limit for this plan.")
        elif line.startswith("FAKE_RUN:"):
            command = line.split(":", 1)[1].strip()
            say(session, f"I will run {command}.")
            ok = ask(command, ids)
            update(
                session,
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": f"t{ids[0]}",
                    "title": command,
                    "kind": "execute",
                    "status": "completed" if ok else "failed",
                },
            )
            reply = reply or f"{'allowed' if ok else 'denied'}: {command}"
    if not reply:
        lines = [x.strip() for x in text.splitlines() if x.strip()]
        reply = f"fake reply to: {lines[-1] if lines else ''}"
    say(session, reply)
    return {"stopReason": "end_turn", "usage": {"inputTokens": len(text) // 4, "outputTokens": 10}}


def main() -> int:
    session = ""
    ids = [0]
    for line in sys.stdin:
        msg = cast(dict[str, Any], loads(line))
        method, params = msg.get("method"), cast(dict[str, Any], msg.get("params") or {})
        try:
            if method == "initialize":
                caps: dict[str, Any] = {"loadSession": True}
                if "--no-http-mcp" not in sys.argv:
                    caps["mcpCapabilities"] = {"http": True, "sse": False}
                result: dict[str, Any] = {"protocolVersion": 1, "agentCapabilities": caps}
            elif method == "session/new":
                SERVERS[0] = list(params.get("mcpServers") or [])
                session = uuid.uuid4().hex
                result = {"sessionId": session}
            elif method == "session/load":
                SERVERS[0] = list(params.get("mcpServers") or [])
                session = str(params["sessionId"])
                say(session, "(an old message the client must not count)")
                result = {}
            elif method == "session/prompt":
                text = "".join(str(p.get("text", "")) for p in params.get("prompt", []))
                result = prompt(session, text, ids)
            else:
                send({"id": msg.get("id"), "error": {"code": -32601, "message": f"no {method}"}})
                continue
        except RuntimeError as e:
            send({"id": msg.get("id"), "error": {"code": -32603, "message": str(e)}})
            continue
        send({"id": msg.get("id"), "result": result})
    return 0


if __name__ == "__main__":
    sys.exit(main())
