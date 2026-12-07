"""How a run gets the MCP servers Bench signed in to, and how their tokens stay out of the logs.

- An ACP CLI whose `initialize` says `agentCapabilities.mcpCapabilities.http`: the servers go in
  `session/new` and `session/load` as `{"type": "http", "name", "url", "headers": [...]}`.
- Claude Code: a per-run `--mcp-config` file (0600, in the private store's folder, deleted after
  the run) with `--strict-mcp-config`. Each Bench server gets a `headersHelper` that runs
  `bench mcp-token <server>` with the run's own token, so a long run gets a fresh token; the
  agent's other servers are copied from Claude Code's own config, so strict mode loses none.
- Anything else (a stdio server, a CLI without HTTP MCP): the CLI's own sign-in.

`Redactor` replaces every token a run got with `[redacted]` on each line Bench records.
"""

import shlex
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from stario.json import dumps

from app.keys import write_private

REDACTED = "[redacted]"


@dataclass(frozen=True, slots=True)
class McpGrant:
    """One MCP server a run may use, with the token Bench signed in with ('' for a server
    that needs no sign-in)."""

    name: str
    url: str
    token: str = ""

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}


def acp_servers(grants: tuple[McpGrant, ...]) -> list[dict[str, Any]]:
    """The `mcpServers` of an ACP session (the HTTP transport)."""
    return [
        {
            "type": "http",
            "name": g.name,
            "url": g.url,
            "headers": [{"name": k, "value": v} for k, v in g.headers().items()],
        }
        for g in grants
    ]


def helper_command(server: str) -> str:
    """The `headersHelper` of a Bench server: `bench mcp-token <server>`, from Bench's own
    install. '' when there is no `bench` next to this Python (then the header is static)."""
    exe = Path(sys.executable).parent / "bench"
    return shlex.join([str(exe), "mcp-token", server]) if exe.exists() else ""


def claude_config(
    grants: tuple[McpGrant, ...], others: dict[str, dict[str, Any]], helper: bool = True
) -> dict[str, Any]:
    """The `--mcp-config` of one Claude Code run: Bench's servers, and the agent's other
    servers as Claude Code's own config has them."""
    servers: dict[str, Any] = {name: spec for name, spec in others.items()}
    for g in grants:
        entry: dict[str, Any] = {"type": "http", "url": g.url}
        command = helper_command(g.name) if helper and g.token else ""
        if command:
            entry["headersHelper"] = command
        elif g.token:
            entry["headers"] = g.headers()
        servers[g.name] = entry
    return {"mcpServers": servers}


def write_claude_config(path: Path, config: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_private(path, dumps(config))
    return path


@dataclass(slots=True)
class Redactor:
    """Replaces known secret values on a line before Bench records or shows it. `add` teaches
    it a token the run gets later (a fresh one from `bench mcp-token`)."""

    values: tuple[str, ...] = ()

    @classmethod
    def of(cls, *values: str) -> Redactor:
        # Short values would hide ordinary words; real tokens are long.
        kept = sorted({v for v in values if v and len(v) >= 8}, key=len, reverse=True)
        return cls(tuple(kept))

    def add(self, *values: str) -> None:
        self.values = Redactor.of(*self.values, *values).values

    def __call__(self, line: str) -> str:
        for v in self.values:
            if v in line:
                line = line.replace(v, REDACTED)
        return line
