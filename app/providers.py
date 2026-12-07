"""The agent CLIs Bench uses as providers, and the rules for what an agent may do.

Bench calls no model API itself. A run starts one CLI process and keeps two things: the provider
session id (to resume later) and the final answer. Two drivers:

- ACP (`app/acp.py`): GitHub Copilot (`copilot --acp --stdio`), Cursor (`cursor-agent acp`),
  Grok Build (`grok agent stdio`) and the test agent speak the Agent Client Protocol. The CLI
  asks Bench before each tool call it would ask a person about; `decide` answers.
- Claude Code (`claude -p --output-format stream-json`): its tested headless mode. Its rules go on
  the command line, because it does not ask during a run.
"""

import fnmatch
import os
import re
import shlex
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from stario.json import loads

from app.mcpaccess import McpGrant
from app.workspace import Agent, Provider

ACP_KINDS = ("copilot", "cursor", "grok", "fake")
# The arguments that start each CLI as an ACP agent on stdin and stdout.
ACP_ARGS = {
    "copilot": ("--acp", "--stdio"),
    "cursor": ("acp",),
    "grok": ("agent", "stdio"),
}
# A CLI that takes the model as a flag; the others get it over ACP when they offer it.
MODEL_FLAG = {"copilot": "--model", "cursor": "--model"}


@dataclass(frozen=True, slots=True)
class RunRequest:
    prompt: str
    cwd: Path
    home: Path
    agent: Agent
    provider: Provider
    session_id: str = ""
    extra_dirs: tuple[Path, ...] = ()
    thread: str = ""  # where the run answers: a chat, your log, a task
    scope: Scope = field(default_factory=lambda: Scope())
    mcp: tuple[McpGrant, ...] = ()  # the MCP servers Bench signed in to for this run
    mcp_config: Path | None = None  # Claude Code: the per-run --mcp-config file

    @property
    def model(self) -> str:
        return self.agent.model or self.provider.model


@dataclass(slots=True)
class RunState:
    """What a driver learns from one run."""

    session_id: str = ""
    final: str = ""
    errors: list[str] = field(default_factory=list)
    cost: float | None = None
    tokens: int | None = None
    turns: int | None = None

    def answer(self) -> str:
        return self.final.strip()


def is_acp(provider: Provider) -> bool:
    return provider.kind in ACP_KINDS


def command(req: RunRequest) -> list[str]:
    """The command line of a run. An ACP run gets its prompt over the protocol; Claude Code
    reads it on stdin, so it stays off the command line where `ps` would show it."""
    p, a = req.provider, req.agent
    if p.kind == "fake":
        return [sys.executable, "-m", "app.fake_agent", *p.args]
    if is_acp(p):
        flag = MODEL_FLAG.get(p.kind)
        model = [flag, req.model] if flag and req.model else []
        return [p.command, *p.args, *model, *a.args, *ACP_ARGS[p.kind]]
    return claude_command(req)


