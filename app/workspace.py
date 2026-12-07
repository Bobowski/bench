"""The Bench workspace: a folder of plain files you can read, edit, and keep in git.

```text
~/Bench/
  bench.toml            settings: providers, agents (a project is an agent's), sources
  BENCH.md              how the workspace works; every run reads it
  agents/<name>.md      the role of one agent
  memory/
    instructions.md     your standing rules; every run reads it
    index.md            one line per note; every run reads it
    notes/<topic>.md    facts and decisions, read when needed
    journal/<date>.md   the daily log the agents append to
  projects/<agent>/PROJECT.md  the project of one project agent: repos, people, links
  tasks/<id>.md         the progress file of one task
  skills/<name>/SKILL.md       a procedure an agent loads when needed
  drop/                 put a transcript or a mail export here; it becomes an event
  .bench/               the database and run logs (not for git; agents may not read it)
```
"""

import contextlib
import re
import secrets
import shutil
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from app.budget import Limit
from app.config import PASS_ENV
from app.keys import Keys

TEMPLATE = Path(__file__).resolve().parent / "workspace_template"
NAME = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
ALWAYS_READ = ("BENCH.md", "memory/instructions.md", "memory/index.md")
# The folders the memory page may show and edit. Nothing outside them, nothing hidden.
EDITABLE = ("BENCH.md", "agents", "memory", "projects", "tasks", "skills")
MAX_FILE = 200_000
KINDS = ("copilot", "cursor", "grok", "claude", "fake")


class WorkspaceError(Exception):
    """The workspace is missing or bench.toml is wrong; the message says what to fix."""


