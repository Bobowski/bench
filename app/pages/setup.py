"""Settings: connections, agents (a project is an agent), Bench itself, and the CLI. Read
from bench.toml."""

import asyncio
from dataclasses import dataclass, replace
from pathlib import Path

from litewriter import LiteWriter
from stario import App, Context, Relay, Writer, classes, h
from stario.datastar import SSE, at, data, literal, read_signals
from stario.json import dumps
from stario.markup import HtmlElement

from app import audit, budget, configure, vault
from app import data as db_
from app.accounts import Accounts
from app.avatars import EYES, HATS, PALETTE, STATES, Avatars, draw
from app.budget import Usage
from app.catalog import CATALOG
from app.connect import Job, run_in_pty
from app.connectors import Connection, Connections
from app.data import BOARD_CHANGES, Upgrade
from app.engine import Engine
from app.layout import AV, Chrome, badge, busy, head, icon, when
from app.oauth import OAuthError
from app.pages.accounts import (
    CLI_MCP_LOGIN,
    mcp_actions,
    mcp_state,
    render_accounts,
    render_add_mcp,
    slug,
)
from app.pages.activity import Filter, render_activity
from app.pages.start import Step, render_start, start_steps
from app.urls import (
    ACCOUNT_AGENTS,
    ACCOUNT_REMOVE,
    ACCOUNT_SIGNIN,
    ACCOUNT_SIGNOUT,
    ADDON_ADD,
    AGENT_ADD,
    AVATAR,
    CHAT,
    CONNECT,
    CONNECTION_TEST,
    CONNECTIONS_LIVE,
    CONNECTIONS_REFRESH,
    DESIGN,
    MCP_ADD,
    MCP_CLI_LOGIN,
    MCP_SIGNIN,
    MEMORY,
    NOTIFY_TEST,
    PROVIDER_PATH,
    ROLLBACK,
    SAY_HELLO,
    SECRET_DELETE,
    SECRET_PUT,
    SETUP,
    SETUP_LIVE,
    TASK,
)
from app.workspace import WORKER, Agent, Settings, Workspace, WorkspaceError

TABS = (
    ("start", "Start"),
    ("connections", "Connections"),
    ("accounts", "Accounts"),
    ("secrets", "Secrets"),
    ("agents", "Agents"),
    ("bench", "Bench"),
    ("cli", "CLI"),
    ("activity", "Activity"),
)
REPO_MODE = {"worktree": "own branch", "lock": "one at a time", "shared": "shared"}


