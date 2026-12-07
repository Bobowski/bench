"""The agent CLIs Bench uses as providers, and the rules for what an agent may do.

Bench calls no model API itself. A run starts one CLI process and keeps two things: the provider
session id (to resume later) and the final answer. Two drivers:

- ACP (`app/acp.py`): GitHub Copilot (`copilot --acp --stdio`), Cursor (`cursor-agent acp`),
  Grok Build (`grok agent stdio`) and the test agent speak the Agent Client Protocol. The CLI
  asks Bench before each tool call it would ask a person about; `decide` answers.
- Claude Code (`claude -p --output-format stream-json`): its tested headless mode. Its rules go on
  the command line, because it does not ask during a run.
"""

import re
import shlex
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from stario.json import loads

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
    a = req.agent
    cmd = [req.provider.command, *req.provider.args, "-p"]
    cmd += ["--output-format", "stream-json", "--verbose", "--add-dir", str(req.home)]
    for d in req.extra_dirs:
        cmd += ["--add-dir", str(d)]
    if "*" in a.shell:
        cmd += ["--permission-mode", "bypassPermissions"]
    else:
        tools = ["Read", "Grep", "Glob"] + [f"Bash({name}:*)" for name in a.shell]
        if a.write:
            tools += ["Edit", "Write"]
        tools += [f"mcp__{server}" for server in a.mcp]
        cmd += ["--allowedTools", ",".join(tools)]
    cmd += ["--disallowedTools", ",".join(f"Bash({rule}:*)" for rule in denied(a))]
    if req.session_id:
        cmd += ["--resume", req.session_id]
    if req.model:
        cmd += ["--model", req.model]
    return [*cmd, *a.args]


# What an agent may do -------------------------------------------------------------


def denied(agent: Agent) -> tuple[str, ...]:
    """Commands an agent may never run, even when its `shell` list allows the program:
    `git push` (unless `push = true`), and `git -c`, which can run any program as a hook."""
    rules = ["git -c", "git --config-env"]
    if not agent.push:
        rules.append("git push")
    return tuple(rules)


READ_KINDS = ("read", "search", "think", "fetch")
EDIT_KINDS = ("edit", "delete", "move")
SHELLS = ("sh", "bash", "zsh", "dash")
_OPS = frozenset(";&|()<>")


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
    """What a command line runs: each simple command as words, and whether it writes a file."""

    parts: list[list[str]] = field(default_factory=list)
    writes: bool = False


def parse_shell(cmd: str, depth: int = 0) -> Shell:
    """Split a command line on `;`, `&&`, `||`, `|`, `&`, `(`, `)` and new lines. The commands
    in `$(...)`, backticks, `bash -c "..."` and `eval ...` count too, so a rule cannot hide in
    them."""
    out = Shell()
    lex = shlex.shlex(cmd.replace("\n", " ; "), posix=True, punctuation_chars=";&|()<>")
    lex.whitespace_split = True
    try:
        tokens = list(lex)
    except ValueError:  # an open quote: read it as plain words
        tokens = cmd.replace("\n", " ; ").split()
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
    return out


def _hits(words: list[str], rule: str) -> bool:
    """`git push` hits `git -C repo push origin` and `env git push`; `git -c` hits
    `git -c x=y status`."""
    want = rule.split()
    for i, word in enumerate(words):
        if Path(word).name != want[0]:
            continue
        rest, args = want[1:], words[i + 1 :]
        if rest and rest[0].startswith("-"):
            if any(w == rest[0] or w.startswith(rest[0] + "=") for w in args):
                return True
        elif all(w in args for w in rest):
            return True
    return False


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


def decide(agent: Agent, tool: dict[str, Any]) -> str:
    """allow, deny, or ask: the answer to an agent's request to use a tool.

    A command runs when every program in it (also inside `$(...)`, backticks and `bash -c`) is
    on the agent's `shell` list (or the list has `*`), and none of it hits a denied rule. A
    redirection into a file needs `write = true`. Reading is free; editing needs `write = true`;
    an MCP tool needs its server on the `mcp` list. Anything else asks you."""
    kind = str(tool.get("kind", "other"))
    cmd = command_of(tool)
    if cmd:
        sh = parse_shell(cmd)
        if any(_hits(words, rule) for words in sh.parts for rule in denied(agent)):
            return "deny"
        if "*" in agent.shell:
            return "allow"
        if sh.writes and not agent.write:
            return "ask"
        return "allow" if all(Path(w[0]).name in agent.shell for w in sh.parts) else "ask"
    if kind in READ_KINDS:
        return "allow"
    if kind in EDIT_KINDS:
        return "allow" if agent.write else "ask"
    title = str(tool.get("title", ""))
    if any(server in title for server in agent.mcp):
        return "allow"
    return "ask"


def ask_key(tool: dict[str, Any]) -> str:
    """What "Allow for this task" remembers: the program, or the kind of tool."""
    parts = parse_shell(command_of(tool)).parts
    words = parts[0] if parts else []
    return f"run {Path(words[0]).name}" if words else str(tool.get("kind") or tool.get("title"))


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
