"""Connections: every outside thing Bench and its agents depend on, with a status.

Four groups:

- Providers: the agent CLIs in bench.toml. Installed? Which version? Signed in?
- MCP servers: the ones Bench signs in to (accounts of kind `mcp`, `app/accounts.py`), shown
  even before a provider is set up, and the ones in each provider's own config (Copilot
  `~/.copilot/mcp-config.json` and its built-in servers, Cursor `~/.cursor/mcp.json`, Claude
  Code `~/.claude.json`). Where the CLI can check health itself (`claude mcp list`,
  `cursor-agent mcp list`), Bench shows its answer. The Test button runs Bench's own MCP
  handshake (initialize, then tools/list), with Bench's token when Bench signed in. A server
  that answers 401 gets Sign in. An MCP server that an agent names in `mcp` but neither its
  provider nor Bench has is an error.
- Tools: the CLIs in the agents' `shell` lists that sign in somewhere (gh, databricks, fab, az).
- Sources: the drop folder and Microsoft Graph.

Checks run in the background: at start, every 15 minutes, and on Refresh. Nothing here changes
a config; it only reads and probes.
"""

import asyncio
import re
import shutil
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from stario import App, Relay
from stario.json import dumps, loads

from app import system
from app.accounts import Account, Accounts
from app.catalog import CATALOG
from app.connect import Job
from app.connect import connect as connect_cli
from app.notify import desktop_status
from app.workspace import Settings, Workspace, WorkspaceError

GROUPS = ("Providers", "MCP servers", "Sources", "Tools")
SIGN_IN_TOOLS = {
    "gh": (["gh", "auth", "status"], "Logged in"),
    "databricks": (["databricks", "auth", "profiles"], "YES"),
    "fab": (["fab", "auth", "status"], "Logged in"),
    "az": (["az", "account", "show", "-o", "none"], ""),
}
PLAIN_TOOLS = ("git", "uv", "just", "npm", "python3", "textutil", "make")
# Tools that only macOS has: elsewhere they are "not on this system", not an error.
MAC_ONLY = {"textutil": "the scribe reads .docx with python3 or pandoc instead"}
# On a Mac, /usr/bin holds stubs for these that only offer to install the Xcode command line
# tools: `which` finds them on every Mac, so a check must ask xcode-select instead.
XCRUN_STUBS = ("git", "swiftc", "make", "python3", "clang", "xcrun")
SMOKE_PROMPT = "This is a connection test from Bench. Reply with the single word OK."


def real_tool(tool: str) -> str | None:
    """The path of a tool that works, or None. A /usr/bin stub without the command line tools
    is not a tool."""
    path = shutil.which(tool)
    if path is None:
        return None
    if path == f"/usr/bin/{tool}" and tool in XCRUN_STUBS and not developer_tools():
        return None
    return path


def developer_tools() -> bool:
    """True when the Xcode command line tools (or Xcode) are installed."""
    import platform
    import subprocess

    if platform.system() != "Darwin":
        return True
    try:
        found = subprocess.run(["xcode-select", "-p"], capture_output=True, timeout=5)
    except OSError, subprocess.TimeoutExpired:
        return False
    return found.returncode == 0 and Path(found.stdout.decode().strip()).is_dir()


# Words of a failure that is the provider's, not the work's: a backup provider may take over.
OUTAGE = (
    "rate limit",
    "429",
    "quota",
    "too many requests",
    "usage limit",
    "limit reached",
    "overloaded",
    "capacity",
    "502",
    "503",
    "service unavailable",
    "provider command not found",
    "did not answer the handshake",
    "not signed in",
)


def is_outage(error: str) -> bool:
    low = error.lower()
    return any(n in low for n in OUTAGE)


