"""`bench`: the command line for you and for the agents.

It talks to the running Bench server over its JSON API. An agent run finds the server and its
own run token in BENCH_URL and BENCH_TOKEN; the server knows the agent from that token. In your
terminal, `bench` reads your owner token from the OS keychain (or a 0600 file outside the
workspace) for $BENCH_HOME (default ~/Bench), and the port from BENCH_PORT (7380).
"""

import argparse
import contextlib
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, cast

from stario.json import dumps, loads

from app.config import CliConfig, child_env

ENV = CliConfig.from_env()


class CliError(Exception):
    pass


def home() -> Path:
    return Path(ENV.bench_home).expanduser()


def base_url() -> str:
    return ENV.bench_url or f"http://127.0.0.1:{ENV.bench_port}"


def token() -> str:
    if ENV.bench_token:
        return ENV.bench_token
    from app.keys import Keys

    value = Keys(home()).get("token")
    if not value:
        raise CliError(f"no token for {home()}: run `bench init` and `bench serve` first")
    return value.strip()


def call(
    method: str, path: str, body: dict[str, Any] | None = None, base: str = ""
) -> dict[str, Any]:
    """One API call. An agent's run token tells the server who calls; the task and chat
    headers count only for your owner token."""
    headers = {"Authorization": f"Bearer {token()}", "Content-Type": "application/json"}
    if ENV.bench_task:
        headers["X-Bench-Task"] = ENV.bench_task
    if ENV.bench_thread:
        headers["X-Bench-Thread"] = ENV.bench_thread
    data = dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{base or base_url()}{path}", data, headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return cast(dict[str, Any], loads(r.read() or b"{}"))
    except urllib.error.HTTPError as e:
        try:
            msg = str(cast(dict[str, Any], loads(e.read())).get("error", ""))
        except ValueError, AttributeError:
            msg = ""
        raise CliError(f"{e.code}: {msg or e.reason}") from e
    except urllib.error.URLError as e:
        raise CliError(
            f"Bench is not running at {base_url()} ({e.reason}): start it with `bench serve`"
        ) from e


def text_arg(value: str) -> str:
    """'-' reads the text from stdin, so a brief can come from a file or a pipe."""
    return sys.stdin.read() if value == "-" else value


def show(obj: object, as_json: bool) -> None:
    if as_json:
        print(dumps(obj))


# Commands -------------------------------------------------------------------------


def cmd_init(a: argparse.Namespace) -> None:
    from app.workspace import init_workspace

    target = Path(a.path).expanduser() if a.path else home()
    written = init_workspace(target, force=a.force)
    print(f"Workspace: {target}")
    for f in written:
        print(f"  wrote {f}")
    print("Next: `bench setup` picks your agent CLI and tests it; then `bench serve`.")


def cmd_secret(a: argparse.Namespace) -> None:
    """Secrets live in the workspace files, so this works without the server. An agent run may
    not list or change them."""
    import getpass

    from app import vault
    from app.workspace import Workspace, WorkspaceError

    if ENV.bench_agent or ENV.bench_token:
        raise CliError("an agent may not read or change secrets")
    ws = Workspace(home())
    try:
        if a.secret_cmd == "set":
            value = (
                sys.stdin.read().strip()
                if not sys.stdin.isatty()
                else getpass.getpass(f"{a.name}: ")
            )
            vault.put(ws, a.name, value, tuple(a.agent or ()))
            _audit("secret", f"put {a.name}", " ".join(a.agent or ()))
            print(f"{a.name} saved.")
        elif a.secret_cmd == "rm":
            gone = vault.remove(ws, a.name)
            if gone:
                _audit("secret", f"remove {a.name}")
            print(f"{a.name} removed." if gone else f"no secret {a.name}")
        else:
            for x in vault.load(ws):
                print(f"{x.name}  {'for ' + ', '.join(x.agents) if x.agents else 'every agent'}")
    except WorkspaceError as e:
        raise CliError(str(e)) from e


def _db_path() -> Path:
    from app.config import Config

    return Config(bench_home=home()).db_path


def _audit(kind: str, target: str, detail: str = "") -> None:
    """A row in the audit trail for what you did in the terminal (no server needed)."""
    from app import audit

    path = _db_path()
    if path.parent.is_dir():
        with contextlib.suppress(Exception):  # the audit never blocks your command
            audit.append(str(path), kind, target, detail)


def cmd_audit(a: argparse.Namespace) -> None:
    """The audit trail: permission decisions and what you did, newest first."""
    query = urllib.parse.urlencode(
        {k: v for k, v in (("since", a.since), ("kind", a.kind), ("agent", a.agent)) if v}
    )
    rows = call("GET", f"/api/audit?{query}")["entries"]
    if a.json:
        return show(rows, True)
    if a.csv:
        from app import audit

        entries = [audit.Entry(**r) for r in rows]
        print(audit.to_csv(entries), end="")
        return
    from app import audit

    for r in reversed(rows):
        print(audit.line(audit.Entry(**r)))
    if not rows:
        print("nothing in this time")


def cmd_token(a: argparse.Namespace) -> None:
    """Print your owner token, for a script of yours that calls the API. Agents never get it."""
    if ENV.bench_agent or ENV.bench_token:
        raise CliError("an agent may not read the owner token")
    print(token())


def _open_url(port: str = "") -> str:
    """A one-time URL for the browser: the server mints the key (good for two minutes)."""
    from app.guard import open_url

    base = f"http://127.0.0.1:{port}" if port else base_url()
    key = str(call("POST", "/api/open-key", base=base).get("key", ""))
    return open_url(base, key)


def cmd_open(a: argparse.Namespace) -> None:
    """Open Bench in the browser with a one-time key: it starts a session for this browser."""
    import webbrowser

    url = _open_url()
    print(url)
    if not a.print:
        webbrowser.open(url)


def _open_when_up(port: str) -> None:
    """Open the browser once the server answers (in a thread, so serve keeps running)."""
    import socket
    import threading
    import webbrowser

    def wait() -> None:
        for _ in range(120):
            with socket.socket() as s:
                s.settimeout(0.5)
                if s.connect_ex(("127.0.0.1", int(port))) == 0:
                    try:
                        webbrowser.open(_open_url(port))
                        return
                    except CliError:
                        pass  # the server listens but does not answer yet
            time.sleep(0.5)

    threading.Thread(target=wait, daemon=True).start()


def _detect() -> list[tuple[str, str, str]]:
    """Agent CLIs on this machine: (kind, command, version). AWS Copilot is not GitHub Copilot."""
    from app import catalog

    found: list[tuple[str, str, str]] = []
    for kind in catalog.CATALOG:
        if path := catalog.find(kind):
            found.append((kind, path, catalog.version(path)[:60] or "?"))
    return found