@dataclass(frozen=True, slots=True)
class SetupPage:
    ws: Workspace
    db: LiteWriter
    engine: Engine
    supervised: bool
    connections: Connections
    relay: Relay[str]
    chrome: Chrome
    accounts: Accounts

    def register(self, app: App) -> None:
        app.add(SETUP, self.show)
        app.add(SETUP_LIVE, self.live)
        app.add(ROLLBACK, self.rollback)
        app.add(CONNECTIONS_LIVE, self.connections_live)
        app.add(CONNECTIONS_REFRESH, self.refresh)
        app.add(CONNECTION_TEST, self.test)
        app.add(AVATAR, self.avatar)
        app.add(AGENT_ADD, self.agent_add)
        app.add(ADDON_ADD, self.addon_add)
        app.add(PROVIDER_PATH, self.provider_path)
        app.add(CONNECT, self.connect)
        app.add(SECRET_PUT, self.secret_put)
        app.add(SECRET_DELETE, self.secret_delete)
        app.add(NOTIFY_TEST, self.notify_test)
        app.add(SAY_HELLO, self.say_hello)
        app.add(ACCOUNT_SIGNIN, self.account_signin)
        app.add(ACCOUNT_SIGNOUT, self.account_signout)
        app.add(ACCOUNT_AGENTS, self.account_agents)
        app.add(ACCOUNT_REMOVE, self.account_remove)
        app.add(MCP_ADD, self.mcp_add)
        app.add(MCP_SIGNIN, self.mcp_signin)
        app.add(MCP_CLI_LOGIN, self.mcp_cli_login)

    # Accounts and MCP sign-in -----------------------------------------------------------

    async def _go(self, w: Writer, result: dict[str, str], name: str) -> None:
        """Send the tab to the sign-in page, or say why there is none."""
        if result.get("code"):
            SSE(w).patch_signals(
                {"_toast": f"Enter the code {result['code']} on the sign-in page."}
            )
            SSE(w).navigate(SETUP.href(query={"tab": "accounts"}))
        elif result.get("url"):
            SSE(w).navigate(result["url"])
        else:
            SSE(w).patch_signals({"_toast": f"{name}: no sign-in needed."})
            SSE(w).navigate(SETUP.href(query={"tab": "connections"}))

    async def account_signin(self, c: Context, w: Writer) -> None:
        acct = str((await read_signals(c.req)).get("acct", ""))
        try:
            result = await self.accounts.sign_in(acct)
        except OAuthError as e:
            SSE(w).patch_signals({"_toast": str(e)})
            return
        await self._go(w, result, acct)

    async def account_signout(self, c: Context, w: Writer) -> None:
        acct = str((await read_signals(c.req)).get("acct", ""))
        if self.accounts.get(acct) is None:
            SSE(w).patch_signals({"_toast": "Not found."})
            return
        revoked = await self.accounts.sign_out(acct)
        SSE(w).patch_signals(
            {"_toast": "Signed out." + (" The server revoked the token." if revoked else "")}
        )
        SSE(w).navigate(SETUP.href(query={"tab": "accounts"}))

    async def account_agents(self, c: Context, w: Writer) -> None:
        s = await read_signals(c.req)
        acct = str(s.get("acct", ""))
        raw = str(s.get(f"who_{slug(acct)}", ""))
        try:
            await self.accounts.set_agents(acct, tuple(raw.replace(",", " ").split()))
        except OAuthError as e:
            SSE(w).patch_signals({"_toast": str(e)})
            return
        SSE(w).patch_signals({"_toast": "Saved."})
        SSE(w).navigate(SETUP.href(query={"tab": "accounts"}))

    async def account_remove(self, c: Context, w: Writer) -> None:
        acct = str((await read_signals(c.req)).get("acct", ""))
        found = self.accounts.get(acct)
        if found is None or found.kind != "mcp":
            SSE(w).patch_signals({"_toast": "Not found."})
            return
        await self.accounts.remove(acct)
        SSE(w).patch_signals(
            {"_toast": f"{found.name} removed. Its name stays on the agents' lists."}
        )
        SSE(w).navigate(SETUP.href(query={"tab": "accounts"}))

    async def mcp_add(self, c: Context, w: Writer) -> None:
        s = await read_signals(c.req)
        name = str(s.get("m_name", "")).strip()
        agents = str(s.get("m_agents", "")).replace(",", " ").split()
        try:
            _acct, url = await self.accounts.add_mcp(
                name,
                str(s.get("m_url", "")),
                str(s.get("m_client", "")).strip(),
                tuple(str(s.get("m_scopes", "")).split()),
            )
            if agents:
                await asyncio.to_thread(configure.add_mcp_server, self.ws, name, agents)
        except (OAuthError, WorkspaceError) as e:
            SSE(w).patch_signals({"_toast": str(e)})
            return
        c.app.create_task(self.connections.refresh())
        await self._go(w, {"url": url}, name)

    async def mcp_signin(self, c: Context, w: Writer) -> None:
        """Bench's own sign-in for a server from a CLI's config (a 401 is never a dead end)."""
        key = str((await read_signals(c.req)).get("conn", ""))
        conn = self.connections.items.get(key)
        url = str(conn.spec.get("url", "")) if conn and conn.spec else ""
        if conn is None or not url:
            SSE(w).patch_signals({"_toast": "Bench can sign in only to a server with a URL."})
            return
        try:
            _acct, auth = await self.accounts.add_mcp(conn.name, url)
        except OAuthError as e:
            SSE(w).patch_signals({"_toast": str(e)})
            return
        await self._go(w, {"url": auth}, conn.name)

    async def mcp_cli_login(self, c: Context, w: Writer) -> None:
        """The CLI's own MCP sign-in (`claude mcp login <name>`, `cursor-agent mcp login
        <name>`) in a terminal Bench drives; the row shows the link and the code."""
        key = str((await read_signals(c.req)).get("conn", ""))
        conn = self.connections.items.get(key)
        if conn is None or conn.provider not in CLI_MCP_LOGIN:
            SSE(w).patch_signals({"_toast": "Sign in inside that CLI."})
            return
        try:
            command = next(
                p.command for p in self.ws.settings().providers.values() if p.kind == conn.provider
            )
        except StopIteration, WorkspaceError:
            SSE(w).patch_signals({"_toast": f"No {conn.provider} in bench.toml."})
            return
        job_key = f"mcp-login:{key}"
        if (old := self.connections.jobs.get(job_key)) and old.running:
            return
        job = self.connections.jobs[job_key] = Job(job_key, step="signing in")

        def changed() -> None:
            self.relay.publish("connections", "connect")

        async def login() -> None:
            argv = [command, *CLI_MCP_LOGIN[conn.provider], conn.name]
            code = await run_in_pty(argv, job, changed, 600)
            job.step = "done" if code == 0 else "failed"
            job.detail = "" if code == 0 else f"exit code {code}"
            changed()
            await self.connections.refresh()

        c.app.create_task(login())
        SSE(w).patch_signals(
            {"_toast": f"{conn.provider} mcp login {conn.name}: finish in the browser."}
        )

    # Forms ---------------------------------------------------------------------------

    async def _change(
        self, w: Writer, fn, *args, ok: str, back: str, kind: str = "settings"
    ) -> None:
        try:
            await asyncio.to_thread(fn, self.ws, *args)
        except WorkspaceError as e:
            SSE(w).patch_signals({"_toast": str(e)})
            return
        # The audit keeps what changed, never a secret's value.
        shown = [str(a) for a in args if not (kind == "secret" and a is args[1])]
        await self.db.write(
            audit.record, kind, fn.__name__.replace("_", " "), " ".join(shown)[:300]
        )
        c_ = self.connections
        asyncio.get_running_loop().create_task(c_.refresh())
        SSE(w).patch_signals({"_toast": ok})
        SSE(w).navigate(SETUP.href(query={"tab": back}))

    async def agent_add(self, c: Context, w: Writer) -> None:
        s = await read_signals(c.req)
        name = str(s.get("a_name", ""))
        await self._change(
            w,
            configure.add_agent,
            name,
            str(s.get("a_desc", "")),
            str(s.get("a_provider", "")),
            str(s.get("a_shell", "")).replace(",", " ").split(),
            bool(s.get("a_write", True)),
            str(s.get("a_role", "")),
            bool(s.get("a_folder", True)),
            [x.strip() for x in str(s.get("a_repos", "")).splitlines() if x.strip()],
            str(s.get("a_title", "")),
            ok=f"Agent {name} added: talk to it in Chat.",
            back="agents",
        )

    async def addon_add(self, c: Context, w: Writer) -> None:
        name = c.match.params["name"]
        try:
            settings = self.ws.settings()
            provider = settings.agents[settings.lead].provider
            added = await asyncio.to_thread(configure.add_addon, self.ws, name, provider)
        except WorkspaceError as e:
            SSE(w).patch_signals({"_toast": str(e)})
            return
        SSE(w).patch_signals({"_toast": f"Added {', '.join(added) or 'nothing new'}."})
        SSE(w).navigate(SETUP.href(query={"tab": "agents"}))

    async def provider_path(self, c: Context, w: Writer) -> None:
        name = c.match.params["name"]
        command = str((await read_signals(c.req)).get(f"path_{name}", ""))
        await self._change(
            w,
            configure.set_provider_command,
            name,
            command,
            ok="Saved. Checking it now…",
            back="connections",
        )

    async def connect(self, c: Context, w: Writer) -> None:
        kind = c.match.params["kind"]
        if kind not in CATALOG:
            SSE(w).patch_signals({"_toast": f"Bench does not know {kind}."})
            return
        s = await read_signals(c.req)
        if s.get("cancel"):
            self.connections.cancel_connect(kind)
            w.empty()
            return
        confirmed = bool(s.get("confirm"))
        if confirmed:
            await self.db.write(audit.record, "settings", f"install {kind}", CATALOG[kind].install)
        c.app.create_task(self.connections.connect(kind, confirmed))
        SSE(w).patch_signals({"_toast": f"Connecting {CATALOG[kind].title}…"})

    async def secret_put(self, c: Context, w: Writer) -> None:
        s = await read_signals(c.req)
        name = str(s.get("s_name", "")).strip().upper()
        agents = tuple(str(s.get("s_agents", "")).replace(",", " ").split())
        await self._change(
            w,
            vault.put,
            name,
            str(s.get("s_value", "")),
            agents,
            ok=f"{name} saved. The next runs get it.",
            back="secrets",
            kind="secret",
        )

    async def secret_delete(self, c: Context, w: Writer) -> None:
        name = c.match.params["name"]
        await self._change(
            w, vault.remove, name, ok=f"{name} removed.", back="secrets", kind="secret"
        )

    async def notify_test(self, c: Context, w: Writer) -> None:
        if self.engine.notifier is None:
            SSE(w).patch_signals({"_toast": "Notifications are off while the engine is off."})
            return
        await self.engine.notifier.send("test", "Bench", "Notifications work.")
        SSE(w).patch_signals({"_toast": "Sent. Look at the top right of your screen."})

    async def say_hello(self, c: Context, w: Writer) -> None:
        settings = self.ws.settings()
        await self.db.write(
            db_.say,
            settings.lead,
            "Hello! In three lines: what can you do for me, and what should I set up first?",
            settings.lead,
        )
        self.engine.wake()
        SSE(w).navigate(CHAT.href())

    @property
    def avatars(self) -> Avatars:
        assert self.chrome.avatars is not None
        return self.chrome.avatars

    async def avatar(self, c: Context, w: Writer) -> None:
        """Set one part (hat, colour, eyes) of an agent's avatar or reset it; repaint its card."""
        name = c.match.params["name"]
        try:
            agent = self.ws.settings().agents.get(name)
        except WorkspaceError:
            agent = None
        if agent is None:
            SSE(w).patch_signals({"_toast": "No such agent."})
            return
        s = await read_signals(c.req)
        action = str(s.get("action", ""))
        if action == "reset":
            await asyncio.to_thread(self.avatars.reset, name)
        elif action == "set":
            await asyncio.to_thread(
                self.avatars.set_part, name, str(s.get("part", "")), str(s.get("value", ""))
            )
        used = budget.usage_by_agent(self.db, budget.day_start_utc()).get(name)
        SSE(w).patch_elements(render_agent_card(agent, self.avatars, True, used))

    def conn_view(self) -> HtmlElement:
        c = self.connections
        return render_connections(c.ordered(), c.refreshing, c.last, c.jobs)

    def releases(self) -> HtmlElement:
        try:
            source = self.ws.settings().self_.source
        except WorkspaceError:
            source = None
        return render_releases(
            self.engine.release, self.supervised, source, db_.list_upgrades(self.db)
        )

    def checklist(self, settings: Settings | None) -> list[Step]:
        return start_steps(self.ws, self.db, self.connections, settings)

    async def show(self, c: Context, w: Writer) -> None:
        try:
            first = self.ws.settings()
        except WorkspaceError:
            first = None
        steps = self.checklist(first)
        default = "start" if any(not x.done and x.needed for x in steps) else "connections"
        tab = c.req.query.get("tab", default)
        tab = tab if tab in dict(TABS) else default
        try:
            settings, error = self.ws.settings(), ""
        except WorkspaceError as e:
            settings, error = None, str(e)
        if tab == "start":
            body: HtmlElement | None = render_start(steps, settings)
        elif tab == "connections":
            body = h.Div(self.conn_view(), render_add_mcp(settings))
        elif tab == "accounts":
            await self.accounts.check_gh()
            body = render_accounts(self.accounts.all(), settings, self.accounts.devices)
        elif tab == "secrets":
            body = render_secrets(vault.load(self.ws), db_.secret_uses(self.db), settings)
        elif tab == "bench":
            body = self.releases()
        elif tab == "cli":
            body = render_cli(str(self.ws.toml))
        elif tab == "activity":
            f = Filter.of(c)
            names = sorted(settings.agents) if settings else []
            body = render_activity(f.rows(self.db), f, names, self.chrome)
        elif settings is None:
            body = h.P({"class": "callout bad"}, icon("alert"), error)
        elif tab == "agents":
            used = budget.usage_by_agent(self.db, budget.day_start_utc())
            body = h.Div(
                render_agents(settings, self.avatars, used),
                render_workers(settings),
                render_add_agent(settings),
                render_addons(settings),
            )
        else:
            body = h.P({"class": "empty"}, "No such tab.")
        w.html(
            self.chrome.shell(
                "settings",
                "Settings",
                head(
                    "Settings",
                    "",
                    h.A(
                        {"class": "btn ghost", "href": SETUP.href(query={"tab": "activity"})},
                        icon("activity"),
                        "Activity",
                    ),
                ),
                h.Div({"class": "callout bad"}, icon("alert"), error)
                if error and tab != "agents"
                else None,
                h.Nav(
                    {"class": "tabs", "aria-label": "Settings"},
                    *[
                        h.A(
                            classes({"active": k == tab}),
                            {"href": SETUP.href(query={"tab": k})},
                            label,
                        )
                        for k, label in TABS
                    ],
                ),
                body,
            )
        )

    async def connections_live(self, c: Context, w: Writer) -> None:
        sse = SSE(w)
        async with self.relay.subscribe("connections", latest=True) as news:
            sse.patch_elements(self.conn_view())
            async for _ in c.alive(news):
                sse.patch_elements(self.conn_view())

    async def refresh(self, c: Context, w: Writer) -> None:
        c.app.create_task(self.connections.refresh())
        SSE(w).patch_signals({"_toast": "Checking…"})

    async def test(self, c: Context, w: Writer) -> None:
        key = str((await read_signals(c.req)).get("conn", ""))
        if key not in self.connections.items:
            SSE(w).patch_signals({"_toast": "Not found."})
            return
        c.app.create_task(self.connections.test(key))
        SSE(w).patch_signals({"_toast": "Testing…"})

    async def live(self, c: Context, w: Writer) -> None:
        sse = SSE(w)
        async with self.db.watch(BOARD_CHANGES) as changes:
            async for _ in c.alive(changes):
                sse.patch_elements(self.releases())

    async def rollback(self, c: Context, w: Writer) -> None:
        if not self.supervised:
            SSE(w).patch_signals({"_toast": "Supervisor is off: start with `bench serve`."})
            return
        await self.engine.request_rollback()
        SSE(w).patch_signals({"_toast": "Rolling back…"})


