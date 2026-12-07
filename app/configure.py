"""Changes to the workspace from the forms: add an agent, an add-on; fix a
provider's path. Each edit keeps bench.toml's comments and is checked before it is written."""

import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from app import tomledit
from app.workspace import NAME, Workspace, WorkspaceError

ADDONS = Path(__file__).resolve().parent / "addons"


@dataclass(frozen=True, slots=True)
class Addon:
    name: str
    pitch: str
    with_: tuple[str, ...]
    table: dict[str, Any]


def addons() -> list[Addon]:
    raw = tomllib.loads((ADDONS / "addons.toml").read_text())
    out = []
    for name, t in raw.items():
        t = cast(dict[str, Any], t)
        table = {k: v for k, v in t.items() if k not in ("pitch", "with")}
        out.append(Addon(name, str(t.get("pitch", "")), tuple(t.get("with", [])), table))
    return out


def _edit(ws: Workspace, change) -> None:
    text = ws.toml.read_text()
    tomledit.write(ws.toml, change(text))


def add_agent(
    ws: Workspace,
    name: str,
    description: str,
    provider: str = "",
    shell: list[str] | None = None,
    write: bool = True,
    role: str = "",
    folder: bool = True,
    repos: list[str] | None = None,
    title: str = "",
) -> None:
    """An agent: [agents.<name>] and its role in agents/<name>.md. With `folder` it works like a
    Claude project: [agents.<name>.project] and projects/<name>/ (brief, decisions, risks,
    notes), its repos, and a role that makes it own what happens there and hand the work out."""
    name = name.strip().lower()
    if not NAME.match(name):
        raise WorkspaceError("An agent name is lowercase letters, digits and -, like acme-bi.")
    settings = ws.settings()
    if name in settings.agents:
        raise WorkspaceError(f"There is already an agent {name!r}.")
    repos = [r for r in (repos or []) if r.strip()]
    missing = [r for r in repos if not Path(r).expanduser().is_dir()]
    if missing:
        raise WorkspaceError(f"No folder at {missing[0]}.")
    folder = folder or bool(repos)
    title = title.strip() or name
    values: dict[str, object] = {
        "provider": provider or settings.agents[settings.lead].provider,
        "description": description.strip()
        or (f"Owns {title}: knows what happens there and hands the work out." if folder else ""),
        "shell": ["bench", *[c for c in (shell or OWNER_SHELL) if c and c != "bench"]],
        "write": write,
    }
    if folder:
        values["repo"] = "shared"  # it delegates; workers get their own branches

    def change(t: str) -> str:
        t = tomledit.add_table(t, f"agents.{name}", values)
        if folder:
            t = tomledit.add_table(t, f"agents.{name}.project", {"name": title, "repos": repos})
        return t

    _edit(ws, change)
    path = ws.home / "agents" / f"{name}.md"
    text = role.strip() or (owner_role(name, title) if folder else "")
    if text and not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text.rstrip() + "\n")
    if folder:
        brief = ws.ensure_project(name, title) / "PROJECT.md"
        if repos and "- Repos:\n" in brief.read_text():
            brief.write_text(
                brief.read_text().replace("- Repos:\n", f"- Repos: {', '.join(repos)}\n")
            )


def add_project(ws: Workspace, slug: str, name: str, repos: list[str], provider: str = "") -> None:
    """`bench setup`: an agent with its own folder for one engagement."""
    add_agent(ws, slug, "", provider, folder=True, repos=repos, title=name)


OWNER_SHELL = ["bench", "git", "ls", "cat", "grep"]


def owner_role(name: str, title: str) -> str:
    return (ADDONS / "owner.md").read_text().replace("{name}", name).replace("{title}", title)


def add_addon(ws: Workspace, name: str, provider: str) -> list[str]:
    """Add an add-on agent (and the agents it works with). Returns the names added."""
    found = {a.name: a for a in addons()}
    if name not in found:
        raise WorkspaceError(f"No add-on {name!r}.")
    have = ws.settings().agents
    added = []
    for n in (name, *found[name].with_):
        if n in have or n in added:
            continue
        table = {"provider": provider, **found[n].table}
        project = table.pop("project", None)
        if isinstance(project, dict):
            project = dict(project)
            source = ws.settings().self_.source
            if project.get("self") and not project.get("repos") and source:
                project["repos"] = [str(source)]

        def change(t: str, n=n, table=table, project=project) -> str:
            t = tomledit.add_table(t, f"agents.{n}", table)
            if isinstance(project, dict):
                t = tomledit.add_table(t, f"agents.{n}.project", project)
            return t

        _edit(ws, change)
        role = ADDONS / f"{n}.md"
        dest = ws.home / "agents" / f"{n}.md"
        if role.exists() and not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(role, dest)
        added.append(n)
    return added


def use_provider(ws: Workspace, provider: str) -> None:
    """Every agent with a table uses this provider (the worker follows the lead)."""
    text = ws.toml.read_text()
    for agent in ws.settings().agents:
        if tomledit.has_table(text, f"agents.{agent}"):
            text = tomledit.set_key(text, f"agents.{agent}", "provider", provider)
    tomledit.write(ws.toml, text)


def set_provider_command(ws: Workspace, provider: str, command: str) -> None:
    command = command.strip()
    if not command:
        raise WorkspaceError("Give the path of the CLI.")
    if provider not in ws.settings().providers:
        raise WorkspaceError(f"No provider {provider!r}.")
    _edit(ws, lambda t: tomledit.set_key(t, f"providers.{provider}", "command", command))


def add_mcp_server(ws: Workspace, server: str, agents: list[str]) -> list[str]:
    """Put an MCP server on these agents' `mcp` lists (bench.toml). Returns the agents that
    got it now; an agent that has it already is left as it is."""
    settings = ws.settings()
    added: list[str] = []
    text = ws.toml.read_text()
    for name in agents:
        agent = settings.agents.get(name)
        if agent is None:
            raise WorkspaceError(f"no agent {name}")
        if server in agent.mcp:
            continue
        table = "worker" if agent.worker else f"agents.{name}"
        if not tomledit.has_table(text, table):
            text = tomledit.add_table(text, table, {"mcp": [server]})
        else:
            text = tomledit.set_key(text, table, "mcp", [*agent.mcp, server])
        added.append(name)
    if added:
        tomledit.write(ws.toml, text)
    return added