def cmd_connect(a: argparse.Namespace) -> None:
    """Install (when missing), add, sign in and test one agent CLI, here in the terminal."""
    import asyncio
    import subprocess

    from stario import Relay

    from app import catalog, configure
    from app.connect import provider_for
    from app.connectors import Connections
    from app.workspace import Workspace, WorkspaceError

    known = catalog.CATALOG[a.kind]
    ws = Workspace(home())
    path = catalog.find(a.kind)
    if path is None:
        print(f"{known.title} is not installed. Bench runs its official installer:\n")
        print(f"  {known.install}\n")
        if not a.yes and not _ask("Run it? (y/n)", "n").lower().startswith("y"):
            raise CliError(f"not installed. Run the line above yourself, or see {known.docs}")
        subprocess.run(["bash", "-lc", known.install], check=False)
        path = catalog.find(a.kind)
        if path is None:
            raise CliError(f"{known.title} is not installed. See {known.docs}")
        _audit("settings", f"install {a.kind}", known.install)
    print(f"{known.title}: {path} ({catalog.version(path) or 'version unknown'})")
    try:
        name = provider_for(ws, a.kind, path)
        if a.use:
            configure.use_provider(ws, name)
    except WorkspaceError as e:
        raise CliError(str(e)) from e
    conns = Connections(ws, Relay())
    status, detail = asyncio.run(conns.smoke(name))
    if status != "ok":
        print(f"Signing in: {path} {' '.join(known.login)} (finish in the browser)")
        subprocess.run([path, *known.login], check=False)
        status, detail = asyncio.run(conns.smoke(name))
    print(f"{known.title}: {'works' if status == 'ok' else 'FAILED'} ({detail})")
    if status != "ok":
        raise CliError(f"Run `{path}` once in a terminal, then `bench connect {a.kind}` again.")
    if not a.use:
        print(f"Agents use it when their provider is {name!r} (or run with --use for all).")


def _ask(question: str, default: str = "") -> str:
    shown = f" [{default}]" if default else ""
    try:
        got = input(f"{question}{shown}: ").strip()
    except EOFError:
        got = ""
    return got or default


def cmd_setup(a: argparse.Namespace) -> None:
    """The first run: a workspace, a provider that works, a first project agent."""
    import asyncio

    from app import configure
    from app.connectors import Connections
    from app.workspace import Workspace, WorkspaceError, init_workspace

    target = home()
    if not (target / "bench.toml").exists():
        init_workspace(target)
        print(f"Created the workspace {target}")
    ws = Workspace(target)
    found = _detect()
    if not found:
        print(
            "No agent CLI found. Bench installs one and signs you in:\n"
            "  bench connect copilot     GitHub Copilot CLI\n"
            "  bench connect grok        Grok Build\n"
            "  bench connect claude      Claude Code\n"
            "  bench connect cursor      Cursor CLI\n"
            "Then run `bench setup` again."
        )
        return
    print("Agent CLIs on this machine:")
    for i, (kind, cmd, version) in enumerate(found, 1):
        print(f"  {i}. {kind:<8} {cmd}  ({version})")
    pick = _ask("Which one should the agents use", "1")
    kind, cmd, _ = found[int(pick) - 1 if pick.isdecimal() and 0 < int(pick) <= len(found) else 0]
    try:
        from app.connect import provider_for

        configure.use_provider(ws, provider_for(ws, kind, cmd))
    except WorkspaceError as e:
        raise CliError(str(e)) from e
    print(f"All agents use {kind} ({cmd}).")
    if _ask("Send one test prompt now to check the sign-in? (y/n)", "y").lower().startswith("y"):
        from stario import Relay

        status, detail = asyncio.run(Connections(ws, Relay()).smoke(kind))
        print(f"  {'OK' if status == 'ok' else 'FAILED'}: {detail}")
        if status != "ok":
            print(f"  Run `bench connect {kind}`: it signs you in and tests again.")
    slug = _ask("Your first project gets its own agent. A short name like acme-bi (Enter to skip)")
    if slug:
        name = _ask("The project's full name", slug)
        repo = _ask("Its repo folder (Enter for none)")
        try:
            configure.add_project(ws, slug, name, [repo] if repo else [])
            print(
                f"Added the agent {slug}. Talk to it about {name}; projects/{slug}/ holds the "
                "brief, decisions, risks and notes."
            )
        except WorkspaceError as e:
            print(f"  Not added: {e}. Add it later in Settings → Agents.")
    print("\nNext: `bench serve`. It opens Bench in your browser.")


def cmd_doctor(a: argparse.Namespace) -> None:
    """Check providers, tools and sources without the server running; print each fix."""
    import asyncio

    from stario import Relay

    from app import system
    from app.connectors import Connections
    from app.workspace import Workspace

    ws = Workspace(home())
    if not ws.exists():
        raise CliError(f"no workspace at {home()}: run `bench setup`")
    kind = system.kind()
    print(f"This system: {system.NAMES[kind]}")
    if kind == "other":
        print("  Native Windows is not supported: run Bench in WSL.")
    for c in system.checks(kind):
        word = {"ok": "ok  ", "off": "off ", "warn": "WARN"}.get(c.status, c.status)
        fix = f"  → {c.fix}" if c.fix else ""
        print(f"  {word} {c.name:<22} {c.detail[:100]}{fix}")
    if a.live:
        return _doctor_live(ws)
    conns = Connections(ws, Relay(), auto_smoke=a.smoke)
    asyncio.run(conns.refresh())
    if a.smoke:
        for c in list(conns.items.values()):
            if c.group == "Providers" and c.provider and c.used_by:
                asyncio.run(conns.test(c.key))
    mark = {"ok": "ok  ", "warn": "WARN", "error": "FAIL", "off": "off ", "unknown": "?   "}
    group = ""
    bad = 0
    for x in conns.ordered():
        if x.group != group:
            group = x.group
            print(f"\n{group}")
        users = f"  (used by {', '.join(x.used_by)})" if x.used_by else ""
        print(f"  {mark.get(x.status, x.status)} {x.name:<22} {x.detail[:110]}{users}")
        bad += x.status == "error" and bool(x.used_by)
    if not a.smoke:
        print("\n`bench doctor --smoke` also sends one test prompt to each provider in use.")
    if bad:
        raise CliError(f"{bad} problem(s) block your agents (FAIL with 'used by')")


def _doctor_live(ws: Any) -> None:
    """One real prompt to each provider an agent uses; every line both ways goes to a file
    in the state folder, to compare with tests/fixtures/acp/."""
    import asyncio
    from datetime import datetime

    from stario import Relay

    from app.connectors import Connections

    settings = ws.settings()
    used = sorted({a.provider for a in settings.agents.values()})
    folder = ws.state / "live"
    folder.mkdir(parents=True, exist_ok=True)
    conns = Connections(ws, Relay(), auto_smoke=False)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    failed = 0
    print("\nLive check: one real prompt per provider in use")
    for name in used:
        p = settings.providers[name]
        if p.kind == "fake":
            continue
        path = folder / f"{name}-{stamp}.jsonl"
        status, detail = asyncio.run(conns.smoke(name, transcript=path))
        failed += status != "ok"
        print(f"  {'ok  ' if status == 'ok' else 'FAIL'} {name:<12} {detail[:120]}")
        print(f"       transcript: {path}")
    if failed:
        raise CliError(f"{failed} provider(s) failed the live check (see the transcripts)")