# Connections ---------------------------------------------------------------------------

GROUP_NOTES = {
    "Providers": "Agent apps that do the work",
    "MCP servers": "Extra tools for agents",
    "Tools": "Programs the agents run, dictation, notifications",
    "Sources": "Where work comes from",
}


def render_connections(
    items: list[Connection], refreshing: bool, last: str, jobs: dict[str, Job] | None = None
) -> HtmlElement:
    groups: dict[str, list[Connection]] = {}
    for item in items:
        groups.setdefault(item.group, []).append(item)
    matters = [i for i in items if i.used_by or i.group == "Sources" or i.key == "tool:dictation"]
    bad = sum(1 for i in matters if i.status == "error")
    warn = sum(1 for i in matters if i.status == "warn")
    ok = sum(1 for i in items if i.status == "ok")
    return h.Section(
        {"id": "connections"},
        data.init(at.get(CONNECTIONS_LIVE.href())),
        data.signals({"conn": ""}, if_missing=True),
        h.Div(
            {"class": "section-head"},
            h.Div(
                {"class": "chips"},
                badge("conn-checking") if refreshing else None,
                h.Span({"class": "badge s-ok"}, h.Span({"aria-hidden": "true"}, "✓"), str(ok))
                if last
                else badge("conn-unknown"),
                h.Span({"class": "badge s-warn"}, h.Span({"aria-hidden": "true"}, "!"), str(warn))
                if warn
                else None,
                h.Span({"class": "badge s-bad"}, h.Span({"aria-hidden": "true"}, "✕"), str(bad))
                if bad
                else None,
                h.Span(
                    {"class": "muted small"},
                    f"checked {when(last, local=True)}" if last else "not checked yet",
                ),
            ),
            h.Button(
                {"class": "btn ghost"},
                data.on("click", at.post(CONNECTIONS_REFRESH.href())),
                *busy("_bcheck"),
                icon("refresh"),
                "Check now",
            ),
        ),
        *[render_group(g, groups.get(g, []), jobs or {}) for g in GROUP_ORDER if items],
        None if items else h.P({"class": "empty"}, "The first check runs at start."),
    )