def claude_command(req: RunRequest) -> list[str]:
    """Claude Code does not ask during a run: its rules go on the command line. A rule that
    is not on the allowed list is a no."""
    a, scope = req.agent, req.scope
    cmd = [req.provider.command, *req.provider.args, "-p"]
    cmd += ["--output-format", "stream-json", "--verbose", "--add-dir", str(req.home)]
    for d in req.extra_dirs:
        if not scope.blocks(d):
            cmd += ["--add-dir", str(d)]
    if scope.quarantine:
        # Outside content in this run: only `bench`, writes only in the task folder, no MCP,
        # no web fetch.
        tools = ["Read", "Grep", "Glob", "Bash(bench:*)"]
        if a.write:
            tools += [
                f"{t}({_claude_path(d)}/**)" for d in scope.writable for t in ("Edit", "Write")
            ]
        cmd += ["--allowedTools", ",".join(tools)]
    elif "*" in a.shell:
        cmd += ["--permission-mode", "bypassPermissions"]
    else:
        tools = ["Read", "Grep", "Glob"] + [f"Bash({name}:*)" for name in a.shell]
        if a.write:
            tools += ["Edit", "Write"]
        tools += [f"mcp__{server}" for server in a.mcp]
        tools += [f"WebFetch(domain:{host})" for host in a.fetch]
        cmd += ["--allowedTools", ",".join(tools)]
    deny = [f"Bash({rule}:*)" for rule in denied(a)]
    for path, folder in scope.claude_paths():
        spec = f"{_claude_path(path)}/**" if folder else _claude_path(path)
        deny += [f"{t}({spec})" for t in ("Read", "Edit", "Write")]
    cmd += ["--disallowedTools", ",".join(deny)]
    if req.mcp_config is not None:
        # Bench signs in to some of the agent's servers: the run gets exactly the servers in
        # this file (Bench's, and the agent's others copied from Claude Code's config).
        cmd += ["--mcp-config", str(req.mcp_config), "--strict-mcp-config"]
    if req.session_id:
        cmd += ["--resume", req.session_id]
    if req.model:
        cmd += ["--model", req.model]
    return [*cmd, *a.args]


def _claude_path(path: Path) -> str:
    """An absolute path in a Claude Code permission rule starts with two slashes."""
    return "/" + str(path)


# What an agent may do -------------------------------------------------------------

# Bench's own files under .bench/ that no agent may read or change. The folder itself is
# protected too; only .bench/worktrees/ (the agents' own checkouts) is open.
STATE_FILES = (
    "token",
    "secrets.json",
    "graph.json",
    "supervisor",
    "bench.sqlite3",
    "bench.sqlite3-wal",
    "bench.sqlite3-shm",
    "releases",
    "runs",
    "logs",
    "hooks",
    "bin",
    "smoke.json",
)
STATE_FOLDERS = ("supervisor", "releases", "runs", "logs", "hooks", "bin")
OPEN_STATE = ("worktrees",)