def cmd_service(a: argparse.Namespace) -> None:
    """Run Bench in the background at login: launchd on macOS, a systemd user unit on Linux."""
    from app import service

    s = service.Service.here(home(), a.port or ENV.bench_port)
    try:
        if a.service_cmd == "install":
            if not (home() / "bench.toml").exists():
                raise CliError(f"no workspace at {home()}: run `bench setup` first")
            if a.dry_run:
                print(f"# {s.file}\n{s.content()}")
                for argv in s.commands("install"):
                    print("$ " + " ".join(argv))
                return
            for line in service.install(s):
                print(line)
            _audit("settings", "service installed", str(s.file))
        elif a.service_cmd == "uninstall":
            for line in service.uninstall(s):
                print(line)
            _audit("settings", "service removed", str(s.file))
        else:
            running, line = service.status(s)
            print(line)
            if not running:
                raise CliError("the service does not run")
    except service.ServiceError as e:
        raise CliError(str(e)) from e


def cmd_backup(a: argparse.Namespace) -> None:
    """A .tar.gz of the workspace (no worktrees, no secrets; the database by online backup)."""
    from app import backup

    dest = Path(a.path).expanduser() if a.path else backup.default_path(home())
    try:
        path, count = backup.backup(home(), dest, _db_path())
    except (backup.BackupError, OSError) as e:
        raise CliError(f"no backup: {e}") from e
    size = path.stat().st_size / 1024 / 1024
    print(f"Backup: {path} ({count} files, {size:.1f} MB)")
    print("Sign-ins and secrets are not in it: set them again after a restore.")
    _audit("backup", str(path), f"{count} files")


def cmd_restore(a: argparse.Namespace) -> None:
    from app import backup

    target = Path(a.to).expanduser() if a.to else home()
    try:
        count = backup.restore(Path(a.archive), target, a.force)
    except (backup.BackupError, OSError, ValueError) as e:
        raise CliError(f"not restored: {e}") from e
    print(f"Restored {count} files into {target}.")
    print("Next: `bench serve`; then set your secrets and sign-ins again in Settings.")


def cmd_serve(a: argparse.Namespace) -> None:
    env = child_env()
    env["STARIO_PORT"] = a.port or ENV.stario_port or ENV.bench_port
    env.setdefault("STARIO_REQUESTS_MAX_BODY_BYTES", str(27 * 1024 * 1024))  # 25 MB attachments
    env.setdefault("BENCH_HOME", str(home()))
    if not (Path(env["BENCH_HOME"]).expanduser() / "bench.toml").exists():
        raise CliError(f"no workspace at {env['BENCH_HOME']}: run `bench init` first")
    from app import lock
    from app.config import Config
    from app.workspace import private_state

    state = Config(
        bench_home=Path(env["BENCH_HOME"]), data_dir=Path(env.get("PROJECT_DATA_DIR", ""))
    ).state_dir
    private_state(state)  # .bench/ is yours alone: 0700, its database and logs 0600
    try:
        held = lock.take(state, env["STARIO_PORT"])  # held while the supervisor runs
    except lock.AlreadyRunning as e:
        if ENV.bench_service:
            # The background service, while you run Bench by hand: a clean exit, so launchd
            # and systemd do not start it again every few seconds.
            print(f"{e} The service does not start a second one.")
            return
        raise CliError(str(e)) from None
    if a.direct:  # the server takes the lock itself; this was the check for a clear message
        lock.release(held)
    print(
        f"Bench on http://127.0.0.1:{env['STARIO_PORT']}  (workspace {env['BENCH_HOME']})",
        flush=True,
    )
    if not a.no_open:
        _open_when_up(env["STARIO_PORT"])
    if a.direct:
        os.execve(sys.executable, [sys.executable, "-m", "app.main"], env)
    from app.supervisor import Supervisor
    from app.workspace import Workspace

    def say(line: str) -> None:
        print(f"[supervisor] {line}", flush=True)

    Supervisor(Workspace(Path(env["BENCH_HOME"])), env["STARIO_PORT"], env, say=say).run()


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _print_messages(rows: list[dict[str, Any]]) -> int:
    from app.layout import when

    last = 0
    for m in rows:
        who = "you" if m["role"] == "you" else (m["agent"] or "bench")
        if m["role"] in ("task", "item"):
            continue  # cards in the web page
        print(f"\n[{when(m['created'])}] {who}:\n{m['body']}")
        if m.get("answer"):
            print(f"  → {m['answer']}")
        last = int(m["id"])
    return last


def _thread_of(agent: str) -> str:
    if not agent:
        return "chat"
    lead = call("GET", "/api/status")["lead"]
    return "chat" if agent == lead else f"dm:{agent}"


def _wait_for_reply(after: int, seconds: float, thread: str = "chat") -> int:
    """Print messages after `after` until the agent stops working or time runs out."""
    deadline = time.time() + seconds
    seen_reply = False
    while time.time() < deadline:
        rows = call("GET", f"/api/messages?thread={thread}&after={after}")["messages"]
        new = [m for m in rows if m["role"] != "you"]
        after = max([after, *[int(m["id"]) for m in rows]])
        if new:
            _print_messages(new)
            seen_reply = True
        running = [r for r in call("GET", "/api/status")["running"] if r["thread"] == thread]
        if seen_reply and not running:
            failed = any(m["role"] == "system" and "fail" in m["body"].lower() for m in new)
            if failed:
                raise CliError("the agent failed (see above)")
            return after
        time.sleep(1.5)
    return after


def _last_id(thread: str = "chat") -> int:
    rows = call("GET", f"/api/messages?thread={thread}")["messages"]
    return int(rows[-1]["id"]) if rows else 0


def cmd_say(a: argparse.Namespace) -> None:
    text = text_arg(" ".join(a.text))
    for path in a.file or []:
        text += "\n\n" + _attach(path)
    thread = _thread_of(a.agent or "")
    after = _last_id(thread) if a.wait else 0
    r = call("POST", "/api/say", {"text": text, "agent": a.agent or ""})
    if a.wait:
        _wait_for_reply(after, a.timeout, r.get("thread", thread))
    else:
        print(f"sent to {r.get('agent', 'the lead')}")


def _attach(path: str) -> str:
    """A file for an agent: copied into the workspace inbox, named by its path."""
    import shutil

    src = Path(path).expanduser().resolve()
    if not src.is_file():
        raise CliError(f"no file at {src}")
    dest_dir = home() / "inbox" / time.strftime("%Y-%m-%d")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    n = 1
    while dest.exists():
        dest = dest_dir / f"{src.stem}-{n}{src.suffix}"
        n += 1
    shutil.copyfile(src, dest)
    return f"Attached: {dest}"