def explain(error: str, command: str = "") -> str:
    """One line that says how to fix a known provider failure, or ''."""
    low = error.lower()
    rules = (
        (
            ("unknown shorthand flag", "copilot version:"),
            "This `copilot` is AWS Copilot. Set the full path of GitHub Copilot CLI in Settings.",
        ),
        (
            (
                "no authentication",
                "authentication required",
                "not signed in",
                "not logged in",
                "not authenticated",
                "please log in",
                "login required",
                "unauthorized",
                "401",
            ),
            f"The CLI is not signed in. Run `{command or 'the CLI'}` in a terminal and sign in once.",
        ),
        (
            ("not found", "no such file"),
            f"`{command or 'the CLI'}` is not installed, or the path in bench.toml is wrong.",
        ),
        (
            ("403", "forbidden", "policy", "not enabled for", "licen"),
            "Your company's policy or licence blocks this. Ask your admin, or pick another provider.",
        ),
        (
            ("certificate", "ssl", "tls", "self signed", "self-signed"),
            "The corporate proxy breaks TLS. See README: Behind a corporate proxy.",
        ),
        (
            OUTAGE[:6],
            "The provider's limit. Wait, Retry, or give the agent a `fallback` provider.",
        ),
        (
            ("timed out", "timeout"),
            "The run took too long. Retry, or raise run_timeout in bench.toml.",
        ),
    )
    for needles, fix in rules:
        if any(n in low for n in needles):
            return fix
    return ""


@dataclass(frozen=True, slots=True)
class Connection:
    key: str
    group: str
    name: str
    status: str  # ok | warn | error | off | unknown | checking
    detail: str = ""
    used_by: tuple[str, ...] = ()
    provider: str = ""
    transport: str = ""  # stdio | http | built in
    spec: dict[str, Any] = field(default_factory=dict)  # how to start or reach an MCP server
    checked: str = ""
    # MCP sign-in: signed-in | needs-sign-in | signed-out | open | api-key | cli | ''
    auth: str = ""
    account: str = ""  # the account id when Bench signs in to this server


