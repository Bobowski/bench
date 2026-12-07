"""Secrets for the agents: API keys and tokens that MCP servers and CLIs read from the
environment (GH_TOKEN, DATABRICKS_TOKEN, a server's API key).

They live in the private store (`app/keys.py`): the OS keychain, or a 0600 file outside the
workspace. Never in the workspace, never in git, never in a prompt.
Each run gets the secrets meant for its agent as environment variables. You set them in
Settings → Secrets or with `bench secret set NAME`; nothing shows a value again.

A secret with an agent list goes to those agents only. A GitHub token (GH_TOKEN, GITHUB_TOKEN,
GH_ENTERPRISE_TOKEN) without a list goes only to agents that work on GitHub (`gh` on the shell
list, or a GitHub MCP server); any other secret without a list goes to every agent.
"""

import re
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, cast

from stario.json import dumps, loads

from app.accounts import github_agent
from app.workspace import Agent, Settings, Workspace, WorkspaceError

NAME = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
GITHUB_NAMES = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN")


@dataclass(frozen=True, slots=True)
class Secret:
    name: str
    value: str
    agents: tuple[str, ...] = ()  # the agents that get it; empty: every agent
    updated: str = ""

    def for_agent(self, agent: Agent) -> bool:
        if self.agents:
            return agent.name in self.agents
        return github_agent(agent) if self.name in GITHUB_NAMES else True

    def users(self, settings: Settings) -> tuple[str, ...]:
        return tuple(a.name for a in settings.agents.values() if self.for_agent(a))


def load(ws: Workspace) -> list[Secret]:
    raw = ws.keys.get("secrets")
    if not raw:
        return []
    try:
        rows = loads(raw)
    except ValueError as e:
        raise WorkspaceError(f"the secrets in {ws.keys.where()} are not valid JSON: {e}") from e
    found: list[Secret] = []
    for row in cast(list[object], rows) if isinstance(rows, list) else []:
        r = cast(dict[str, Any], row) if isinstance(row, dict) else {}
        if "name" in r and "value" in r:
            agents = tuple(str(x) for x in cast(list[object], r.get("agents") or []))
            found.append(Secret(str(r["name"]), str(r["value"]), agents, str(r.get("updated", ""))))
    return found


def _save(ws: Workspace, items: list[Secret]) -> None:
    ws.keys.put("secrets", dumps([asdict(s) for s in sorted(items, key=lambda s: s.name)]))


def put(ws: Workspace, name: str, value: str, agents: tuple[str, ...] = ()) -> None:
    """Add a secret or replace its value."""
    name = name.strip()
    if not NAME.match(name):
        raise WorkspaceError("A secret's name is an environment variable: A-Z, 0-9 and _.")
    if not value:
        raise WorkspaceError("Write the value.")
    if name.startswith("BENCH_"):
        raise WorkspaceError("BENCH_ names are Bench's own.")
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    rest = [s for s in load(ws) if s.name != name]
    _save(ws, [*rest, Secret(name, value, agents, stamp)])


def remove(ws: Workspace, name: str) -> bool:
    items = load(ws)
    kept = [s for s in items if s.name != name]
    if len(kept) == len(items):
        return False
    _save(ws, kept)
    return True


def env_for(ws: Workspace, agent: Agent) -> dict[str, str]:
    """The secrets one agent's run gets. A broken file gives none, and the run goes on."""
    try:
        return {s.name: s.value for s in load(ws) if s.for_agent(agent)}
    except WorkspaceError:
        return {}