def _read_message() -> str | None:
    """One message: a line, or several lines between \"\"\" marks (paste a trace that way).
    None at the end of input."""
    try:
        first = input("\nyou> ")
    except EOFError:
        print()
        return None
    if first.strip() != '"""':
        return first.strip()
    lines: list[str] = []
    while True:
        try:
            line = input("... ")
        except EOFError:
            break
        if line.strip() == '"""':
            break
        lines.append(line)
    return "\n".join(lines)


def cmd_chat(a: argparse.Namespace) -> None:
    status = call("GET", "/api/status")
    agent = a.agent or status["lead"]
    thread = _thread_of(agent)
    print(f'Chat with {agent}. Paste many lines between """ marks. Ctrl+D or "exit" ends.')
    after = _last_id(thread)
    while True:
        asks = call("GET", "/api/approvals")["approvals"]
        if asks:
            print(f"\n({plural(len(asks), 'question')} for you: `bench approvals`)")
        text = _read_message()
        if text is None or text in ("exit", "quit"):
            return
        if not text.strip():
            continue
        call("POST", "/api/say", {"text": text, "agent": agent})
        try:
            after = _wait_for_reply(after, a.timeout, thread)
        except CliError as e:
            print(f"bench: {e}")


def cmd_notify(a: argparse.Namespace) -> None:
    call("POST", "/api/notify", {"text": text_arg(" ".join(a.text))})
    print("posted")


def cmd_task_new(a: argparse.Namespace) -> None:
    body = {
        "agent": a.agent or "",
        "person": a.person or "",
        "brief": text_arg(" ".join(a.brief)),
        "title": a.title or "",
        "batch": a.batch or "",
    }
    for path in a.file or []:
        body["brief"] += "\n\n" + _attach(path)
    r = call("POST", "/api/tasks", body)
    who = a.person or a.agent or "a new worker"
    print(f"task #{r['task']} for {who}. Its result comes back to you.")


def cmd_task_done(a: argparse.Namespace) -> None:
    text = text_arg(" ".join(a.result)) if a.result else ""
    call("POST", f"/api/tasks/{a.id}/done", {"result": text, "failed": a.failed})
    print(f"task #{a.id} {'failed' if a.failed else 'done'}; the result goes back to who asked")


def cmd_fanout(a: argparse.Namespace) -> None:
    """One task per brief, all in one batch: the results come back together."""
    briefs = [b for b in (text_arg(x).strip() for x in a.briefs) if b]
    if a.briefs == ["-"]:
        briefs = [line.strip() for line in briefs[0].splitlines() if line.strip()] if briefs else []
    if not briefs:
        raise CliError("give one brief per argument, or '-' and one brief per line on stdin")
    batch = a.batch or f"batch-{int(time.time())}"
    # No --agent: one new worker per brief (fresh coding agents, as many as there are briefs).
    agents = [x.strip() for x in (a.agent or "").split(",") if x.strip()] or [""]
    ids = []
    for agent in agents:
        for brief in briefs:
            title = (a.title or brief.splitlines()[0])[:70]
            title += f" [{agent}]" if len(agents) > 1 else ""
            r = call(
                "POST",
                "/api/tasks",
                {"agent": agent, "brief": brief, "batch": batch, "title": title},
            )
            ids.append(f"#{r['task']}")
    print(
        f"batch {batch}: {plural(len(ids), 'task')} for {', '.join(x or 'workers' for x in agents)} ({', '.join(ids)}). "
        "The results come back together when all finish."
    )


def cmd_task_ls(a: argparse.Namespace) -> None:
    status = "" if a.all else a.status
    agent = f"&agent={a.agent}" if a.agent else ""
    rows = call("GET", f"/api/tasks?status={status}{agent}")["tasks"]
    if a.json:
        return show(rows, True)
    for t in rows:
        project = f" [{t['project']}]" if t["project"] else ""
        print(f"#{t['id']:<4} {t['status']:<9} {t['agent']:<12}{project} {t['title']}")
    if not rows:
        print("no tasks")


def cmd_task_show(a: argparse.Namespace) -> None:
    r = call("GET", f"/api/tasks/{a.id}")
    if a.json:
        return show(r, True)
    t = r["task"]
    print(
        f"#{t['id']} {t['title']}\n{t['status']} · {t['agent']} · project {t['project'] or '-'} · asked by {t['requested_by']}"
    )
    _print_messages(r["messages"])
    for q in r["approvals"]:
        print(f"\nQUESTION #{q['id']}: {q['question']}  options: {_options(q['options'])}")
    if t.get("branch"):
        where = f" in {t['workdir']}" if t.get("workdir") else ""
        print(f"\nbranch {t['branch']}{where}")
    if r.get("runs"):
        print("runs: " + ", ".join(f"{x['id']} ({x['status']})" for x in r["runs"][:5]))
    for k in r.get("children", []):
        print(f"  subtask #{k['id']} {k['status']:<9} {k['agent']:<12} {k['title']}")
    if t["result"]:
        print(f"\nRESULT:\n{t['result']}")


def cmd_task_cancel(a: argparse.Namespace) -> None:
    call("POST", f"/api/tasks/{a.id}/cancel")
    print(f"task #{a.id} cancelled")


def cmd_task_retry(a: argparse.Namespace) -> None:
    call("POST", f"/api/tasks/{a.id}/retry", {})
    print(f"task #{a.id} runs again")


def cmd_task_restore(a: argparse.Namespace) -> None:
    r = call("POST", f"/api/tasks/{a.id}/restore", {})
    print("restored " + ", ".join(f"#{i}" for i in r["restored"]))


def cmd_timer_restore(a: argparse.Namespace) -> None:
    call("POST", f"/api/timers/{a.id}/restore", {})
    print(f"timer #{a.id} is back")


def cmd_task_say(a: argparse.Namespace) -> None:
    call("POST", f"/api/tasks/{a.id}/messages", {"text": text_arg(" ".join(a.text))})
    print("sent")


def cmd_ask(a: argparse.Namespace) -> None:
    r = call("POST", "/api/ask", {"question": " ".join(a.question), "options": a.option or []})
    print(f"question #{r['approval']} sent to the user. {r['note']}")


def _options(raw: str) -> str:
    return " ".join(f"[{o}]" for o in cast(list[str], loads(raw))) or "free text"


def cmd_approvals(a: argparse.Namespace) -> None:
    from app.layout import when

    rows = call("GET", "/api/approvals")["approvals"]
    if a.json:
        return show(rows, True)
    for q in rows:
        where = f"task #{q['task_id']}" if q["task_id"] else "chat"
        print(
            f"#{q['id']} {q['agent']} ({where}, {when(q['created'])}): {q['question']}\n"
            f"    options: {_options(q['options'])}"
        )
    if not rows:
        print("no questions wait for you")


def cmd_answer(a: argparse.Namespace) -> None:
    call("POST", f"/api/approvals/{a.id}", {"answer": " ".join(a.answer)})
    print("answer sent")