def parse_duration(text: str) -> float:
    """'90s', '15m', '2h', '1d' or a number of seconds."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*", text)
    if not m:
        raise WorkspaceError(f"not a duration: {text!r} (use 30s, 15m, 2h, 1d)")
    return float(m[1]) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m[2]]


@dataclass(frozen=True, slots=True)
class Provider:
    name: str
    kind: str  # one of KINDS
    command: str
    model: str = ""
    args: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Project:
    """The project of one project agent. Its slug is the agent's name: you talk about ACME with
    the agent `acme`, and every task that agent hands out works for ACME."""

    slug: str
    name: str
    repos: tuple[Path, ...] = ()
    fields: dict[str, str] = field(default_factory=dict)  # databricks_profile, fabric_workspace...
    base: str = ""  # the branch or commit new worktrees start from; empty: the repo's HEAD
    self_: bool = (
        False  # this project is Bench's own source: worktrees start from the running release
    )

    @property
    def folder_name(self) -> str:
        return f"projects/{self.slug}"


@dataclass(frozen=True, slots=True)
class Agent:
    name: str
    provider: str
    description: str
    model: str = ""
    shell: tuple[str, ...] = ("bench",)  # commands it may run without asking
    write: bool = True  # may edit files
    mcp: tuple[str, ...] = ()  # MCP servers it may use (names from the provider's config)
    args: tuple[str, ...] = ()  # extra provider flags, as is
    lead: bool = False
    parallel: int = 1  # tasks of this agent that may run at the same time
    repo: str = "worktree"  # worktree | lock | shared: how a task uses the project repo
    push: bool = False  # may run `git push` (it still asks you first: a rule in BENCH.md)
    project: Project | None = None  # its own folder and repos: [agents.<name>.project]
    worker: bool = False  # a fresh coding agent for one task, not one you talk to
    fallback: str = ""  # the provider that takes over when this one is at its limit or down
    skills: tuple[str, ...] = ()  # the skills it sees; empty: all of them
    fetch: tuple[str, ...] = ()  # web hosts it may fetch without asking (exact host names)
    daily: Limit = field(default_factory=Limit)  # daily_runs, daily_cost, daily_tokens


@dataclass(frozen=True, slots=True)
class DropSource:
    agent: str = "scribe"
    every: float = 10.0
    auto: bool = True  # each file becomes a task for `agent` at once


@dataclass(frozen=True, slots=True)
class DictationSettings:
    """Speech to text in every message box (see app/dictation.py)."""

    engine: str = "mac"  # mac | browser | off
    languages: tuple[str, ...] = ("",)  # "" = the Mac's language; the first is the default


@dataclass(frozen=True, slots=True)
class NotifySettings:
    """Notifications (app/notify.py): the desktop (macOS, Linux notify-send), the open browser
    tab, and an optional ntfy URL for your phone (no default: you pick the topic)."""

    desktop: bool = True
    # Only what needs you: questions and permission cards, failures of what you asked for,
    # your reminders. Add "done" for finished work.
    on: tuple[str, ...] = ("question", "failed", "reminder")
    ntfy: str = ""


@dataclass(frozen=True, slots=True)
class GithubSource:
    """Your GitHub notifications (review requests, mentions, CI) through the `gh` CLI."""

    enabled: bool = True
    every: float = 300.0


@dataclass(frozen=True, slots=True)
class GraphSource:
    enabled: bool = False
    client_id: str = ""
    tenant: str = "organizations"
    every: float = 900.0
    transcripts: bool = True
    chats: bool = False
    mail: bool = False
    mail_folder: str = "inbox"


@dataclass(frozen=True, slots=True)
class AccountSettings:
    """Sign-in settings (`[accounts]`, app/accounts.py).

    `client_metadata_url`: an HTTPS URL where you host Bench's Client ID Metadata Document (Bench
    on 127.0.0.1 cannot serve one); empty: dynamic registration. `github_client_id`: the client
    id of your own GitHub OAuth app (`[accounts.github] client_id`), for the device flow; Bench
    has no registered app of its own. `mcp`: a pre-registered client id (and scopes) per MCP
    server, `[accounts.mcp.<name>] client_id = "..."`.
    """

    client_metadata_url: str = ""
    github_client_id: str = ""
    mcp: dict[str, dict[str, str]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SelfSettings:
    """How Bench changes itself: where its source is, and how a new release is checked."""

    source: Path | None = None
    checks: tuple[str, ...] = ("uv run ruff check .", "uv run pyrefly check", "uv run pytest -q -x")
    approve: bool = True  # read but not used: an agent's upgrade always waits for your yes
    drain_timeout: float = 600.0
    start_timeout: float = 60.0
    probation: float = 20.0
    max_attempts: int = 3  # failed upgrades for one task before the agent must ask you


@dataclass(frozen=True, slots=True)
class Settings:
    lead: str
    max_parallel: int
    session_runs: int
    run_timeout: float
    max_depth: int
    max_fanout: int
    max_open_tasks: int
    max_retries: int  # failed subtasks of one task before the next one asks you first
    ask_timeout: float  # how long a run waits for your answer to a permission card
    providers: dict[str, Provider]
    agents: dict[str, Agent]
    drop: DropSource
    graph: GraphSource
    github: GithubSource = field(default_factory=GithubSource)
    dictation: DictationSettings = field(default_factory=DictationSettings)
    pass_env: tuple[str, ...] = PASS_ENV  # secret-looking env vars agents still get
    notify: NotifySettings = field(default_factory=NotifySettings)
    self_: SelfSettings = field(default_factory=SelfSettings)
    accounts: AccountSettings = field(default_factory=AccountSettings)
    daily: Limit = field(default_factory=Limit)  # [bench] daily_*: all agents together
    keep_runs: float = 30 * 86400.0  # [bench] keep_runs: run logs older than this go

    @property
    def projects(self) -> dict[str, Project]:
        """Every project agent's project, by the agent's name."""
        return {a.name: a.project for a in self.agents.values() if a.project is not None}

    def project_of(self, agent: str) -> str:
        """The project an agent owns ('' for the lead, the scribe, the specialists)."""
        a = self.agents.get(agent)
        return a.name if a is not None and a.project is not None else ""


def _strs(value: object, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise WorkspaceError(f"{where} must be a list of strings")
    return tuple(cast(list[str], value))


def _table(raw: dict[str, Any], key: str) -> dict[str, Any]:
    value = raw.get(key, {})
    if not isinstance(value, dict):
        raise WorkspaceError(f"[{key}] must be a table")
    return cast(dict[str, Any], value)


def parse_settings(raw: dict[str, Any]) -> Settings:
    """Check bench.toml and turn it into typed settings. Each error names the key to fix."""
    try:
        return _parse_settings(raw)
    except (ValueError, TypeError, AttributeError) as e:
        # A value of the wrong type (parallel = "four"): the engine loops must not stop on it.
        raise WorkspaceError(f"bench.toml: a value has the wrong type ({e})") from e


def _parse_settings(raw: dict[str, Any]) -> Settings:
    base = _table(raw, "bench")
    providers: dict[str, Provider] = {}
    for name, p in _table(raw, "providers").items():
        kind = str(p.get("kind", name))
        if kind not in KINDS:
            raise WorkspaceError(f"providers.{name}.kind must be one of {', '.join(KINDS)}")
        default_cmd = {"copilot": "copilot", "cursor": "cursor-agent", "grok": "grok"}
        default_cmd["claude"] = "claude"
        providers[name] = Provider(
            name=name,
            kind=kind,
            command=str(p.get("command", default_cmd.get(kind, ""))),
            model=str(p.get("model", "")),
            args=_strs(p.get("args", []), f"providers.{name}.args"),
        )
    lead = str(base.get("lead", "lead"))
    agents: dict[str, Agent] = {}
    for name, a in _table(raw, "agents").items():
        if not NAME.match(name):
            raise WorkspaceError(f"agents.{name}: a name is lowercase letters, digits and -")
        provider = str(a.get("provider", next(iter(providers), "")))
        if provider not in providers:
            raise WorkspaceError(f"agents.{name}.provider: no [providers.{provider}]")
        agents[name] = Agent(
            name=name,
            provider=provider,
            description=str(a.get("description", "")),
            model=str(a.get("model", "")),
            shell=_strs(a.get("shell", ["bench"]), f"agents.{name}.shell"),
            write=bool(a.get("write", True)),
            mcp=_strs(a.get("mcp", []), f"agents.{name}.mcp"),
            args=_strs(a.get("args", []), f"agents.{name}.args"),
            lead=name == lead,
            parallel=max(1, int(a.get("parallel", 1))),
            repo=_repo_mode(a.get("repo", "worktree"), name),
            push=bool(a.get("push", False)),
            project=_project(name, a["project"]) if "project" in a else None,
            fallback=_fallback(a.get("fallback", ""), f"agents.{name}", providers),
            skills=_strs(a.get("skills", []), f"agents.{name}.skills"),
            fetch=tuple(h.lower() for h in _strs(a.get("fetch", []), f"agents.{name}.fetch")),
            daily=_limit(a, f"agents.{name}"),
        )
    if lead not in agents:
        raise WorkspaceError(f"bench.lead = {lead!r}, but there is no [agents.{lead}]")
    if WORKER not in agents:
        agents[WORKER] = _worker(_table(raw, "worker"), agents[lead].provider, providers)
    if raw.get("projects"):
        slug = next(iter(_table(raw, "projects")))
        raise WorkspaceError(
            f"[projects.{slug}]: a project is an agent now. Move the table to "
            f"[agents.{slug}.project] (same keys: name, repos, base, self, ...) and give the "
            f'agent a description, for example "Owns the {slug} project".'
        )
    sources = _table(raw, "sources")
    d = cast(dict[str, Any], sources.get("drop", {}))
    g = cast(dict[str, Any], sources.get("graph", {}))
    gh = cast(dict[str, Any], sources.get("github", {}))
    drop = DropSource(
        agent=str(d.get("agent", "scribe")),
        every=parse_duration(str(d.get("every", "10s"))),
        auto=bool(d.get("auto", True)),
    )
    dc = _table(raw, "dictation")
    engine = str(dc.get("engine", "mac"))
    if engine not in ("mac", "browser", "off"):
        raise WorkspaceError("dictation.engine: use mac, browser, or off")
    langs = tuple(str(x) for x in cast(list[object], dc.get("languages", [""]))) or ("",)
    dictation = DictationSettings(engine=engine, languages=langs)
    github = GithubSource(
        enabled=bool(gh.get("enabled", True)), every=parse_duration(str(gh.get("every", "5m")))
    )
    graph = GraphSource(
        enabled=bool(g.get("enabled", False)),
        client_id=str(g.get("client_id", "")),
        tenant=str(g.get("tenant", "organizations")),
        every=parse_duration(str(g.get("every", "15m"))),
        transcripts=bool(g.get("transcripts", True)),
        chats=bool(g.get("chats", False)),
        mail=bool(g.get("mail", False)),
        mail_folder=str(g.get("mail_folder", "inbox")),
    )
    if drop.agent not in agents:  # Graph writes into drop/ too: this agent reads both
        raise WorkspaceError(f"sources.drop.agent: no [agents.{drop.agent}]")
    if graph.enabled and not graph.client_id:
        raise WorkspaceError("sources.graph.client_id is required when the source is enabled")
    return Settings(
        lead=lead,
        max_parallel=max(1, int(base.get("max_parallel", 3))),
        session_runs=max(1, int(base.get("session_runs", 30))),
        run_timeout=parse_duration(str(base.get("run_timeout", "45m"))),
        max_depth=max(0, int(base.get("max_depth", 3))),
        max_fanout=max(1, int(base.get("max_fanout", 8))),
        max_open_tasks=max(1, int(base.get("max_open_tasks", 40))),
        max_retries=max(1, int(base.get("max_retries", 3))),
        ask_timeout=parse_duration(str(base.get("ask_timeout", "15m"))),
        self_=_self_settings(_table(raw, "self")),
        accounts=_account_settings(_table(raw, "accounts")),
        providers=providers,
        agents=agents,
        drop=drop,
        graph=graph,
        github=github,
        dictation=dictation,
        pass_env=_strs(base["pass_env"], "bench.pass_env") if "pass_env" in base else PASS_ENV,
        notify=_notify_settings(_table(raw, "notify")),
        daily=_limit(base, "bench"),
        keep_runs=parse_duration(str(base.get("keep_runs", "30d"))),
    )


WORKER = "worker"
WORKER_SHELL = (
    "bench",
    "git",
    "gh",
    "ls",
    "cat",
    "grep",
    "find",
    "just",
    "uv",
    "npm",
    "make",
    "python3",
)


def _worker(raw: dict[str, Any], default_provider: str, providers: dict[str, Provider]) -> Agent:
    """`worker`: a new coding agent for each task an agent hands out without naming one. It
    works in its own branch, runs the checks, and reports. [worker] changes the defaults."""
    provider = str(raw.get("provider", default_provider))
    if provider not in providers:
        raise WorkspaceError(f"worker.provider: no [providers.{provider}]")
    return Agent(
        name=WORKER,
        provider=provider,
        description="A new coding agent for one task: it works in its own branch, runs the "
        "checks and reports. Hand out as many as the work needs (`bench task new` without "
        "--agent).",
        model=str(raw.get("model", "")),
        shell=_strs(raw["shell"], "worker.shell") if "shell" in raw else WORKER_SHELL,
        parallel=max(1, int(raw.get("parallel", 4))),
        worker=True,
        fallback=_fallback(raw.get("fallback", ""), "worker", providers),
        push=bool(raw.get("push", False)),
        fetch=tuple(h.lower() for h in _strs(raw.get("fetch", []), "worker.fetch")),
        daily=_limit(raw, "worker"),
    )


def _fallback(value: object, where: str, providers: dict[str, Provider]) -> str:
    name = str(value)
    if name and name not in providers:
        raise WorkspaceError(f"{where}.fallback: no [providers.{name}]")
    return name


def _project(agent: str, raw: object) -> Project:
    """[agents.<agent>.project]: the agent owns this project."""
    if not isinstance(raw, dict):
        raise WorkspaceError(f"agents.{agent}.project must be a table")
    p = cast(dict[str, Any], raw)
    where = f"agents.{agent}.project"
    repos = tuple(Path(r).expanduser() for r in _strs(p.get("repos", []), f"{where}.repos"))
    own = ("name", "repos", "base", "self")
    return Project(
        agent,
        str(p.get("name", agent)),
        repos,
        {k: str(v) for k, v in p.items() if k not in own},
        base=str(p.get("base", "")),
        self_=bool(p.get("self", False)),
    )


def _repo_mode(value: object, name: str) -> str:
    mode = str(value)
    if mode not in ("worktree", "lock", "shared"):
        raise WorkspaceError(f"agents.{name}.repo must be worktree, lock or shared")
    return mode


def _limit(raw: dict[str, Any], where: str) -> Limit:
    """daily_runs, daily_cost (in the CLI's currency, USD), daily_tokens; 0 = no limit."""
    try:
        limit = Limit(
            int(raw.get("daily_runs", 0)),
            float(raw.get("daily_cost", 0)),
            int(raw.get("daily_tokens", 0)),
        )
    except (TypeError, ValueError) as e:
        raise WorkspaceError(f"{where}.daily_*: a number ({e})") from e
    if limit.runs < 0 or limit.cost < 0 or limit.tokens < 0:
        raise WorkspaceError(f"{where}.daily_*: 0 or more")
    return limit


def _notify_settings(raw: dict[str, Any]) -> NotifySettings:
    ntfy = str(raw.get("ntfy", "")).strip()
    local = ntfy.startswith(("http://127.0.0.1", "http://localhost"))
    if ntfy and not (ntfy.startswith("https://") or local):
        raise WorkspaceError('notify.ntfy must be an https:// URL, like "https://ntfy.sh/<topic>"')
    return NotifySettings(
        desktop=bool(raw.get("desktop", True)),
        on=_strs(raw["on"], "notify.on") if "on" in raw else NotifySettings().on,
        ntfy=ntfy,
    )


def _account_settings(raw: dict[str, Any]) -> AccountSettings:
    gh = _table(raw, "github")
    servers: dict[str, dict[str, str]] = {}
    for name, value in _table(raw, "mcp").items():
        if not isinstance(value, dict):
            raise WorkspaceError(f"[accounts.mcp.{name}] must be a table")
        v = cast(dict[str, Any], value)
        scopes = _strs(v.get("scopes", []), f"accounts.mcp.{name}.scopes")
        servers[name] = {
            "client_id": str(v.get("client_id", "")),
            "scopes": " ".join(scopes),
        }
    url = str(raw.get("client_metadata_url", ""))
    if url and not url.startswith("https://"):
        raise WorkspaceError("accounts.client_metadata_url must be an https:// URL")
    return AccountSettings(url, str(gh.get("client_id", "")), servers)


def _self_settings(raw: dict[str, Any]) -> SelfSettings:
    default = SelfSettings()
    source = str(raw.get("source", "")).strip()
    return SelfSettings(
        source=Path(source).expanduser() if source else None,
        checks=_strs(raw["checks"], "self.checks") if "checks" in raw else default.checks,
        approve=bool(raw.get("approve", True)),
        drain_timeout=parse_duration(str(raw.get("drain_timeout", "10m"))),
        start_timeout=parse_duration(str(raw.get("start_timeout", "60s"))),
        probation=parse_duration(str(raw.get("probation", "20s"))),
        max_attempts=max(1, int(raw.get("max_attempts", 3))),
    )


@dataclass(frozen=True, slots=True)
class Skill:
    name: str
    description: str
    path: Path
    requires: tuple[str, ...] = ()  # programs it needs; without them no agent sees it


class Workspace:
    """Reads the workspace files. Settings load again when bench.toml changes."""

    def __init__(self, home: Path) -> None:
        self.home = home.expanduser().resolve()
        self._settings: Settings | None = None
        self._mtime = 0.0
        self._keys: Keys | None = None
        self._token = ""

    # Paths ------------------------------------------------------------------

    @property
    def toml(self) -> Path:
        return self.home / "bench.toml"

    @property
    def state(self) -> Path:
        return self.home / ".bench"

    @property
    def runs_dir(self) -> Path:
        return self.state / "runs"

    @property
    def worktrees_dir(self) -> Path:
        return self.state / "worktrees"

    @property
    def supervisor_dir(self) -> Path:
        """Files between the supervisor and the server: requests, notes, the drain flag."""
        return self.state / "supervisor"

    @property
    def drop_dir(self) -> Path:
        return self.home / "drop"

    def task_file(self, task_id: int) -> Path:
        return self.home / "tasks" / f"{task_id}.md"

    def journal_file(self, day: str) -> Path:
        return self.home / "memory" / "journal" / f"{day}.md"

    def exists(self) -> bool:
        return self.toml.is_file()

    # Settings ----------------------------------------------------------------

    def settings(self) -> Settings:
        if not self.exists():
            raise WorkspaceError(f"no workspace at {self.home}: run `bench init {self.home}`")
        mtime = self.toml.stat().st_mtime
        if self._settings is None or mtime != self._mtime:
            try:
                raw = tomllib.loads(self.toml.read_text())
            except tomllib.TOMLDecodeError as e:
                raise WorkspaceError(f"bench.toml: {e}") from e
            self._settings = parse_settings(raw)
            self._mtime = mtime
        return self._settings

    @property
    def keys(self) -> Keys:
        """The private store outside the workspace: the owner token and the secrets."""
        if self._keys is None:
            self._keys = Keys(self.home)
        return self._keys

    def token(self) -> str:
        """The owner's API token: your `bench` CLI and the supervisor send it. It lives in the
        OS keychain (or a 0600 file outside the workspace), never in a file an agent can read.
        An agent run gets its own token, which ends with the run (`app/api.py`)."""
        if self._token:
            return self._token
        value = (self.keys.get("token") or "").strip()
        if not value:
            value = secrets.token_urlsafe(32)
            self.keys.put("token", value)
        self._token = value
        return value

    # Files -------------------------------------------------------------------

    def read(self, rel: str, limit: int = MAX_FILE) -> str:
        path = self.home / rel
        if not path.is_file():
            return ""
        return path.read_text(errors="replace")[:limit]

    def agent_role(self, name: str) -> str:
        return self.read(f"agents/{name}.md")

    def skills(self, agent: Agent | None = None) -> list[Skill]:
        """Each skills/<name>/SKILL.md, with the `description:` line of its front matter.

        With an agent: only the skills on its `skills` list (all when the list is empty), and
        only those whose `requires:` programs are on this laptop (`requires: databricks`)."""
        found: list[Skill] = []
        for path in sorted((self.home / "skills").glob("*/SKILL.md")):
            text = path.read_text(errors="replace")[:2000]
            m = re.search(r"^description:\s*(.+)$", text, re.MULTILINE)
            r = re.search(r"^requires:\s*(.+)$", text, re.MULTILINE)
            needs = tuple(x for x in re.split(r"[,\s\[\]\"']+", r[1]) if x) if r else ()
            skill = Skill(path.parent.name, m[1].strip() if m else "", path, needs)
            if agent is not None and agent.skills and skill.name not in agent.skills:
                continue
            if agent is not None and not all(shutil.which(x) for x in needs):
                continue
            found.append(skill)
        return found

    def resolve(self, rel: str) -> Path | None:
        """A path the UI may show or edit: inside EDITABLE, a Markdown file, not hidden."""
        rel = rel.strip().lstrip("/")
        if rel == "bench.toml":
            return self.toml  # editable too; the Files page checks it before saving
        if not rel or ".." in Path(rel).parts or any(p.startswith(".") for p in Path(rel).parts):
            return None
        if not (rel in EDITABLE or rel.split("/", 1)[0] in EDITABLE):
            return None
        path = (self.home / rel).resolve()
        if not path.is_relative_to(self.home):
            return None
        if path.exists() and path.is_dir():
            return path
        return path if path.suffix == ".md" else None

    def files(self) -> list[str]:
        """Every Markdown file the memory page lists, as paths relative to the workspace."""
        out: list[str] = []
        for top in EDITABLE:
            p = self.home / top
            if p.is_file():
                out.append(top)
            elif p.is_dir():
                out += sorted(
                    str(f.relative_to(self.home))
                    for f in p.rglob("*.md")
                    if not any(part.startswith(".") for part in f.relative_to(self.home).parts)
                )
        return out

    def project_files(self, slug: str, limit: int = 30) -> list[str]:
        """Files of a project that are not Markdown (attachments, charts, exports), newest first."""
        folder = self.home / "projects" / slug
        found = [
            f
            for sub in ("inbox", "out", "reports", "adr")
            if (folder / sub).is_dir()
            for f in (folder / sub).rglob("*")
            if f.is_file() and f.suffix != ".md" and not f.name.startswith(".")
        ]
        found.sort(key=lambda f: f.stat().st_mtime, reverse=True)
        return [str(f.relative_to(self.home)) for f in found[:limit]]

    def prepend_line(self, path: Path, line: str) -> None:
        """Add a list line at the top of a file's list (after its title and notes)."""
        text = path.read_text() if path.exists() else f"# {path.stem.capitalize()}\n\n"
        lines = text.splitlines()
        at = next((i for i, x in enumerate(lines) if x.lstrip().startswith("- ")), len(lines))
        lines.insert(at, line)
        path.write_text("\n".join(lines).rstrip("\n") + "\n")

    def append_journal(self, day: str, line: str) -> None:
        path = self.journal_file(day)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            if f.tell() == 0:
                f.write(f"# {day}\n\n")
            f.write(f"- {line}\n")

    def ensure_project(self, slug: str, name: str = "") -> Path:
        """projects/<slug>/ with PROJECT.md, decisions.md, risks.md, notes/, inbox/, out/."""
        folder = self.home / "projects" / slug
        for sub in ("notes", "inbox", "out", "adr", "reports"):
            (folder / sub).mkdir(parents=True, exist_ok=True)
        files = {
            "PROJECT.md": (TEMPLATE / "projects" / "example" / "PROJECT.md").read_text()
            if (TEMPLATE / "projects" / "example" / "PROJECT.md").exists()
            else f"# {name or slug}\n",
            "decisions.md": f"# Decisions: {name or slug}\n\n"
            "<!-- One line each, newest first: date, decision, who decided, why. -->\n",
            "risks.md": f"# Risks: {name or slug}\n\n"
            "<!-- One line each: risk, impact (high/medium/low), owner, what we do about it. -->\n",
        }
        for fname, text in files.items():
            path = folder / fname
            if not path.exists():
                text = re.sub(r"\nReplace this file.*?\n", "\n", text, count=1)
                path.write_text(text.replace("Example engagement", name or slug))
        return folder

    def ensure_task_file(self, task_id: int, title: str, brief: str, project: str) -> Path:
        path = self.task_file(task_id)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            head = f"# Task {task_id}: {title}\n\n"
            meta = f"Project: {project}\n\n" if project else ""
            path.write_text(
                f"{head}{meta}## Brief\n\n{brief}\n\n## Progress\n\n"
                "<!-- The agent keeps this list: done, next, blocked. -->\n"
            )
        return path


def private_state(state: Path) -> None:
    """`.bench/` holds your chats, the run logs and the database: only you read it (0700; the
    database and the logs 0600). Agents run as you, so this is about other users of the
    machine."""
    state.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        state.chmod(0o700)
    for pattern in ("bench.sqlite3*", "logs/*", "*.json"):
        for path in state.glob(pattern):
            with contextlib.suppress(OSError):
                if path.is_file():
                    path.chmod(0o600)


def init_workspace(home: Path, force: bool = False) -> list[str]:
    """Copy the template into `home`. An existing file stays unless `force`."""
    home = home.expanduser()
    written: list[str] = []
    for src in sorted(TEMPLATE.rglob("*")):
        if src.is_dir() or src.name == ".DS_Store":
            continue
        rel = src.relative_to(TEMPLATE)
        dest = home / rel
        if dest.exists() and not force:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        written.append(str(rel))
    for folder in ("drop", "tasks", "memory/notes", "memory/journal", ".bench/runs"):
        (home / folder).mkdir(parents=True, exist_ok=True)
    Workspace(home).token()
    return written