# Providers and MCP servers first; the plain tools (make, npm, python3…) fold away.
GROUP_ORDER = ("Providers", "MCP servers", "Sources", "Tools")


def render_group(group: str, rows: list[Connection], jobs: dict[str, Job]) -> HtmlElement | None:
    if not rows and group != "MCP servers":
        return None
    title = h.H2(group, h.Span({"class": "muted small"}, GROUP_NOTES.get(group, "")))
    listing = (
        h.Ul({"class": "rows"}, *[render_conn(c, jobs) for c in rows])
        if rows
        else h.P({"class": "empty"}, "No MCP servers yet. Add one below, or in a CLI's own config.")
    )
    if group != "Tools":
        return h.Div({"class": "conn-group"}, title, listing)
    bad = sum(1 for c in rows if c.status in ("error", "warn") and c.used_by)
    return h.Details(
        {"class": "conn-group tools-group", "id": "tools-group"},
        data.preserve_attr("open"),
        {"open": True} if bad else {},
        h.Summary(
            h.Span({"class": "h2"}, group),
            h.Span({"class": "muted small"}, f"{len(rows)} · {GROUP_NOTES['Tools']}"),
            h.Span({"class": "badge s-warn"}, h.Span({"aria-hidden": "true"}, "!"), str(bad))
            if bad
            else None,
        ),
        listing,
    )