def cmd_timer_add(a: argparse.Namespace) -> None:
    r = call(
        "POST",
        "/api/timers",
        {
            "prompt": text_arg(" ".join(a.prompt)),
            "agent": a.agent or "",
            "cron": a.cron or "",
            "when": a.when or "",
        },
    )
    print(f"timer #{r['timer']}, next run {r['next_due']}")


def cmd_timer_ls(a: argparse.Namespace) -> None:
    rows = call("GET", "/api/timers")["timers"]
    if a.json:
        return show(rows, True)
    for t in rows:
        state = t["next_due"] if t["active"] else "paused"
        print(
            f"#{t['id']:<4} {state:<17} {t['agent']:<12} {t['cron'] or 'once':<15} {t['prompt'].splitlines()[0][:70]}"
        )
    if not rows:
        print("no timers")


def cmd_timer_rm(a: argparse.Namespace) -> None:
    call("POST", f"/api/timers/{a.id}/delete")
    print(f"timer #{a.id} deleted")


def cmd_event(a: argparse.Namespace) -> None:
    r = call(
        "POST",
        "/api/events",
        {
            "agent": a.agent or "",
            "kind": a.kind,
            "source": a.source,
            "dedupe": a.dedupe or "",
            "body": text_arg(" ".join(a.body)),
        },
    )
    print("duplicate, ignored" if r["duplicate"] else "added to the inbox")


def cmd_status(a: argparse.Namespace) -> None:
    r = call("GET", "/api/status")
    if a.json:
        return show(r, True)
    c = r["counts"]
    print(f"Workspace {r['home']} · lead {r['lead']}")
    print(
        f"{plural(c['open_tasks'], 'open task')} ({c['waiting_tasks']} waiting) · "
        f"{plural(c['pending_approvals'], 'question')} for you · {c['running']} running · "
        f"{c['pending_events']} waiting to start"
    )
    width = max((len(n) for n in r["agents"]), default=8) + 2
    for name, ag in r["agents"].items():
        n = ag.get("running", 1 if ag["busy"] else 0)
        state = f"{n} running" if n else "idle"
        print(f"  {name:<{width}} {ag['provider']:<10} {state:<10} {ag['description'][:60]}")


def cmd_log(a: argparse.Namespace) -> None:
    """The log of a run, or of the latest run of a task; -f follows it while it runs."""
    run_id = a.id
    if a.task:
        runs = call("GET", f"/api/tasks/{a.task}")["runs"]
        if not runs:
            raise CliError(f"task #{a.task} has no runs yet")
        run_id = runs[0]["id"]
    if run_id is None:
        raise CliError("give a run id, or --task <id>")
    shown = 0
    while True:
        r = call("GET", f"/api/runs/{run_id}")
        lines = r["log"]
        for line in lines[shown:]:
            print(line, flush=True)
        shown = len(lines)
        if not a.follow or r["run"]["status"] != "running":
            return
        time.sleep(1.5)


def cmd_action_add(a: argparse.Namespace) -> None:
    body = {
        "text": text_arg(" ".join(a.text)),
        "owner": a.owner or "me",
        "due": a.due or "",
        "agent": a.agent or "",
        "source": a.source or "",
    }
    r = call("POST", "/api/actions", body)
    due = f", due {r['due'].replace('T', ' ')}" if r.get("due") else ""
    print(f"action #{r['action']}{due}")


def cmd_actions(a: argparse.Namespace) -> None:
    rows = call("GET", f"/api/actions?all={'1' if a.all else ''}")["actions"]
    if a.json:
        return show(rows, True)
    for x in rows:
        due = (x["due"] or "").replace("T", " ")
        where = f" [{x['project']}]" if x["project"] else ""
        who = "" if x["owner"] in ("me", "you", "") else f" ({x['owner']})"
        print(f"#{x['id']:<4} {due:<16} {x['text']}{who}{where}")
    if not rows:
        print("no open actions")


def cmd_action_done(a: argparse.Namespace) -> None:
    call("POST", f"/api/actions/{a.id}/done", {})
    print(f"action #{a.id} done")


def cmd_decide(a: argparse.Namespace) -> None:
    r = call(
        "POST",
        "/api/note",
        {"kind": "decision", "text": " ".join(a.text), "owner": a.by or "", "agent": a.agent or ""},
    )
    print(f"added to {r['file']}")


def cmd_risk(a: argparse.Namespace) -> None:
    r = call(
        "POST",
        "/api/note",
        {
            "agent": a.agent or "",
            "kind": "risk",
            "text": " ".join(a.text),
            "impact": a.impact or "",
            "owner": a.owner or "",
        },
    )
    print(f"added to {r['file']}")


def cmd_watch(a: argparse.Namespace) -> None:
    """One line per question or result, for a terminal next to your editor. A question waits
    for y (yes), n (no), d (show the diff), s (skip), or a typed answer."""
    import select

    seen: set[int] = set()
    first = call("GET", "/api/watch")
    since = first["now"]
    print("Watching Bench. Ctrl+C ends.", flush=True)
    while True:
        r = call("GET", f"/api/watch?since={since}")
        since = r["now"]
        for t in r["finished"]:
            mark = "✓" if t["status"] == "done" else "✕"
            where = f"{t['project']} " if t["project"] else ""
            cost = f" · ${t['cost']:.2f}" if t.get("cost") else ""
            proof = f" · {t['proof']}" if t["proof"] else ""
            print(
                f"{mark} {where}#{t['id']} {t['title']}{proof}{cost}\n    {t['first']}", flush=True
            )
            if a.bell:
                print("\a", end="", flush=True)
        fresh = [q for q in r["approvals"] if q["id"] not in seen]
        for q in fresh:
            seen.add(q["id"])
            where = f"task #{q['task_id']}" if q["task_id"] else "chat"
            proof = f"\n    {q['proof']}" if q["proof"] else ""
            options = cast(list[str], loads(q["options"])) or ["yes", "no"]
            print(f"\n? #{q['id']} {q['agent']} ({where}): {q['question']}{proof}", flush=True)
            print(
                f"  [y] {options[0]}  [n] {options[-1]}  [d] diff  [s] skip, or type an answer",
                flush=True,
            )
            if a.bell:
                print("\a", end="", flush=True)
            while True:
                print("> ", end="", flush=True)
                line = sys.stdin.readline().strip()
                if line == "d" and q["task_id"]:
                    print(call("GET", f"/api/tasks/{q['task_id']}/diff")["diff"] or "(no changes)")
                    continue
                if line in ("s", ""):
                    break
                answer = options[0] if line == "y" else options[-1] if line == "n" else line
                call("POST", f"/api/approvals/{q['id']}", {"answer": answer})
                print(f"  answered: {answer}", flush=True)
                break
        ready, _, _ = select.select([sys.stdin], [], [], a.every)
        if ready:
            sys.stdin.readline()  # a stray Enter