@dataclass(frozen=True, slots=True)
class Scope:
    """Where a run works and what it may never touch.

    `protected`: files and folders no agent reads or changes (`.bench/`, `bench.toml`, the
    private store). `open`: folders inside a protected one that stay open (the worktrees).
    `quarantine`: the run reads outside content, so its rules are narrowed; `writable` is
    then the only place it may write without asking.
    """

    cwd: Path | None = None
    protected: tuple[Path, ...] = ()
    open: tuple[Path, ...] = ()
    quarantine: bool = False
    writable: tuple[Path, ...] = ()
    state: Path | None = None  # the workspace's .bench/, for Claude Code's rules

    @classmethod
    def for_workspace(
        cls,
        home: Path,
        cwd: Path | None = None,
        private: Path | None = None,
        db_path: Path | None = None,
        quarantine: bool = False,
        writable: tuple[Path, ...] = (),
    ) -> Scope:
        state = home / ".bench"
        protected = [state, home / "bench.toml"]
        if private is not None:
            protected.append(private)
        if db_path is not None:
            protected += [db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm")]
        return cls(
            cwd=cwd,
            protected=tuple(_real(p) for p in protected),
            open=tuple(_real(state / name) for name in OPEN_STATE),
            quarantine=quarantine,
            writable=tuple(_real(p) for p in writable),
            state=_real(state),
        )

    def blocks(self, path: Path) -> bool:
        """True when `path` is (inside) a protected file or folder and not in an open one."""
        p = _real(path)
        if any(p == o or o in p.parents for o in self.open):
            return False
        return any(p == q or q in p.parents for q in self.protected)

    def inside(self, path: Path, folders: tuple[Path, ...]) -> bool:
        p = _real(path)
        return any(p == f or f in p.parents for f in folders)

    def resolve(self, raw: str) -> Path:
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = (self.cwd or Path.cwd()) / p
        return p

    def claude_paths(self) -> list[tuple[Path, bool]]:
        """(path, is a folder) for Claude Code's deny rules. Its rules cannot open a folder
        inside a denied one, so .bench/ is listed by its parts, without the worktrees."""
        out: list[tuple[Path, bool]] = []
        names = set(STATE_FILES)
        if self.state is not None and self.state.is_dir():
            names |= {p.name for p in self.state.iterdir() if p.name not in OPEN_STATE}
        for q in self.protected:
            if q == self.state:
                out += [
                    (q / n, (q / n).is_dir() if (q / n).exists() else n in STATE_FOLDERS)
                    for n in sorted(names)
                ]
            else:
                out.append((q, q.is_dir()))
        return out


def _real(path: Path) -> Path:
    """The path with `..`, `~` and symbolic links followed, so a link cannot hide a target."""
    try:
        return path.expanduser().resolve()
    except OSError, RuntimeError:
        return Path(os.path.normpath(path.expanduser()))


# `bench` commands that only you run: an agent never gets them.
OWNER_COMMANDS = (
    "secret",
    "open",
    "serve",
    "init",
    "setup",
    "connect",
    "graph",
    "rollback",
    "answer",
    "token",
    "account",
    "mcp",
    # Claude Code's headersHelper runs `bench mcp-token` outside the agent's tools; an agent
    # never runs it itself (it would print a token into the conversation).
    "mcp-token",
    # pass 3: the audit trail, backups, the background service, live CLI checks
    "audit",
    "backup",
    "restore",
    "service",
    "doctor",
)
# git options that set config or the programs git runs: `-c core.pager=...` runs a program.
GIT_DENIED_OPTIONS = ("-c", "--config-env", "--exec-path")
# git options that take the next word as their value.
GIT_VALUE_OPTIONS = (
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--config-env",
    "--super-prefix",
    "--list-cmds",
    "--attr-source",
)


def denied(agent: Agent) -> tuple[str, ...]:
    """Commands an agent may never run, even when its `shell` list allows the program:
    `git push` (unless `push = true`); `git -c`, `--config-env` and `--exec-path`, which can
    run any program; the `bench` commands that only you run."""
    rules = ["git -c", "git --config-env", "git --exec-path"]
    if not agent.push:
        rules.append("git push")
    rules += [f"bench {c}" for c in OWNER_COMMANDS]
    return tuple(rules)


READ_KINDS = ("read", "search", "think")
EDIT_KINDS = ("edit", "delete", "move")
SHELLS = ("sh", "bash", "zsh", "dash", "ksh", "fish")
_OPS = frozenset(";&|()<>")
# What a command may not hide behind: a variable, a substitution, `eval`, a here-string, or a
# variable that changes what git or the loader runs. Bench cannot tell what such a line runs,
# so it asks you.
_EXPANSION = re.compile(r"\$[\w{(@*#?!$-]|`|<<<")
_UNSAFE_ASSIGN = re.compile(r"(^|[\s;&|(])(export\s+|env\s+(-\S+\s+)*)?(GIT_|LD_|DYLD_)\w*=")
_GLOB = re.compile(r"[*?\[]")


def _substitutions(cmd: str) -> list[str]:
    """The commands inside `$(...)` and backticks (quoted or not: they run either way)."""
    found = re.findall(r"`([^`]*)`", cmd)
    start = cmd.find("$(")
    while start != -1:
        depth, i = 1, start + 2
        while i < len(cmd) and depth:
            depth += {"(": 1, ")": -1}.get(cmd[i], 0)
            i += 1
        found.append(cmd[start + 2 : i - 1 if depth == 0 else i])
        start = cmd.find("$(", i)
    return found


@dataclass(slots=True)
class Shell:
    """What a command line runs: each simple command as words, whether it writes a file, and
    every word (redirection targets too)."""

    parts: list[list[str]] = field(default_factory=list)
    writes: bool = False
    words: list[str] = field(default_factory=list)


def _tokens(cmd: str) -> list[str]:
    lex = shlex.shlex(cmd.replace("\n", " ; "), posix=True, punctuation_chars=";&|()<>")
    lex.whitespace_split = True
    try:
        return list(lex)
    except ValueError:  # an open quote: read it as plain words
        return cmd.replace("\n", " ; ").split()


def parse_shell(cmd: str, depth: int = 0) -> Shell:
    """Split a command line on `;`, `&&`, `||`, `|`, `&`, `(`, `)` and new lines. The commands
    in `$(...)`, backticks, `bash -c "..."` and `eval ...` count too, so a rule cannot hide in
    them."""
    out = Shell()
    tokens = _tokens(cmd)
    out.words = [t for t in tokens if not (set(t) <= _OPS)]
    words: list[str] = []
    redirect = ""
    for token in [*tokens, ";"]:
        if redirect:
            out.writes |= ">" in redirect and token != "/dev/null" and not token.isdecimal()
            redirect = ""
            if not (set(token) <= _OPS):
                continue
        if token and set(token) <= _OPS:
            if ("<" in token or ">" in token) and not set(token) & set("()"):
                redirect = token
                continue
            while words and re.fullmatch(r"[A-Za-z_]\w*=.*", words[0]):
                words = words[1:]  # FOO=1 cmd
            if words:
                out.parts.append(words)
            words = []
            continue
        words.append(token)
    if depth < 3:
        nested = _substitutions(cmd)
        for part in out.parts:
            name = Path(part[0]).name
            if name == "eval":
                nested.append(" ".join(part[1:]))
            elif name in SHELLS and "-c" in part[:-1]:
                nested.append(part[part.index("-c") + 1])
        for text in nested:
            inner = parse_shell(text, depth + 1)
            out.parts += inner.parts
            out.writes |= inner.writes
            out.words += inner.words
    return out


def _program(words: list[str]) -> tuple[int, str]:
    """The index and name of the program a simple command runs (`env git` runs git)."""
    i = 0
    while i < len(words) and Path(words[i]).name in ("env", "command", "nice", "nohup", "time"):
        i += 1
        while i < len(words) and (words[i].startswith("-") or "=" in words[i]):
            i += 1
    return (i, Path(words[i]).name) if i < len(words) else (len(words), "")


def git_parts(args: list[str]) -> tuple[list[str], str, list[str]]:
    """git's global options, its subcommand, and the rest: `git -C repo push origin` is
    (['-C', 'repo'], 'push', ['origin'])."""
    opts: list[str] = []
    i = 0
    while i < len(args) and args[i].startswith("-"):
        word = args[i]
        opts.append(word)
        if word in GIT_VALUE_OPTIONS and i + 1 < len(args):
            opts.append(args[i + 1])
            i += 1
        i += 1
    return opts, args[i] if i < len(args) else "", args[i + 1 :]


def _subcommand(name: str, args: list[str]) -> str:
    if name == "git":
        return git_parts(args)[1]
    return next((a for a in args if not a.startswith("-")), "")


def _git_denied(args: list[str], agent: Agent) -> str:
    """Why this git command is denied ('' when it is not)."""
    opts, sub, rest = git_parts(args)
    for o in opts:
        for bad in GIT_DENIED_OPTIONS:
            glued = bad == "-c" and o.startswith("-c") and o != "-c" and not o.startswith("--")
            if o == bad or o.startswith(bad + "=") or glued:
                return f"git {bad}"
    if sub == "push" and not agent.push:
        return "git push"
    if sub == "config":
        reads = ("--get", "--get-all", "--get-regexp", "--list", "-l", "--show-origin")
        if (
            not any(r in rest for r in reads)
            and len([r for r in rest if not r.startswith("-")]) != 1
        ):
            return "git config"  # setting a value: core.pager, an alias, a hook path
    return ""


def denial(words: list[str], agent: Agent) -> str:
    """Why this simple command is denied ('' when it is not)."""
    i, name = _program(words)
    args = words[i + 1 :]
    if name == "git":
        return _git_denied(args, agent)
    if name == "bench" and _subcommand(name, args) in OWNER_COMMANDS:
        return f"bench {_subcommand(name, args)}"
    return ""


def risky(cmd: str) -> bool:
    """True when Bench cannot tell what the line runs: a variable, a substitution, `eval`, a
    shell's `-c`, a here-string, or a GIT_*, LD_* or DYLD_* variable."""
    if _EXPANSION.search(cmd) or _UNSAFE_ASSIGN.search(cmd):
        return True
    for part in parse_shell(cmd).parts:
        _, name = _program(part)
        if name in ("eval", "exec", "source", "."):
            return True
        if name in SHELLS and any(w.startswith("-") and "c" in w.lstrip("-") for w in part[1:]):
            return True
    return False


def names_protected(cmd: str, scope: Scope) -> bool:
    """True when a command names a file or folder no agent may touch (also through a glob)."""
    if not scope.protected:
        return False
    for word in parse_shell(cmd).words:
        candidates = [word]
        if "=" in word:
            candidates.append(word.split("=", 1)[1])  # --git-dir=.bench/x, FILE=.bench/token
        for raw in candidates:
            if not raw or raw.startswith("-") and "/" not in raw:
                continue
            if _GLOB.search(raw):
                if any(scope.blocks(p) for p in _expand(scope.resolve(raw))):
                    return True
                continue
            if scope.blocks(scope.resolve(raw)):
                return True
    return False


def _expand(pattern: Path, limit: int = 2000) -> list[Path]:
    """The paths a shell glob names, hidden ones too (a shell's `.ben?` finds `.bench`)."""
    found = [Path(pattern.anchor or "/")]
    for part in pattern.parts[1:]:
        if not _GLOB.search(part):
            found = [f / part for f in found]
            continue
        nxt: list[Path] = []
        for folder in found:
            try:
                nxt += [e for e in folder.iterdir() if fnmatch.fnmatchcase(e.name, part)]
            except OSError:
                continue
        found = nxt[:limit]
    return found


def command_of(tool: dict[str, Any]) -> str:
    """The shell command of a tool call, from its raw input (each CLI names it a bit
    differently) or, last, its title."""
    raw = tool.get("rawInput")
    if isinstance(raw, dict):
        r = cast(dict[str, Any], raw)
        for key in ("command", "cmd", "commandLine", "script"):
            value = r.get(key)
            if isinstance(value, list):
                return shlex.join(str(v) for v in cast(list[object], value))
            if isinstance(value, str) and value.strip():
                return value
    return str(tool.get("title", "")) if tool.get("kind") == "execute" else ""


_PATH_KEYS = (
    "path",
    "file_path",
    "filePath",
    "abs_path",
    "absolutePath",
    "target_file",
    "file",
    "filename",
    "notebook_path",
    "source",
    "destination",
    "dir",
    "directory",
)


def paths_of(tool: dict[str, Any]) -> list[str]:
    """The files a tool call names: its locations and the path fields of its raw input."""
    found: list[str] = []
    for loc in cast(list[object], tool.get("locations") or []):
        if isinstance(loc, dict) and isinstance(cast(dict[str, Any], loc).get("path"), str):
            found.append(cast(dict[str, Any], loc)["path"])
    raw = tool.get("rawInput")
    if isinstance(raw, dict):
        r = cast(dict[str, Any], raw)
        for key in _PATH_KEYS:
            value = r.get(key)
            if isinstance(value, str) and value.strip():
                found.append(value)
        for value in cast(list[object], r.get("paths") or []):
            if isinstance(value, str):
                found.append(value)
    return found


def url_of(tool: dict[str, Any]) -> str:
    raw = tool.get("rawInput")
    if isinstance(raw, dict):
        for key in ("url", "uri", "href"):
            value = cast(dict[str, Any], raw).get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    m = re.search(r"https?://\S+", str(tool.get("title", "")))
    return m.group(0) if m else ""


def fetch_host(tool: dict[str, Any]) -> str:
    try:
        return (urlsplit(url_of(tool)).hostname or "").lower()
    except ValueError:
        return ""


_MCP_TITLE = re.compile(r"mcp__([A-Za-z0-9_.-]+?)__([A-Za-z0-9_.-]+)")
_SERVER_KEYS = ("serverName", "server_name", "mcpServer", "mcp_server", "mcpServerName", "server")
_TOOL_KEYS = ("toolName", "tool_name", "tool", "name")


def mcp_tool(tool: dict[str, Any]) -> tuple[str, str] | None:
    """(server, tool) of an MCP tool call, when the CLI says it exactly: in `_meta` (one level
    deep), or as a whole `mcp__<server>__<tool>` name. The raw input is the model's own text,
    so a server name there does not count. None: Bench cannot tell, and it asks."""
    meta = tool.get("_meta")
    blocks: list[dict[str, Any]] = []
    if isinstance(meta, dict):
        m = cast(dict[str, Any], meta)
        blocks.append(m)
        blocks += [cast(dict[str, Any], v) for v in m.values() if isinstance(v, dict)]
    for b in blocks:
        server = next((b[k] for k in _SERVER_KEYS if isinstance(b.get(k), str) and b[k]), "")
        name = next((b[k] for k in _TOOL_KEYS if isinstance(b.get(k), str) and b[k]), "")
        if server:
            return str(server), str(name)
        if name and (found := _MCP_TITLE.fullmatch(str(name))):
            return found.group(1), found.group(2)
    title = str(tool.get("title", "")).strip()
    if found := _MCP_TITLE.fullmatch(title):
        return found.group(1), found.group(2)
    return None


def decide(agent: Agent, tool: dict[str, Any], scope: Scope | None = None) -> str:
    """allow, deny, or ask: the answer to an agent's request to use a tool.

    Deny first: a command or a path that touches Bench's own files (`.bench/`, `bench.toml`,
    the private store), or a command that hits a denied rule. Then ask: a line Bench cannot
    read for sure (a variable, a substitution, `eval`, `bash -c`, a here-string, a GIT_*,
    LD_* or DYLD_* variable). A command runs when every program in it is on the agent's
    `shell` list (or the list has `*`); a redirection into a file needs `write = true`.
    Reading is free; editing needs `write = true`; a web fetch needs its host on the `fetch`
    list; an MCP tool needs its server, told exactly, on the `mcp` list. In quarantine only
    `bench` runs, writes stay in the task folder, and fetch and MCP always ask. Anything else
    asks you."""
    scope = scope or Scope()
    kind = str(tool.get("kind", "other"))
    cmd = command_of(tool)
    if cmd:
        sh = parse_shell(cmd)
        if names_protected(cmd, scope):
            return "deny"
        if any(denial(words, agent) for words in sh.parts):
            return "deny"
        if risky(cmd):
            return "ask"
        if scope.quarantine:
            programs = {_program(w)[1] for w in sh.parts}
            return "allow" if programs == {"bench"} and not sh.writes else "ask"
        if "*" in agent.shell:
            return "allow"
        if sh.writes and not agent.write:
            return "ask"
        return "allow" if all(_program(w)[1] in agent.shell for w in sh.parts) else "ask"
    paths = [scope.resolve(p) for p in paths_of(tool)]
    if any(scope.blocks(p) for p in paths):
        return "deny"
    if kind == "fetch":
        host = fetch_host(tool)
        return "allow" if host and host in agent.fetch and not scope.quarantine else "ask"
    if kind in READ_KINDS:
        return "allow"
    if kind in EDIT_KINDS:
        if scope.quarantine:
            ok = bool(paths) and all(scope.inside(p, scope.writable) for p in paths)
            return "allow" if ok and agent.write else "ask"
        return "allow" if agent.write else "ask"
    found = mcp_tool(tool)
    if found is not None and found[0] in agent.mcp and not scope.quarantine:
        return "allow"
    return "ask"


def ask_key(tool: dict[str, Any]) -> str:
    """What "Allow for this task" remembers: each program with its subcommand (`npm test`,
    `git commit`), an MCP server with its tool, or an edit with its files. '' when the call
    names none of these: then the answer counts for this one call only."""
    cmd = command_of(tool)
    if cmd:
        keys = []
        for words in parse_shell(cmd).parts:
            i, name = _program(words)
            sub = _subcommand(name, words[i + 1 :])
            keys.append(f"{name} {sub}".strip())
        return f"run {' ; '.join(keys)}" if keys else ""
    found = mcp_tool(tool)
    if found is not None:
        return f"mcp {found[0]}/{found[1]}"
    kind = str(tool.get("kind", ""))
    paths = paths_of(tool)
    if kind in EDIT_KINDS and paths:
        return f"{kind} {' '.join(sorted(paths))}"
    if kind == "fetch" and (host := fetch_host(tool)):
        return f"fetch {host}"
    return ""


def describe(tool: dict[str, Any]) -> str:
    cmd = command_of(tool)
    return f"run: {cmd[:300]}" if cmd else str(tool.get("title") or tool.get("kind") or "a tool")


# Claude Code output ---------------------------------------------------------------


def _text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(cast(dict[str, Any], p).get("text", ""))
            for p in cast(list[object], content)
            if isinstance(p, dict) and cast(dict[str, Any], p).get("type", "text") == "text"
        )
    return ""