def _path_form(c: Connection) -> HtmlElement:
    key = f"path_{c.provider}"
    return h.Details(
        {"class": "popover"},
        data.preserve_attr("open"),
        h.Summary({"class": "btn small ghost"}, icon("note"), "Set path"),
        h.Form(
            {"class": "card-form"},
            data.signals({key: ""}, if_missing=True),
            data.on("submit", at.post(PROVIDER_PATH.href(c.provider)), prevent=True),
            *busy(f"_bpath_{c.provider}"),
            h.Label(
                f"The full path of the {c.transport or c.provider} CLI",
                h.Input({"placeholder": "~/.copilot-bin/bin/copilot"}, data.bind(key)),
            ),
            h.Button({"type": "submit", "class": "btn primary"}, "Save and check"),
        ),
    )


def _kind_of(c: Connection) -> str:
    """The agent CLI a provider row is about, when Bench can connect it."""
    if c.key.startswith("connect:"):
        return c.key.split(":", 1)[1]
    return c.transport if c.group == "Providers" and c.transport in CATALOG else ""


def render_confirm(job: Job) -> HtmlElement:
    """A missing CLI: the exact installer line, and nothing runs before your yes."""
    return h.Div(
        {"class": "card connect-job"},
        h.P(badge("conn-off"), " ", job.detail),
        h.Pre({"class": "log"}, job.install),
        h.Div(
            {"class": "row-actions"},
            h.Button(
                {"type": "button", "class": "btn small primary"},
                data.on(
                    "click", at.post(CONNECT.href(job.kind), payload=literal({"confirm": True}))
                ),
                *busy(f"_binstall_{job.kind}"),
                icon("play"),
                "Run the installer",
            ),
            h.Button(
                {"type": "button", "class": "btn small ghost"},
                data.on(
                    "click", at.post(CONNECT.href(job.kind), payload=literal({"cancel": True}))
                ),
                "Cancel",
            ),
        ),
    )


def render_job(job: Job) -> HtmlElement:
    """A connect as it runs: the step, the sign-in link and code, the last lines."""
    if job.step == "confirm":
        return render_confirm(job)
    state = {"done": "conn-ok", "failed": "conn-error"}.get(job.step, "conn-checking")
    return h.Div(
        {"class": "card connect-job"},
        h.P(badge(state), " ", h.Strong(job.step.capitalize()), " ", job.detail),
        h.P(
            "Code: ",
            h.Code({"class": "big-code"}, job.code),
            " ",
            h.A(
                {
                    "class": "btn small primary",
                    "href": job.url,
                    "target": "_blank",
                    "rel": "noopener",
                },
                "Open the sign-in page",
            )
            if job.url
            else None,
        )
        if job.code and job.running
        else h.P(
            h.A(
                {
                    "class": "btn small primary",
                    "href": job.url,
                    "target": "_blank",
                    "rel": "noopener",
                },
                "Open the sign-in page",
            )
        )
        if job.url and job.running
        else None,
        h.Pre({"class": "log"}, "\n".join(list(job.lines)[-6:])) if job.lines else None,
    )


def render_conn(c: Connection, jobs: dict[str, Job] | None = None) -> HtmlElement:
    if c.group == "MCP servers":
        return render_mcp_conn(c, jobs or {})
    tags = [x for x in (c.provider, c.transport) if x and x != c.name]
    testable = (c.group == "MCP servers" and c.spec and not c.spec.get("builtin")) or (
        c.group == "Providers" and c.provider and c.status != "checking"
    )
    kind = _kind_of(c)
    job = (jobs or {}).get(kind) if kind else None
    can_connect = (
        kind
        and not (job and (job.running or job.step == "confirm"))
        and c.status in ("error", "off", "unknown")
    )
    # Connect is yellow only when an agent needs this CLI and it is broken.
    urgent = c.status == "error" and bool(c.used_by)
    return h.Li(
        {"id": f"conn-{c.key}", "class": "status-row"},
        badge(f"conn-{c.status}"),
        h.Div(
            h.Strong(c.name),
            *[h.Span({"class": "tag"}, t) for t in tags],
            h.P({"class": "muted small"}, c.detail),
            h.P({"class": "used"}, icon("tasks"), ", ".join(c.used_by)) if c.used_by else None,
            render_job(job) if job else None,
        ),
        h.Div(
            {"class": "row-actions"},
            h.Button(
                {"class": "btn small primary" if urgent else "btn small"},
                data.on("click", at.post(CONNECT.href(kind))),
                *busy(f"_bconnect_{kind}"),
                icon("plus") if c.key.startswith("connect:") else icon("refresh"),
                "Connect" if c.key.startswith("connect:") else "Sign in",
            )
            if can_connect
            else None,
            _path_form(c)
            if c.group == "Providers" and c.provider and c.status == "error"
            else None,
            h.Button(
                {"class": "btn small ghost"},
                data.on("click", "$conn = " + dumps(c.key), at.post(CONNECTION_TEST.href())),
                *busy(f"_btest_{c.key.replace(':', '_')}"),
                icon("play"),
                "Test",
            )
            if testable
            else None,
        ),
    )