def cmd_clean(a: argparse.Namespace) -> None:
    r = call("POST", "/api/clean", {"dry_run": a.dry_run, "agent": a.agent or ""})
    for line in r["done"]:
        print(("would remove " if a.dry_run else "") + line)
    if not r["done"]:
        print("nothing to clean")


def cmd_upgrade(a: argparse.Namespace) -> None:
    r = call("POST", "/api/upgrade", {"ref": a.ref})
    print(f"upgrade #{r['upgrade']} to {r['sha'][:10]}. {r['note']}")


def cmd_rollback(a: argparse.Namespace) -> None:
    print(call("POST", "/api/rollback", {})["note"])


def cmd_releases(a: argparse.Namespace) -> None:
    r = call("GET", "/api/upgrades")
    if a.json:
        return show(r, True)
    print(f"running release {r['release'][:12]}")
    for u in r["upgrades"]:
        who = f"task #{u['task_id']}" if u["task_id"] else u["requested_by"]
        print(f"#{u['id']:<4} {u['status']:<9} {u['sha'][:10]:<11} {u['ref']:<30} {who}")
        if u["status"] == "failed" and u["detail"]:
            print("      " + u["detail"].splitlines()[0][:110])


def cmd_connections(a: argparse.Namespace) -> None:
    r = (
        call("POST", "/api/connections/refresh", {})
        if a.refresh
        else call("GET", "/api/connections")
    )
    if a.json:
        return show(r, True)
    mark = {
        "ok": "ok  ",
        "warn": "WARN",
        "error": "FAIL",
        "off": "off ",
        "unknown": "?   ",
        "checking": "... ",
    }
    group = ""
    for x in r["connections"]:
        if x["group"] != group:
            group = x["group"]
            print(f"\n{group}")
        users = f"  (used by {', '.join(x['used_by'])})" if x["used_by"] else ""
        print(f"  {mark.get(x['status'], x['status'])} {x['name']:<22} {x['detail'][:90]}{users}")
    c = r["counts"]
    print(
        f"\n{c['ok']} ok, {c['warn']} need attention, {c['error']} failing; checked {r['checked'] or 'never'}"
    )


def _graph_client():
    from app.graph import GraphClient
    from app.workspace import Workspace

    ws = Workspace(home())
    return GraphClient(ws, ws.settings().graph)


def cmd_graph_login(a: argparse.Namespace) -> None:
    client = _graph_client()
    if not client.src.client_id:
        raise CliError(
            "set sources.graph.client_id in bench.toml first (an Entra app registration, public client)"
        )
    client.login()


def cmd_graph_poll(a: argparse.Namespace) -> None:
    for line in _graph_client().poll():
        print(line)


# Accounts and MCP sign-in -------------------------------------------------------


def _owner_only(what: str) -> None:
    if ENV.bench_agent or ENV.bench_token:
        raise CliError(f"an agent may not {what}")


def _browse(r: dict[str, Any], name: str, wait: float = 600) -> None:
    """Open the sign-in page, print it too, and wait until the account is signed in."""
    import webbrowser

    url = str(r.get("url") or "")
    if not url:
        print(f"{name}: no sign-in needed.")
        return
    if r.get("code"):
        print(f"Code: {r['code']}")
    print(f"Sign in here: {url}")
    with contextlib.suppress(Exception):
        webbrowser.open(url)
    deadline = time.time() + wait
    while time.time() < deadline:
        time.sleep(2)
        rows = call("GET", "/api/accounts")["accounts"]
        acct = next((x for x in rows if x["id"] == name), None)
        if acct and acct["status"] == "signed-in":
            print(f"Signed in to {acct['name']}.")
            return
        if acct and acct["status"] == "needs-sign-in" and acct.get("detail"):
            raise CliError(acct["detail"])
    raise CliError("no sign-in within 10 minutes: run the command again")


def cmd_account(a: argparse.Namespace) -> None:
    _owner_only("sign in to accounts")
    if a.account_cmd == "ls":
        r = call("GET", "/api/accounts")
        if a.json:
            return show(r, True)
        for x in r["accounts"]:
            users = ", ".join(x["used_by"]) or "nobody"
            extra = " · ".join(
                v
                for v in (
                    x["who"],
                    f"expires {x['expires'][:16]} UTC" if x["expires"] else "",
                    x["detail"],
                )
                if v
            )
            print(
                f"  {x['status']:<14} {x['id']:<24} used by {users}"
                + (f"  ({extra})" if extra else "")
            )
        for k, d in r.get("devices", {}).items():
            print(f"  {k}: enter {d['code']} at {d['url']}")
        return None
    from app.accounts import resolve

    name = resolve(a.name)
    if a.account_cmd == "logout":
        r = call("POST", "/api/accounts/logout", {"name": name})
        print(f"Signed out of {name}" + (" (revoked at the server)." if r.get("revoked") else "."))
        return None
    _browse(call("POST", "/api/accounts/login", {"name": name}), name)
    return None


def cmd_mcp_add(a: argparse.Namespace) -> None:
    _owner_only("add MCP servers")
    body = {
        "name": a.name,
        "url": a.url,
        "agents": a.agent or [],
        "client_id": a.client_id or "",
        "scopes": " ".join(a.scope or []),
    }
    r = call("POST", "/api/mcp", body)
    if r.get("added_to"):
        print(f"Added {a.name} to: {', '.join(r['added_to'])}")
    _browse(r, r["account"])


def cmd_mcp_token(a: argparse.Namespace) -> None:
    """Claude Code's headersHelper: print the run's headers for one MCP server as JSON."""
    if not ENV.bench_token:
        raise CliError("only an agent run asks for an MCP token (BENCH_TOKEN is not set)")
    r = call("GET", f"/api/mcp-token/{urllib.parse.quote(a.server, safe='')}")
    print(dumps(r.get("headers", {})))