def parse_claude(line: str, state: RunState) -> str | None:
    """Read one stream-json line of Claude Code. Returns a short line for the live log."""
    line = line.strip()
    try:
        obj = loads(line) if line else None
    except ValueError:
        return line[:300]
    if not isinstance(obj, dict):
        return None
    d = cast(dict[str, Any], obj)
    if not state.session_id and isinstance(d.get("session_id"), str):
        state.session_id = d["session_id"]
    kind = d.get("type")
    if kind == "result":
        result = d.get("result", "")
        if isinstance(result, str):
            state.final = result
        if d.get("is_error"):
            state.errors.append(str(result)[:500])
        cost, turns, usage = d.get("total_cost_usd"), d.get("num_turns"), d.get("usage")
        state.cost = float(cost) if isinstance(cost, (int, float)) else None
        state.turns = turns if isinstance(turns, int) else None
        if isinstance(usage, dict):
            u = cast(dict[str, Any], usage)
            keys = ("input_tokens", "output_tokens", "cache_read_input_tokens")
            state.tokens = sum(int(u.get(k) or 0) for k in keys)
        return "done"
    message = d.get("message")
    if kind not in ("assistant", "user") or not isinstance(message, dict):
        return None
    for part in cast(list[object], cast(dict[str, Any], message).get("content") or []):
        if not isinstance(part, dict):
            continue
        p = cast(dict[str, Any], part)
        if p.get("type") == "text" and str(p.get("text", "")).strip():
            return str(p["text"]).strip()[:300]
        if p.get("type") == "tool_use":
            arg = cast(dict[str, Any], p.get("input") or {})
            short = arg.get("command") or arg.get("file_path") or arg.get("pattern") or ""
            return f"tool {p.get('name', '')} {short}"[:300]
        if p.get("type") == "tool_result":
            body = _text(p.get("content")).strip().splitlines()
            mark = "✕" if p.get("is_error") else "→"
            return f"  {mark} {body[-1][:200] if body else '(no output)'}"
    return None