def render_mcp_conn(c: Connection, jobs: dict[str, Job]) -> HtmlElement:
    """An MCP server: its state, how it signs in, who uses it, Sign in / Sign out / Test."""
    tags = [x for x in (c.provider, c.transport) if x and x != c.name]
    job = jobs.get(f"mcp-login:{c.key}")
    return h.Li(
        {"id": f"conn-{c.key}", "class": "status-row"},
        badge(f"conn-{c.status}"),
        h.Div(
            h.Strong(c.name),
            *[h.Span({"class": "tag"}, t) for t in tags],
            h.P({"class": "muted small"}, c.detail),
            mcp_state(c),
            h.P({"class": "used"}, icon("tasks"), "Used by ", ", ".join(c.used_by))
            if c.used_by
            else None,
            render_job(job) if job else None,
        ),
        h.Div({"class": "row-actions"}, *mcp_actions(c)),
    )


# Agents and projects --------------------------------------------------------------------


EYE_NAMES = {"capsule": "Capsule", "pupil": "Pupils"}


def render_agents(
    s: Settings, avatars: Avatars, used: dict[str, Usage] | None = None
) -> HtmlElement:
    """The agents, the lead first: the same order as in Chat."""
    agents = sorted(
        (a for a in s.agents.values() if not a.worker), key=lambda a: (not a.lead, a.name)
    )
    used = used or {}
    total = Usage(
        sum(u.runs for u in used.values()),
        sum(u.cost for u in used.values()),
        sum(u.tokens for u in used.values()),
    )
    return h.Div(
        h.P(
            {"class": "usage muted small"},
            f"All agents today: {total.words()}",
            f" · limit {s.daily.words()}" if s.daily.any else " · no daily limit for all agents",
        ),
        h.Div(
            {"class": "agent-grid"},
            data.on("mousemove", "app.eyes.follow(evt)", window=True, throttle="40ms"),
            *[render_agent_card(a, avatars, used=used.get(a.name)) for a in agents],
        ),
    )


def render_workers(s: Settings) -> HtmlElement:
    """Workers are not agents you keep: each is a fresh coding agent for one task."""
    w = s.agents.get(WORKER)
    if w is None or not w.worker:
        return h.Div()
    return h.P(
        {"class": "muted small workers-line"},
        icon("tasks"),
        f"Any agent can also start new workers: a fresh coding agent for one task, in its own "
        f"branch ({w.provider}{' · ' + w.model if w.model else ''}, up to {w.parallel} at "
        "once; [worker] in bench.toml). And it can hand a task to a person: you pass it on.",
    )


def render_project_line(a: Agent) -> HtmlElement | None:
    """An agent with its own folder: its name for the work, its repos and its brief."""
    p = a.project
    if p is None:
        return None
    return h.P(
        {"class": "project-line small"},
        icon("folder"),
        h.Strong(p.name),
        *[h.Span({"class": "repo"}, "✓ " if r.is_dir() else "✕ ", h.Code(r.name)) for r in p.repos],
        h.Span({"class": "muted"}, ", ".join(f"{k}: {v}" for k, v in p.fields.items() if v)),
        h.A({"href": MEMORY.href(query={"path": f"{p.folder_name}/PROJECT.md"})}, "Brief"),
    )


def _pick(post: str, part: str, value: str, on: bool, label: str, mark: HtmlElement) -> HtmlElement:
    return h.Button(
        {
            "class": "pick on" if on else "pick",
            "aria-label": label,
            "title": label,
            "aria-pressed": "true" if on else "false",
        },
        data.on(
            "click", at.post(post, payload=literal({"action": "set", "part": part, "value": value}))
        ),
        mark,
    )


def render_usage(a: Agent, used: Usage | None) -> HtmlElement:
    """Today's runs (and cost and tokens, when the CLI reports them) against its limit."""
    used = used or Usage()
    paused = bool(budget.over(used, a.daily)) if a.daily.any else False
    return h.P(
        {"class": "usage muted small"},
        badge("paused") if paused else None,
        f"Today: {used.words()}",
        f" · limit {a.daily.words()}" if a.daily.any else " · no daily limit",
    )


def render_agent_card(
    a: Agent, avatars: Avatars, open_editor: bool = False, used: Usage | None = None
) -> HtmlElement:
    look = avatars.look(a.name)
    custom = look != avatars.default(a.name)
    post = AVATAR.href(a.name)
    return h.Article(
        {"id": f"agent-{a.name}", "class": "card agent-card"},
        h.Div(
            {"class": "agent-top"},
            h.Div(
                {"class": "agent-hero"},
                avatars.draw(a.name, "idle", AV.hero, label=True, track=True),
            ),
            h.Div(
                h.H3(
                    a.name,
                    h.Span({"class": "tag"}, "you talk to it") if a.lead else None,
                ),
                h.P({"class": "muted small"}, a.description or "—"),
                render_project_line(a),
                h.Div(
                    {"class": "chips"},
                    h.Span({"class": "chip"}, a.provider + (f" · {a.model}" if a.model else "")),
                    h.Span({"class": "chip", "title": "Tasks at the same time"}, f"×{a.parallel}"),
                    h.Span({"class": "chip"}, REPO_MODE.get(a.repo, a.repo)),
                    h.Span({"class": "chip"}, "✓ edits" if a.write else "read only"),
                ),
                render_usage(a, used),
            ),
        ),
        h.Div(
            {"class": "state-strip", "aria-label": "How it looks in each state"},
            *[
                h.Span({"class": "state-cell"}, avatars.draw(a.name, st, AV.md), h.Span(st))
                for st in STATES
            ],
        ),
        h.Details(
            {"class": "look-editor", "open": open_editor},
            h.Summary(icon("dice"), "Change hat and colour"),
            h.P({"class": "eyebrow"}, "Hat"),
            h.Div(
                {"class": "hat-grid"},
                *[
                    _pick(
                        post,
                        "hat",
                        hat,
                        hat == look.hat,
                        label,
                        draw(replace(look, hat=hat), "idle", AV.lg),
                    )
                    for hat, label in HATS.items()
                ],
            ),
            h.P({"class": "eyebrow"}, "Eyes"),
            h.Div(
                {"class": "eye-row"},
                *[
                    _pick(
                        post,
                        "eyes",
                        e,
                        e == look.eyes,
                        EYE_NAMES[e],
                        draw(replace(look, eyes=e), "idle", AV.lg),
                    )
                    for e in EYES
                ],
            ),
            h.P({"class": "eyebrow"}, "Colour"),
            h.Div(
                {"class": "swatches", "role": "group", "aria-label": "Colour"},
                *[
                    h.Button(
                        {
                            "class": "swatch on" if name == look.color else "swatch",
                            "style": f"background: {hexv}",
                            "aria-label": name,
                            "title": name,
                            "aria-pressed": "true" if name == look.color else "false",
                        },
                        data.on(
                            "click",
                            at.post(
                                post,
                                payload=literal({"action": "set", "part": "color", "value": name}),
                            ),
                        ),
                    )
                    for name, hexv in PALETTE.items()
                ],
            ),
            h.Div(
                {"class": "av-controls"},
                h.Button(
                    {"class": "btn small ghost"},
                    data.on("click", at.post(post, payload=literal({"action": "reset"}))),
                    icon("refresh"),
                    "Reset",
                )
                if custom
                else None,
                h.A(
                    {
                        "class": "btn small ghost",
                        "href": MEMORY.href(query={"path": f"agents/{a.name}.md"}),
                    },
                    icon("file"),
                    "Role",
                ),
            ),
        ),
    )