# Parser ---------------------------------------------------------------------------


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="bench", description="Talk to your agents, hand them work, answer their questions."
    )
    p.add_argument(
        "--json", action="store_true", help="print raw JSON where a command lists things"
    )
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("init", help="create a workspace (default $BENCH_HOME or ~/Bench)")
    s.add_argument("path", nargs="?")
    s.add_argument("--force", action="store_true", help="overwrite files that exist")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("setup", help="first run: pick a provider, test it, add a project agent")
    s.set_defaults(fn=cmd_setup)

    s = sub.add_parser("doctor", help="check providers, tools and sources (no server needed)")
    s.add_argument("--smoke", action="store_true", help="also send one test prompt per provider")
    s.add_argument(
        "--live",
        action="store_true",
        help="one real prompt per provider in use; the transcripts go to .bench/live/",
    )
    s.set_defaults(fn=cmd_doctor)

    service = sub.add_parser(
        "service", help="run Bench in the background at login (launchd, systemd)"
    ).add_subparsers(dest="service_cmd", required=True)
    s = service.add_parser("install", help="write the launchd agent or systemd unit and start it")
    s.add_argument("--port")
    s.add_argument("--dry-run", action="store_true", help="print the file, change nothing")
    s.set_defaults(fn=cmd_service)
    s = service.add_parser("uninstall", help="stop it and remove the file")
    s.add_argument("--port")
    s.set_defaults(fn=cmd_service)
    s = service.add_parser("status", help="is it installed, does it run")
    s.add_argument("--port")
    s.set_defaults(fn=cmd_service)

    s = sub.add_parser("backup", help="a .tar.gz of the workspace (no worktrees, no secrets)")
    s.add_argument("path", nargs="?", help="a file or a folder (default: next to the workspace)")
    s.set_defaults(fn=cmd_backup)
    s = sub.add_parser("restore", help="unpack a backup into a new folder")
    s.add_argument("archive")
    s.add_argument("--to", help="the new workspace folder (default $BENCH_HOME or ~/Bench)")
    s.add_argument("--force", action="store_true", help="unpack into a folder that is not empty")
    s.set_defaults(fn=cmd_restore)

    s = sub.add_parser("serve", help="run the Bench server and the agents, under the supervisor")
    s.add_argument("--port")
    s.add_argument(
        "--direct", action="store_true", help="no supervisor: no crash restarts, no upgrades"
    )
    s.add_argument("--no-open", action="store_true", help="do not open the browser")
    s.set_defaults(fn=cmd_serve)

    s = sub.add_parser("open", help="open Bench in the browser (the pages need this key)")
    s.add_argument("--print", action="store_true", help="only print the address")
    s.set_defaults(fn=cmd_open)

    s = sub.add_parser("say", help="send a message to the lead (or --agent)")
    s.add_argument("text", nargs="+")
    s.add_argument("--agent", help="an agent; a project is an agent too (--agent acme)")
    s.add_argument("--file", action="append", help="attach a file (repeat for more)")
    s.add_argument("--wait", action="store_true", help="print the reply when it comes")
    s.add_argument("--timeout", type=float, default=600)
    s.set_defaults(fn=cmd_say)

    s = sub.add_parser("chat", help="an interactive chat with the lead (or --agent)")
    s.add_argument("--agent")
    s.add_argument("--timeout", type=float, default=900)
    s.set_defaults(fn=cmd_chat)

    s = sub.add_parser("notify", help="(agents) post a short update to the user's chat")
    s.add_argument("text", nargs="+")
    s.set_defaults(fn=cmd_notify)

    task = sub.add_parser("task", help="tasks for dedicated agents").add_subparsers(
        dest="task_cmd", required=True
    )
    s = task.add_parser("new", help="hand a task to an agent")
    who = s.add_mutually_exclusive_group()
    who.add_argument("--agent", help="an agent by name (default: a new worker, a coding agent)")
    who.add_argument("--person", help="a person, e.g. 'Ana': you pass it on and mark it done")
    s.add_argument("--title")
    s.add_argument("--batch", help="tasks with the same batch report back once, together")
    s.add_argument("--file", action="append", help="attach a file (repeat for more)")
    s.add_argument("brief", nargs="+", help="what to do and what done looks like ('-' reads stdin)")
    s.set_defaults(fn=cmd_task_new)
    s = task.add_parser("done", help="mark a person's task done; the result goes back")
    s.add_argument("id", type=int)
    s.add_argument("result", nargs="*", help="what came back ('-' reads stdin)")
    s.add_argument("--failed", action="store_true", help="it could not be done")
    s.set_defaults(fn=cmd_task_done)
    s = task.add_parser("ls", help="list tasks")
    s.add_argument("--status", default="open", help="open, queued, running, waiting, done, failed")
    s.add_argument("--agent")
    s.add_argument("--all", action="store_true")
    s.set_defaults(fn=cmd_task_ls)
    s = task.add_parser("show", help="show a task, its thread and result")
    s.add_argument("id", type=int)
    s.set_defaults(fn=cmd_task_show)
    s = task.add_parser("cancel", help="cancel a task and stop its run")
    s.add_argument("id", type=int)
    s.set_defaults(fn=cmd_task_cancel)
    s = task.add_parser("retry", help="run a failed, cancelled or stuck task again")
    s.add_argument("id", type=int)
    s.set_defaults(fn=cmd_task_retry)
    s = task.add_parser("restore", help="bring a cancelled task back, with its thread")
    s.add_argument("id", type=int)
    s.set_defaults(fn=cmd_task_restore)
    s = task.add_parser("say", help="add a note to a task; it wakes its agent")
    s.add_argument("id", type=int)
    s.add_argument("text", nargs="+")
    s.set_defaults(fn=cmd_task_say)

    s = sub.add_parser("ask", help="(agents) ask the user a question, then end the run")
    s.add_argument("question", nargs="+")
    s.add_argument("--option", action="append", help="a choice; repeat for more")
    s.set_defaults(fn=cmd_ask)

    s = sub.add_parser("approvals", help="questions that wait for you")
    s.set_defaults(fn=cmd_approvals)
    s = sub.add_parser("answer", help="answer a question")
    s.add_argument("id", type=int)
    s.add_argument("answer", nargs="+")
    s.set_defaults(fn=cmd_answer)

    s = sub.add_parser("connect", help="install, sign in and test an agent CLI")
    s.add_argument("kind", choices=["copilot", "grok", "claude", "cursor"])
    s.add_argument("--use", action="store_true", help="make every agent use it")
    s.add_argument("--yes", action="store_true", help="run the installer without asking")
    s.set_defaults(fn=cmd_connect)

    s = sub.add_parser("audit", help="permission decisions and what you did (--json, --csv)")
    s.add_argument("--since", default="7d", help="7d, 12h, or a date (default 7d; 'all')")
    s.add_argument("--kind", default="", help="tool, answer, cancel, secret, settings, …")
    s.add_argument("--agent", default="")
    s.add_argument("--json", action="store_true")
    s.add_argument("--csv", action="store_true", help="CSV, oldest first, with a header")
    s.set_defaults(fn=cmd_audit)
    s = sub.add_parser("token", help="print your owner token (for your own scripts)")
    s.set_defaults(fn=cmd_token)

    secret = sub.add_parser("secret", help="keys and tokens for the agents' tools").add_subparsers(
        dest="secret_cmd", required=True
    )
    s = secret.add_parser("set", help="save a secret (the value from a prompt or stdin)")
    s.add_argument("name")
    s.add_argument("--agent", action="append", help="only for this agent (repeat for more)")
    s.set_defaults(fn=cmd_secret)
    s = secret.add_parser("ls", help="list the names (never the values)")
    s.set_defaults(fn=cmd_secret)
    s = secret.add_parser("rm", help="remove a secret")
    s.add_argument("name")
    s.set_defaults(fn=cmd_secret)

    timer = sub.add_parser("timer", help="schedules and follow-ups").add_subparsers(
        dest="timer_cmd", required=True
    )
    s = timer.add_parser("add", help="add a schedule (--cron) or a follow-up (--when)")
    s.add_argument("prompt", nargs="+")
    s.add_argument("--agent", help="default: the calling agent, or the lead")
    s.add_argument("--cron", help="'30 8 * * 1-5' (local time) or @daily, @weekdays")
    s.add_argument("--when", help="'in 2h', 'tomorrow 9:00', '2026-12-08 09:00'")
    s.set_defaults(fn=cmd_timer_add)
    s = timer.add_parser("ls", help="list timers")
    s.set_defaults(fn=cmd_timer_ls)
    s = timer.add_parser("rm", help="delete a timer (`bench timer restore` within 7 days)")
    s.add_argument("id", type=int)
    s.set_defaults(fn=cmd_timer_rm)
    s = timer.add_parser("restore", help="bring a deleted timer back (within 7 days)")
    s.add_argument("id", type=int)
    s.set_defaults(fn=cmd_timer_restore)

    s = sub.add_parser("event", help="add an event to an agent's inbox (scripts, Power Automate)")
    s.add_argument("body", nargs="+", help="'-' reads stdin")
    s.add_argument("--agent")
    s.add_argument("--kind", default="note")
    s.add_argument(
        "--source",
        default="webhook",
        help="webhook, mail, teams: outside sources are marked untrusted",
    )
    s.add_argument("--dedupe", help="a unique key; a second event with it is ignored")
    s.set_defaults(fn=cmd_event)

    s = sub.add_parser("fanout", help="hand many parallel tasks out as one batch")
    s.add_argument("--agent", help="a,b,c: each brief once for each agent (default: new workers)")
    s.add_argument("--title", help="the title of each task (default: the brief's first line)")
    s.add_argument("--batch")
    s.add_argument(
        "briefs", nargs="+", help="one brief per argument, or '-' for one per line on stdin"
    )
    s.set_defaults(fn=cmd_fanout)

    s = sub.add_parser(
        "upgrade", help="run another commit of Bench's own source (checked, with rollback)"
    )
    s.add_argument("ref", help="a branch, tag or commit in [self] source")
    s.set_defaults(fn=cmd_upgrade)
    s = sub.add_parser("rollback", help="run the previous release again")
    s.set_defaults(fn=cmd_rollback)
    s = sub.add_parser("releases", help="the running release and recent upgrades")
    s.set_defaults(fn=cmd_releases)

    s = sub.add_parser(
        "connections", help="providers, MCP servers, tools and sources, with their status"
    )
    s.add_argument("--refresh", action="store_true", help="check everything again now")
    s.set_defaults(fn=cmd_connections)

    action = sub.add_parser("action", help="action items (yours, from meetings)").add_subparsers(
        dest="action_cmd", required=True
    )
    s = action.add_parser("add", help="add an action item ('-' reads stdin)")
    s.add_argument("text", nargs="+")
    s.add_argument("--owner", help="who does it (default: me, the user)")
    s.add_argument("--due", help="'tomorrow 9:00', 'in 2h', '2026-12-08 09:00'")
    s.add_argument("--agent", help="the project agent it belongs to (default: the caller's)")
    s.add_argument("--source", help="where it comes from, e.g. 'meeting: acme standup'")
    s.set_defaults(fn=cmd_action_add)
    s = action.add_parser("done", help="mark an action item done")
    s.add_argument("id", type=int)
    s.set_defaults(fn=cmd_action_done)
    s = sub.add_parser("actions", help="your open action items")
    s.add_argument("--all", action="store_true", help="everyone's, not only yours")
    s.set_defaults(fn=cmd_actions)
    s = sub.add_parser("decide", help="record a decision in a project's decisions.md")
    s.add_argument("--agent", help="the project agent (default: the caller's project)")
    s.add_argument("--by", help="who decided")
    s.add_argument("text", nargs="+")
    s.set_defaults(fn=cmd_decide)
    s = sub.add_parser("risk", help="record a risk in a project's risks.md")
    s.add_argument("--agent", help="the project agent (default: the caller's project)")
    s.add_argument("--impact", choices=["high", "medium", "low"])
    s.add_argument("--owner")
    s.add_argument("text", nargs="+")
    s.set_defaults(fn=cmd_risk)

    s = sub.add_parser("watch", help="a live line per question and result; answer y/n/d")
    s.add_argument("--every", type=float, default=3.0, help="seconds between checks")
    s.add_argument("--bell", action="store_true", help="ring the terminal bell on news")
    s.set_defaults(fn=cmd_watch)

    s = sub.add_parser("clean", help="remove worktrees and merged branches of finished tasks")
    s.add_argument("--dry-run", action="store_true", help="only list what would go")
    s.add_argument("--agent", help="only this project agent's repos")
    s.set_defaults(fn=cmd_clean)

    s = sub.add_parser("status", help="counts, agents, running runs")
    s.set_defaults(fn=cmd_status)
    s = sub.add_parser("log", help="the log of a run (or --task: its latest run)")
    s.add_argument("id", type=int, nargs="?")
    s.add_argument("--task", type=int)
    s.add_argument("-f", "--follow", action="store_true", help="keep printing while it runs")
    s.set_defaults(fn=cmd_log)

    account = sub.add_parser(
        "account", help="sign-ins: MCP servers, Microsoft 365, GitHub"
    ).add_subparsers(dest="account_cmd", required=True)
    s = account.add_parser("ls", help="every account, its state and who may use it")
    s.set_defaults(fn=cmd_account)
    s = account.add_parser("login", help="sign in (opens the browser): graph, github, or a server")
    s.add_argument("name")
    s.set_defaults(fn=cmd_account)
    s = account.add_parser("logout", help="sign out: revoke at the server, forget the token")
    s.add_argument("name")
    s.set_defaults(fn=cmd_account)

    mcp = sub.add_parser("mcp", help="remote MCP servers that Bench signs in to").add_subparsers(
        dest="mcp_cmd", required=True
    )
    s = mcp.add_parser("add", help="add a server: Bench finds its sign-in and opens the browser")
    s.add_argument("name")
    s.add_argument("url")
    s.add_argument("--agent", action="append", help="put it on this agent's mcp list (repeat)")
    s.add_argument("--client-id", help="a client id you registered at the server")
    s.add_argument("--scope", action="append", help="a scope to ask for (repeat)")
    s.set_defaults(fn=cmd_mcp_add)
    s = sub.add_parser("mcp-token", help="(Claude Code's headersHelper) the headers for a server")
    s.add_argument("server")
    s.set_defaults(fn=cmd_mcp_token)

    graph = sub.add_parser("graph", help="Microsoft Graph source").add_subparsers(
        dest="graph_cmd", required=True
    )
    s = graph.add_parser(
        "login", help="sign in with the device code flow (or Settings → Accounts in the browser)"
    )
    s.set_defaults(fn=cmd_graph_login)
    s = graph.add_parser("poll", help="fetch new transcripts, chats and mail into drop/ once")
    s.set_defaults(fn=cmd_graph_poll)
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        args.fn(args)
    except CliError as e:
        print(f"bench: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