async def run(argv: list[str], timeout: float = 20, cwd: Path | None = None) -> tuple[int, str]:
    """A command's exit code and its output (stdout and stderr), or 127 when it is missing."""
    exe = shutil.which(argv[0]) or (argv[0] if Path(argv[0]).exists() else None)
    if exe is None:
        return 127, f"{argv[0]}: not found"
    try:
        proc = await asyncio.create_subprocess_exec(
            exe,
            *argv[1:],
            cwd=cwd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    except OSError as e:
        return 126, str(e)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        return 124, f"no answer within {int(timeout)} s"
    return proc.returncode or 0, out.decode(errors="replace").strip()


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = loads(path.read_text())
    except OSError, ValueError:
        return {}
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _servers(config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw = config.get("mcpServers", config.get("servers", {}))
    if not isinstance(raw, dict):
        return {}
    return {
        str(k): cast(dict[str, Any], v)
        for k, v in cast(dict[str, Any], raw).items()
        if isinstance(v, dict)
    }


def _transport(spec: dict[str, Any]) -> str:
    return "http" if spec.get("url") else "stdio"


def mcp_configs(kind: str, home: Path, workspace: Path) -> dict[str, dict[str, Any]]:
    """The MCP servers a provider kind has in its own config files."""
    if kind == "copilot":
        found = _servers(_read_json(home / ".copilot" / "mcp-config.json"))
        for builtin in ("github-mcp-server",):
            found.setdefault(builtin, {"builtin": True})
        return found
    if kind == "cursor":
        return {
            **_servers(_read_json(home / ".cursor" / "mcp.json")),
            **_servers(_read_json(workspace / ".cursor" / "mcp.json")),
        }
    if kind == "claude":
        return _servers(_read_json(home / ".claude.json"))
    if kind == "grok":
        path = home / ".grok" / "config.toml"
        try:
            raw = tomllib.loads(path.read_text()) if path.exists() else {}
        except tomllib.TOMLDecodeError:
            raw = {}
        servers = raw.get("mcp_servers", raw.get("mcp", {}))
        return (
            {str(k): cast(dict[str, Any], v) for k, v in servers.items() if isinstance(v, dict)}
            if isinstance(servers, dict)
            else {}
        )
    return {}


_LIST_LINE = re.compile(r"^(?:claude\.ai\s+)?(?P<name>[^:\s][^:]*?):\s+(?P<rest>.+)$")


def parse_mcp_list(text: str) -> dict[str, tuple[str, str]]:
    """`name: target - ✔ Connected` (Claude) or `name: Error: ...` (Cursor) -> name: (status, detail)."""
    out: dict[str, tuple[str, str]] = {}
    for line in text.splitlines():
        m = _LIST_LINE.match(line.strip())
        if not m or line.startswith(("Checking", "No MCP")):
            continue
        rest = m["rest"]
        low = rest.lower()
        if (
            "✔" in rest
            or "connected" in low
            and "fail" not in low
            and "not" not in low
            or "ready" in low
        ):
            status = "ok"
        elif "pending" in low or "needs auth" in low or "⏸" in rest or "disabled" in low:
            status = "warn"
        elif "✗" in rest or "error" in low or "fail" in low:
            status = "error"
        else:
            status = "unknown"
        out[m["name"].strip()] = (status, rest.split(" - ")[-1].strip()[:200])
    return out


async def probe_mcp(spec: dict[str, Any], timeout: float = 25) -> tuple[str, str]:
    """Bench's own MCP handshake: initialize, then tools/list. Returns (status, detail)."""
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "bench", "version": "0"},
        },
    }
    if spec.get("url"):
        return await asyncio.to_thread(
            _probe_http, str(spec["url"]), init, cast(dict[str, str], spec.get("headers", {}))
        )
    command = spec.get("command")
    if not isinstance(command, str) or not command:
        return "unknown", "no command to start"
    args = [str(a) for a in cast(list[object], spec.get("args", []))]
    exe = shutil.which(command)
    if exe is None:
        return "error", f"{command}: not found"
    env = {
        **_base_env(),
        **{str(k): str(v) for k, v in cast(dict[str, object], spec.get("env", {})).items()},
    }
    proc = await asyncio.create_subprocess_exec(
        exe,
        *args,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    assert proc.stdin is not None and proc.stdout is not None

    async def call(msg: dict[str, Any], want: int | None) -> dict[str, Any] | None:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write((dumps(msg) + "\n").encode())
        await proc.stdin.drain()
        while want is not None:
            line = await proc.stdout.readline()
            if not line:
                raise ConnectionError("the server closed its output")
            try:
                reply = loads(line)
            except ValueError:
                continue
            if isinstance(reply, dict) and cast(dict[str, Any], reply).get("id") == want:
                return cast(dict[str, Any], reply)
        return None

    try:
        async with asyncio.timeout(timeout):
            first = await call(init, 1)
            await call({"jsonrpc": "2.0", "method": "notifications/initialized"}, None)
            tools = await call({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, 2)
    except (TimeoutError, ConnectionError, OSError) as e:
        return "error", f"no MCP answer: {e or 'timeout'}"
    finally:
        if proc.returncode is None:
            proc.kill()
    if first is None or "error" in first:
        return "error", f"initialize failed: {(first or {}).get('error')}"
    info = cast(dict[str, Any], first.get("result", {})).get("serverInfo", {})
    n = len(
        cast(list[object], cast(dict[str, Any], (tools or {}).get("result", {})).get("tools", []))
    )
    return "ok", f"{info.get('name', 'server')} {info.get('version', '')}: {n} tools".strip()


def _base_env() -> dict[str, str]:
    from app.config import child_env

    return child_env()


def _probe_http(url: str, init: dict[str, Any], headers: dict[str, str]) -> tuple[str, str]:
    import urllib.error
    import urllib.request

    req = urllib.request.Request(
        url,
        dumps(init).encode(),
        {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **headers,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            body = r.read(20000).decode(errors="replace")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return "warn", f"needs sign-in ({e.code})"
        return "error", f"HTTP {e.code}"
    except (urllib.error.URLError, OSError) as e:
        return "error", f"unreachable: {getattr(e, 'reason', e)}"
    m = re.search(r'"serverInfo"\s*:\s*\{[^}]*"name"\s*:\s*"([^"]+)"', body)
    return "ok", f"answered initialize{': ' + m[1] if m else ''}"


def account_line(a: Account) -> tuple[str, str]:
    """(status, detail) of an account, as a connection row says it."""
    if a.status == "signed-in":
        parts = [f"Signed in as {a.who}" if a.who else "Signed in"]
        if a.expires:
            parts.append(f"expires {a.expires[:16]} UTC")
        if a.scopes:
            parts.append("scopes " + " ".join(a.scopes))
        if a.detail:
            parts.append(a.detail)
        return "ok", " · ".join(parts)
    if a.status == "open":
        return "ok", "No sign-in needed"
    if a.status == "needs-sign-in":
        return "warn", "Needs sign-in" + (f": {a.detail}" if a.detail else "")
    return "off", "Signed out" + (f": {a.detail}" if a.detail else "")


def cli_auth(spec: dict[str, Any], status: str, detail: str) -> str:
    """How a server in a CLI's own config signs in: an API key in its headers or env, the
    CLI's own OAuth, or a 401 that wants a sign-in."""
    headers = cast(dict[str, object], spec.get("headers") or {})
    env = cast(dict[str, object], spec.get("env") or {})
    if any(k.lower() == "authorization" for k in headers) or any(
        SECRETISH.search(k) for k in [*headers, *env]
    ):
        return "api-key"
    low = detail.lower()
    if "needs auth" in low or "needs sign-in" in low or "401" in low:
        return "needs-sign-in"
    if spec.get("url") or spec.get("builtin"):
        return "cli"
    return ""


SECRETISH = re.compile(r"(TOKEN|KEY|SECRET|PASSWORD|AUTH)", re.I)


@dataclass(slots=True)
class Connections:
    """The latest status of every connection, refreshed in the background."""

    ws: Workspace
    relay: Relay[str]
    items: dict[str, Connection] = field(default_factory=dict)
    refreshing: bool = False
    last: str = ""
    graph_error: str = ""  # the engine sets this after a failed Graph poll
    github_error: str = ""  # the engine sets this after a failed GitHub poll
    home: Path = field(default_factory=Path.home)
    smoking: set[str] = field(default_factory=set)
    auto_smoke: bool = True  # test a provider with a real prompt the first time it is used
    jobs: dict[str, Job] = field(default_factory=dict)  # Connect: install, sign in, test
    accounts: Accounts | None = None  # Bench's own MCP sign-ins

    async def connect(self, kind: str, confirmed: bool = False) -> None:
        """Install (after your yes, when missing), add, sign in and test one agent CLI; the
        page follows."""
        if kind not in CATALOG or ((job := self.jobs.get(kind)) and job.running):
            return
        job = self.jobs[kind] = Job(kind)

        def changed() -> None:
            self.relay.publish("connections", "connect")

        await connect_cli(self.ws, kind, job, self.smoke, changed, confirmed)
        if job.step != "confirm":
            await self.refresh()

    def cancel_connect(self, kind: str) -> None:
        job = self.jobs.get(kind)
        if job is not None and job.step == "confirm":
            del self.jobs[kind]
            self.relay.publish("connections", "connect")

    # Smoke tests: one real run per provider, kept in .bench/smoke.json -------------

    @property
    def smoke_file(self) -> Path:
        return self.ws.state / "smoke.json"

    def smoke_results(self) -> dict[str, dict[str, str]]:
        return cast(dict[str, dict[str, str]], _read_json(self.smoke_file))

    def blocked(self, provider: str) -> str:
        """Why runs on this provider must not start now, or ''."""
        conn = self.items.get(f"provider:{provider}")
        if conn is None or conn.status != "error":
            return ""
        return conn.detail

    async def smoke(self, name: str, transcript: Path | None = None) -> tuple[str, str]:
        """Run the provider once with a tiny prompt: installed, signed in, allowed to answer.
        With `transcript`, every line both ways goes to that file (`bench doctor --live`)."""
        from app import runner
        from app.acp import Hooks
        from app.providers import RunRequest, command
        from app.workspace import Agent

        s = self.ws.settings()
        p = s.providers.get(name)
        if p is None:
            return "error", "no such provider"
        if p.kind == "fake":
            return "ok", "test provider"
        folder = self.ws.state / "smoke"
        folder.mkdir(parents=True, exist_ok=True)
        agent = Agent("smoke", name, "connection test", shell=(), write=False)
        req = RunRequest(SMOKE_PROMPT, folder, self.ws.home, agent, p)
        argv = command(req)
        exe = shutil.which(str(Path(argv[0]).expanduser())) or str(Path(argv[0]).expanduser())
        if not Path(exe).exists():
            return "error", f"{argv[0]} is not installed"
        self.smoking.add(name)
        lines: list[str] = []

        async def never(_tool: object) -> bool:
            return False  # the test prompt needs no tool

        try:
            proc = await asyncio.create_subprocess_exec(
                exe,
                *argv[1:],
                cwd=folder,
                env=_base_env(),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT
                if p.kind == "claude"
                else asyncio.subprocess.DEVNULL,
            )
            log = transcript.open("a") if transcript is not None else None

            def keep(way: str) -> Callable[[str], None]:
                def write(line: str) -> None:
                    if log is not None:
                        log.write(dumps({"at": time.time(), "way": way, "line": line}) + "\n")

                return write

            hooks = Hooks(lines.append, keep("in"), never, keep("out") if log else None)
            try:
                state = await asyncio.wait_for(runner.talk(proc, req, hooks), 120)
                await proc.wait()
            except TimeoutError:
                proc.kill()
                return "error", "no answer within 2 min"
            finally:
                if log is not None:
                    log.close()
        except OSError as e:
            return "error", str(e)
        finally:
            self.smoking.discard(name)
        answer = state.answer()
        exited = proc.returncode == 0 or p.kind != "claude"  # an ACP CLI may be stopped at the end
        if exited and "ok" in answer.lower() and not state.errors:
            result = ("ok", "answered a test prompt")
        else:
            raw = "; ".join(state.errors) or answer or f"exit code {proc.returncode}"
            fix = explain(raw, p.command)
            result = ("error", f"{fix} ({raw[:160]})" if fix else raw[:240])
        saved = self.smoke_results()
        saved[name] = {
            "status": result[0],
            "detail": result[1],
            "command": p.command,
            "at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        }
        self.smoke_file.write_text(dumps(saved))
        return result

    def ordered(self) -> list[Connection]:
        order = {g: i for i, g in enumerate(GROUPS)}
        rank = {"error": 0, "warn": 1, "checking": 2, "unknown": 3, "ok": 4, "off": 5}
        return sorted(
            [self._fresh(c) for c in self.items.values()],
            key=lambda c: (order.get(c.group, 9), rank.get(c.status, 9), c.name),
        )

    def _fresh(self, c: Connection) -> Connection:
        """A Bench-managed server row with its account as it is now: a sign-in shows at once,
        not at the next check."""
        if self.accounts is None or not c.key.startswith("mcp:bench:") or c.status == "checking":
            return c
        acct = next((a for a in self.accounts.mcp_accounts() if a.id == c.account), None)
        if acct is None or acct.status == c.auth:
            return c
        status, detail = account_line(acct)
        return replace(c, status=status, detail=detail, auth=acct.status)

    def counts(self) -> dict[str, int]:
        """Statuses that matter: what an agent uses, the sources, dictation. A broken MCP server
        from your personal config that no agent names is not counted."""
        out = {"ok": 0, "warn": 0, "error": 0}
        for c in self.items.values():
            matters = bool(c.used_by) or c.group == "Sources" or c.key == "tool:dictation"
            if c.status in out and matters:
                out[c.status] += 1
        return out

    def start(self, app: App, every: float = 900) -> None:
        app.create_task(self.loop(app, every))

    async def loop(self, app: App, every: float) -> None:
        """Check at start, every `every` seconds, and soon after bench.toml changes."""
        shutdown = app.shutdown
        while not app.shutting_down:
            seen = self._toml_mtime()
            await self.refresh()
            waited = 0.0
            while waited < every and not app.shutting_down:
                await asyncio.wait({shutdown}, timeout=5)
                waited += 5
                if self._toml_mtime() != seen:
                    break

    def _toml_mtime(self) -> float:
        try:
            return self.ws.toml.stat().st_mtime
        except OSError:
            return 0.0

    async def refresh(self) -> None:
        if self.refreshing:
            return
        self.refreshing = True
        self.relay.publish("connections", "checking")
        try:
            settings = self.ws.settings()
        except WorkspaceError as e:
            self.items = {
                "settings": Connection("settings", "Providers", "bench.toml", "error", str(e))
            }
            self.refreshing = False
            self.relay.publish("connections", "done")
            return
        try:
            found: list[Connection] = []
            results = await asyncio.gather(
                self._providers(settings),
                self._mcp(settings),
                self._tools(settings),
                self._sources(settings),
                return_exceptions=True,
            )
            for r in results:
                if isinstance(r, BaseException):
                    found.append(
                        Connection(
                            f"check:{type(r).__name__}",
                            "Providers",
                            "a check",
                            "error",
                            str(r)[:300],
                        )
                    )
                else:
                    found += r
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
            self.items = {c.key: replace(c, checked=stamp) for c in found}
            self.last = stamp
        finally:
            self.refreshing = False
            self.relay.publish("connections", "done")

    async def test(self, key: str) -> Connection | None:
        """A provider: one real test run. An MCP server: Bench's own handshake."""
        conn = self.items.get(key)
        if conn is not None and conn.group == "Providers" and conn.provider:
            self.items[key] = replace(conn, status="checking", detail="sending a test prompt…")
            self.relay.publish("connections", "checking")
            status, detail = await self.smoke(conn.provider)
            self.items[key] = replace(
                conn,
                status=status,
                detail=f"Test run: {detail}",
                checked=datetime.now().strftime("%Y-%m-%d %H:%M"),
            )
            self.relay.publish("connections", "done")
            return self.items[key]
        if conn is None or conn.group != "MCP servers" or not conn.spec or conn.spec.get("builtin"):
            return conn
        self.items[key] = replace(conn, status="checking", detail="testing…")
        self.relay.publish("connections", "checking")
        spec = conn.spec
        if conn.account and self.accounts is not None:
            token = await self.accounts.token(conn.account)
            if token:
                headers = {**cast(dict[str, str], spec.get("headers", {}))}
                headers["Authorization"] = f"Bearer {token}"
                spec = {**spec, "headers": headers}
        status, detail = await probe_mcp(spec)
        auth = conn.auth
        if detail.startswith("needs sign-in") and spec.get("url"):
            auth = "needs-sign-in"
        self.items[key] = replace(
            conn,
            status=status,
            detail=f"Bench test: {detail}",
            checked=datetime.now().strftime("%Y-%m-%d %H:%M"),
            auth=auth,
        )
        self.relay.publish("connections", "done")
        return self.items[key]

    # Checks ----------------------------------------------------------------------

    async def _providers(self, s: Settings) -> list[Connection]:
        async def one(name: str) -> Connection:
            p = s.providers[name]
            used = tuple(a.name for a in s.agents.values() if a.provider == name)
            command = str(Path(p.command).expanduser()) if p.command.startswith("~") else p.command
            if p.kind == "fake":
                return Connection(
                    f"provider:{name}", "Providers", name, "ok", "test provider", used, name, p.kind
                )
            code, out = await run([command, "--version"], 15)
            if code == 127:
                hint = CATALOG[p.kind].install if p.kind in CATALOG else ""
                return Connection(
                    f"provider:{name}",
                    "Providers",
                    name,
                    "error" if used else "off",
                    f"{command} is not installed."
                    + (f" Install: {hint}" if hint else "")
                    + " Or set the full path.",
                    used,
                    name,
                    p.kind,
                )
            version = out.splitlines()[0][:80] if out else "?"
            if p.kind == "copilot" and version.startswith("copilot version:"):
                return Connection(
                    f"provider:{name}",
                    "Providers",
                    name,
                    "error",
                    f"{command} is AWS Copilot, not GitHub Copilot CLI: set the full path",
                    used,
                    name,
                    p.kind,
                )
            status, detail = "ok", version
            if p.kind == "cursor":
                code, out = await run([command, "status"], 15)
                if "not logged in" in out.lower():
                    status, detail = "error", f"{version}; not signed in: run `{command} login`"
            if status == "ok":
                # `--version` says nothing about sign-in: a test run does. Run it once per
                # command (and again from the Test button), not at every check.
                tested = self.smoke_results().get(name, {})
                if tested.get("command") != p.command and used and self.auto_smoke:
                    t_status, t_detail = await self.smoke(name)
                    tested = {"status": t_status, "detail": t_detail, "at": "now"}
                if tested.get("status") == "error":
                    status, detail = "error", f"{version}; test run failed: {tested.get('detail')}"
                elif tested:
                    detail = f"{version}; test run OK ({tested.get('at')})"
                else:
                    status, detail = "unknown", f"{version}; press Test to try a run"
            if not used and status != "ok":
                status, detail = "off", f"no agent uses it · {detail}"
            return Connection(
                f"provider:{name}", "Providers", name, status, detail, used, name, p.kind
            )

        rows = list(await asyncio.gather(*(one(n) for n in s.providers)))
        have = {p.kind for p in s.providers.values()}
        rows += [
            Connection(f"connect:{k.kind}", "Providers", k.title, "off", "not added: press Connect")
            for k in CATALOG.values()
            if k.kind not in have
        ]
        return rows

    def _managed(self, s: Settings) -> list[Connection]:
        """The MCP servers Bench signs in to: one row each, with or without a provider."""
        if self.accounts is None:
            return []
        rows: list[Connection] = []
        for a in self.accounts.mcp_accounts():
            status, detail = account_line(a)
            rows.append(
                Connection(
                    f"mcp:bench:{a.name}",
                    "MCP servers",
                    a.name,
                    status,
                    detail,
                    a.users(s),
                    "bench",
                    "http",
                    {"url": a.url},
                    auth=a.status,
                    account=a.id,
                )
            )
        return rows

    async def _mcp(self, s: Settings) -> list[Connection]:
        out: list[Connection] = self._managed(s)
        managed = {c.name for c in out}
        kinds: dict[str, list[str]] = {}
        for p in s.providers.values():
            kinds.setdefault(p.kind, []).append(p.name)
        native: dict[str, dict[str, tuple[str, str]]] = {}
        for kind, names in kinds.items():
            command = s.providers[names[0]].command
            if kind == "claude":
                code, text = await run([command, "mcp", "list"], 60, cwd=self.ws.home)
                native[kind] = parse_mcp_list(text) if code == 0 else {}
            elif kind == "cursor":
                code, text = await run([command, "mcp", "list"], 40, cwd=self.ws.home)
                native[kind] = parse_mcp_list(text)
        for kind, names in kinds.items():
            if kind == "fake":
                continue
            configured = mcp_configs(kind, self.home, self.ws.home)
            listed = native.get(kind, {})
            for server in sorted(set(configured) | set(listed)):
                spec = configured.get(server, {})
                users = tuple(
                    a.name for a in s.agents.values() if a.provider in names and server in a.mcp
                )
                if server in listed:
                    status, detail = listed[server]
                    detail = f"{kind} says: {detail}"
                elif spec.get("builtin"):
                    status, detail = (
                        "unknown",
                        "built into Copilot CLI: on when you are signed in and policy allows MCP",
                    )
                elif spec.get("disabled"):
                    status, detail = "off", "disabled in the config"
                else:
                    status, detail = "unknown", "configured; press Test to check it"
                transport = "built in" if spec.get("builtin") else _transport(spec) if spec else "?"
                if server in managed:
                    detail = f"Bench signs in for the agents; {kind}'s own entry: {detail}"
                out.append(
                    Connection(
                        f"mcp:{kind}:{server}",
                        "MCP servers",
                        server,
                        status,
                        detail,
                        users,
                        kind,
                        transport,
                        spec,
                        auth=cli_auth(spec, status, detail),
                        account=f"mcp:{server}" if server in managed else "",
                    )
                )
            # an agent that names a server its provider does not have
            for a in s.agents.values():
                if a.provider not in names:
                    continue
                for server in a.mcp:
                    if server not in configured and server not in listed and server not in managed:
                        out.append(
                            Connection(
                                f"missing:{a.name}:{server}",
                                "MCP servers",
                                server,
                                "error",
                                f"agent {a.name} uses it, but {kind} has no MCP server with this name",
                                (a.name,),
                                kind,
                            )
                        )
        return out

    async def _tools(self, s: Settings) -> list[Connection]:
        wanted: dict[str, list[str]] = {}
        for a in s.agents.values():
            for tool in a.shell:
                if tool in SIGN_IN_TOOLS or tool in PLAIN_TOOLS:
                    wanted.setdefault(tool, []).append(a.name)

        async def one(tool: str, users: list[str]) -> Connection:
            if tool in MAC_ONLY and not system.is_mac():
                return Connection(
                    f"tool:{tool}",
                    "Tools",
                    tool,
                    "off",
                    f"not on this system (macOS only); {MAC_ONLY[tool]}",
                    tuple(users),
                )
            if tool not in SIGN_IN_TOOLS:
                path = real_tool(tool)
                missing = (
                    "needs the Xcode command line tools: `xcode-select --install`"
                    if shutil.which(tool) and tool in XCRUN_STUBS
                    else "not installed"
                )
                return Connection(
                    f"tool:{tool}",
                    "Tools",
                    tool,
                    "ok" if path else "error",
                    path or missing,
                    tuple(users),
                )
            argv, marker = SIGN_IN_TOOLS[tool]
            code, out = await run(argv, 20)
            if code == 127:
                return Connection(
                    f"tool:{tool}", "Tools", tool, "error", "not installed", tuple(users)
                )
            signed = code == 0 and (not marker or marker in out)
            lines = [ln.strip(" ✓-") for ln in out.splitlines() if ln.strip()]
            first = next((ln for ln in lines if marker and marker in ln), lines[0] if lines else "")
            detail = first[:160] if signed else f"not signed in: {first[:120]}"
            return Connection(
                f"tool:{tool}", "Tools", tool, "ok" if signed else "warn", detail, tuple(users)
            )

        found = list(await asyncio.gather(*(one(t, u) for t, u in sorted(wanted.items()))))
        from app.dictation import Dictation

        status, detail = Dictation(self.ws).status(s.dictation.engine)
        langs = ", ".join(x or "the Mac's language" for x in s.dictation.languages)
        found.append(
            Connection("tool:dictation", "Tools", "Dictation", status, f"{detail} · {langs}")
        )
        n_status, n_detail = desktop_status() if s.notify.desktop else ("off", "off in bench.toml")
        if s.notify.ntfy:
            n_detail += " · ntfy push to your phone"
        found.append(Connection("tool:notify", "Tools", "Notifications", n_status, n_detail))
        return found

    async def _sources(self, s: Settings) -> list[Connection]:
        drop = Connection(
            "source:drop",
            "Sources",
            "Drop folder",
            "ok",
            f"{self.ws.drop_dir} → {s.drop.agent}",
            (s.drop.agent,),
        )
        g = s.graph
        from app.graph import GraphClient

        token = await asyncio.to_thread(GraphClient(self.ws, g).stored) if g.enabled else None
        if not g.enabled:
            g_status, g_detail = "off", "off in bench.toml"
        elif token is None:
            g_status, g_detail = "warn", "not signed in: Settings → Accounts → Sign in"
        elif self.graph_error:
            g_status, g_detail = "error", self.graph_error[:300]
        else:
            left = token.expires_at - time.time()
            what = ", ".join(
                x
                for x, on in (("transcripts", g.transcripts), ("chats", g.chats), ("mail", g.mail))
                if on
            )
            when = f"in {int(left // 60)} min" if left > 0 else "at the next poll"
            g_status, g_detail = "ok", f"signed in; {what}; token refreshes {when}"
        # Graph writes into drop/: the drop folder's agent reads what it finds.
        graph = Connection(
            "source:graph", "Sources", "Microsoft Graph", g_status, g_detail, (s.drop.agent,)
        )
        if not s.github.enabled:
            gh_status, gh_detail = "off", "off in bench.toml"
        elif not shutil.which("gh"):
            gh_status, gh_detail = "error", "`gh` is not installed"
        else:
            code, out = await run(["gh", "auth", "status"], 20)
            if code != 0:
                gh_status, gh_detail = "warn", "`gh` is not signed in: run `gh auth login`"
            elif self.github_error:
                gh_status, gh_detail = "error", f"the last poll failed: {self.github_error[:200]}"
            else:
                gh_status = "ok"
                gh_detail = f"every {int(s.github.every // 60)} min through `gh`"
        gh = Connection("source:github", "Sources", "GitHub notifications", gh_status, gh_detail)
        return [drop, graph, gh]