def render_add_agent(s: Settings) -> HtmlElement:
    """One form for every agent. With its own folder it works like a Claude project: it keeps
    up with one piece of work and hands the tasks out."""
    return h.Details(
        {"class": "add-box", "open": len(s.agents) <= 5},
        data.preserve_attr("open"),
        h.Summary({"class": "btn primary"}, icon("plus"), "Add an agent"),
        h.Form(
            {"class": "card card-form"},
            data.signals(
                {
                    "a_name": "",
                    "a_title": "",
                    "a_desc": "",
                    "a_provider": s.agents[s.lead].provider,
                    "a_repos": "",
                    "a_folder": True,
                    "a_shell": "ls cat grep git",
                    "a_write": True,
                    "a_role": "",
                }
            ),
            data.on("submit", at.post(AGENT_ADD.href()), prevent=True),
            *busy("_bagent"),
            h.Div(
                {"class": "fields"},
                h.Label(
                    "Name",
                    h.Input({"placeholder": "acme-bi", "required": True}, data.bind("a_name")),
                ),
                h.Label(
                    "What it looks after",
                    h.Input({"placeholder": "ACME analytics"}, data.bind("a_title")),
                ),
                h.Label(
                    "Provider",
                    h.Select(
                        data.bind("a_provider"), *[h.Option({"value": p}, p) for p in s.providers]
                    ),
                ),
            ),
            h.Label(
                "What it is responsible for (one line; optional)",
                h.Input(
                    {"placeholder": "The ACME migration: Databricks pipelines and the BI repo."},
                    data.bind("a_desc"),
                ),
            ),
            h.Label(
                "Repos (one folder per line; optional)",
                h.Textarea(
                    {"rows": 2, "placeholder": "~/work/acme-analytics"}, data.bind("a_repos")
                ),
            ),
            h.Label(
                {"class": "check"},
                h.Input({"type": "checkbox"}, data.bind("a_folder")),
                "Its own folder: brief, decisions, risks, notes. It keeps up with this work and "
                "hands the tasks out (to new workers, other agents or people).",
            ),
            h.Details(
                h.Summary({"class": "muted small"}, "More: commands, edits, role"),
                h.Label(
                    "Commands it may run (besides bench)",
                    h.Input({"placeholder": "ls cat grep git gh"}, data.bind("a_shell")),
                ),
                h.Label(
                    {"class": "check"},
                    h.Input({"type": "checkbox"}, data.bind("a_write")),
                    "It may edit files",
                ),
                h.Label(
                    "Its role (optional; becomes agents/<name>.md)",
                    h.Textarea(
                        {"rows": 4, "placeholder": "You review… You never push…"},
                        data.bind("a_role"),
                    ),
                ),
            ),
            h.Button({"type": "submit", "class": "btn primary"}, "Add agent"),
        ),
    )


def render_addons(s: Settings) -> HtmlElement:
    rows = [a for a in configure.addons() if a.name not in s.agents]
    if not rows:
        return h.Div()
    return h.Section(
        {"class": "addons"},
        h.H2("Add-ons"),
        h.P(
            {"class": "muted small"},
            "Ready-made agents. Each uses the lead's provider; change it later in bench.toml.",
        ),
        h.Ul(
            {"class": "rows"},
            *[
                h.Li(
                    {"class": "split-row"},
                    h.Div(h.Strong(a.name), h.P({"class": "muted small"}, a.pitch)),
                    h.Button(
                        {"type": "button", "class": "btn small"},
                        data.on("click", at.post(ADDON_ADD.href(a.name))),
                        *busy(f"_baddon_{a.name}"),
                        icon("plus"),
                        "Add",
                    ),
                )
                for a in rows
            ],
        ),
    )


# Bench itself ---------------------------------------------------------------------------


def render_releases(
    release: str, supervised: bool, source: Path | None, upgrades: list[Upgrade]
) -> HtmlElement:
    version = release[:8] if len(release) == 40 else release
    return h.Section(
        {"id": "releases"},
        data.init(at.get(SETUP_LIVE.href())),
        h.Div(
            {"class": "section-head"},
            h.Div(
                {"class": "chips"},
                h.Span({"class": "chip"}, "Version ", h.Code(version)),
                h.Span(
                    {"class": "badge s-ok" if supervised else "badge s-muted"},
                    "✓ Supervisor" if supervised else "○ Supervisor off",
                ),
                h.Span(
                    {"class": "badge s-ok" if source else "badge s-muted"},
                    "✓ Self-update" if source else "○ Self-update off",
                ),
            ),
            h.Div(
                {"class": "head-actions"},
                design_link(),
                h.Button(
                    {"class": "btn ghost"},
                    data.on("click", at.post(ROLLBACK.href())),
                    *busy("_brollback"),
                    icon("back"),
                    "Roll back",
                )
                if supervised
                else None,
            ),
        ),
        h.P(
            {"class": "muted small"},
            "Turn on: run ",
            h.Code("bench serve"),
            " and set ",
            h.Code("[self] source"),
            " in bench.toml.",
        )
        if not (supervised and source)
        else None,
        h.H2("Updates"),
        h.Div(
            {"class": "table-box"},
            h.Table(
                {"class": "table"},
                h.Thead(h.Tr(*[h.Th(x) for x in ("", "Commit", "From", "By", "When", "Detail")])),
                h.Tbody(
                    *[
                        h.Tr(
                            h.Td(badge(f"up-{u.status}")),
                            h.Td(h.Code(u.sha[:8])),
                            h.Td(u.ref),
                            h.Td(
                                h.A({"href": TASK.href(u.task_id)}, f"#{u.task_id}")
                                if u.task_id
                                else u.requested_by
                            ),
                            h.Td({"class": "muted"}, when(u.updated)),
                            h.Td(
                                {"class": "muted clip"},
                                u.detail.splitlines()[0][:140] if u.detail else "",
                            ),
                        )
                        for u in upgrades
                    ]
                ),
            ),
        )
        if upgrades
        else h.P({"class": "empty"}, "No updates yet."),
    )


def render_secrets(
    items: list[vault.Secret],
    uses: dict[str, tuple[str, str]] | None = None,
    settings: Settings | None = None,
) -> HtmlElement:
    """API keys and tokens for MCP servers and CLIs. Each run gets them as environment
    variables; a value never shows again. Sign-ins (OAuth) are in Accounts."""
    uses = uses or {}

    def used_by(x: vault.Secret) -> str:
        if settings is None:
            return ", ".join(x.agents) or "every agent"
        names = x.users(settings)
        return ", ".join(names) or "no agent"

    return h.Section(
        h.P(
            {"class": "muted small"},
            "Keys and tokens your agents' tools read from the environment: an MCP server's "
            "API key, GH_TOKEN, DATABRICKS_TOKEN. They stay on this machine in the OS keychain, "
            "out of the agents' reach, and never go in a prompt. A sign-in is in Accounts.",
        ),
        h.Ul(
            {"class": "rows"},
            *[
                h.Li(
                    {"class": "status-row"},
                    h.Code(x.name),
                    h.Span(
                        {"class": "muted small"},
                        f"used by {used_by(x)}",
                        f" · set {x.updated}" if x.updated else "",
                        f" · last used {when(uses[x.name][1])} by {uses[x.name][0]}"
                        if x.name in uses
                        else " · not used yet",
                    ),
                    h.Button(
                        {"class": "btn small ghost", "aria-label": f"Remove {x.name}"},
                        data.on("click", at.post(SECRET_DELETE.href(x.name))),
                        "Remove",
                    ),
                )
                for x in items
            ],
        )
        if items
        else h.P({"class": "empty"}, "No secrets yet."),
        h.Form(
            {"class": "card card-form"},
            data.signals({"s_name": "", "s_value": "", "s_agents": ""}),
            data.on("submit", at.post(SECRET_PUT.href()), prevent=True),
            *busy("_bsecret"),
            h.Div(
                {"class": "fields"},
                h.Label(
                    "Name",
                    h.Input(
                        {"placeholder": "GH_TOKEN", "required": True, "autocomplete": "off"},
                        data.bind("s_name"),
                    ),
                ),
                h.Label(
                    "Value",
                    h.Input(
                        {"type": "password", "required": True, "autocomplete": "new-password"},
                        data.bind("s_value"),
                    ),
                ),
                h.Label(
                    "Only for (optional)",
                    h.Input({"placeholder": "github worker"}, data.bind("s_agents")),
                ),
            ),
            h.Button({"type": "submit", "class": "btn primary"}, icon("plus"), "Save secret"),
        ),
    )


def design_link() -> HtmlElement:
    """The living style page: every token and component, for checking new work."""
    return h.A({"class": "btn small", "href": DESIGN.href()}, icon("image"), "Design system")


def render_cli(toml: str) -> HtmlElement:
    return h.Section(
        h.Div(
            {"class": "section-head"},
            h.P({"class": "muted small"}, "Config: ", h.Code(toml)),
            design_link(),
        ),
        h.Pre(
            {"class": "log"},
            'bench say "what is open on acme?"      talk to the lead\n'
            "bench chat                             chat in the terminal\n"
            'bench task new --agent github "…"      start a task\n'
            'bench fanout --agent researcher "…" "…"  many tasks, one answer\n'
            "bench task ls · bench task show 7      see tasks\n"
            "bench approvals · bench answer 3 yes   answer questions\n"
            'bench timer add --cron "30 8 * * 1-5" "…"   schedule\n'
            "bench connections                      check connections\n"
            "bench status                           overview",
        ),
    )
