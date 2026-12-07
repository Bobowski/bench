"""Accounts in Settings, the "Add MCP server" form, and the page the browser comes back to
after a sign-in (`GET /oauth/callback`).

The callback needs no session cookie (see app/guard.py): its lock is the one-time `state`. It
shows a short page with a link back to Settings; a link on this page is a same-site navigation,
so the browser sends the session cookie again.
"""

import re
from dataclasses import dataclass
from typing import Any

from stario import App, Context, Writer, h
from stario.datastar import at, data
from stario.json import dumps
from stario.markup import HtmlElement

from app.accounts import Account, Accounts
from app.connectors import Connection, account_line
from app.layout import badge, busy, icon, when
from app.oauth import OAuthError
from app.urls import (
    ACCOUNT_AGENTS,
    ACCOUNT_REMOVE,
    ACCOUNT_SIGNIN,
    ACCOUNT_SIGNOUT,
    CONNECTION_TEST,
    MCP_ADD,
    MCP_CLI_LOGIN,
    MCP_SIGNIN,
    OAUTH_CALLBACK,
    SETUP,
)
from app.workspace import Settings

KIND_LABEL = {"mcp": "MCP server", "graph": "Microsoft 365", "github": "GitHub"}
# The CLIs whose own MCP sign-in Bench can drive in a terminal: documented commands only.
CLI_MCP_LOGIN = {"claude": ("mcp", "login"), "cursor": ("mcp", "login")}


def slug(text: str) -> str:
    return re.sub(r"\W", "_", text)


@dataclass(frozen=True, slots=True)
class CallbackPage:
    accounts: Accounts

    def register(self, app: App) -> None:
        app.add(OAUTH_CALLBACK, self.callback)

    async def callback(self, c: Context, w: Writer) -> None:
        params = {
            k: c.req.query.get(k, "") for k in ("code", "state", "error", "error_description")
        }
        if "iss" in c.req.query:
            params["iss"] = c.req.query.get("iss", "")
        try:
            acct = await self.accounts.finish(params)
        except OAuthError as e:
            w.html(callback_page("Sign-in failed", str(e)), status=400)
            return
        who = f" as {acct.who}" if acct.who else ""
        w.html(callback_page(f"Signed in to {acct.name}", f"Bench is signed in{who}."))


def callback_page(title: str, text: str) -> HtmlElement:
    back = SETUP.href(query={"tab": "accounts"})
    return h.HtmlDocument(
        {"lang": "en"},
        h.Head(
            h.Meta({"charset": "utf-8"}),
            h.Meta({"name": "viewport", "content": "width=device-width, initial-scale=1"}),
            h.Meta({"http-equiv": "refresh", "content": f"2;url={back}"}),
            h.Title(title),
        ),
        h.Body(
            {"style": "font: 16px/1.5 system-ui; max-width: 34rem; margin: 15vh auto;"},
            h.H1(title),
            h.P(text),
            h.P(h.A({"href": back}, "Back to Bench")),
        ),
    )


# Settings → Accounts -------------------------------------------------------------------


def account_detail(a: Account) -> str:
    if a.kind == "github" and a.status in ("cli", "signed-out") and a.detail:
        return a.detail
    return account_line(a)[1]


def render_account(
    a: Account, settings: Settings | None, device: dict[str, Any] | None = None
) -> HtmlElement:
    users = a.users(settings) if settings is not None else ()
    who_key = f"who_{slug(a.id)}"
    can_sign_out = a.status == "signed-in"
    # GitHub: Bench has no app of its own; Sign in needs your client id ([accounts.github]).
    can_sign_in = a.kind != "github" or bool(settings and settings.accounts.github_client_id)
    if a.kind == "graph":
        used = "Bench: Teams and mail into the drop folder"
    else:
        used = ", ".join(users) or "no agent yet"
    return h.Li(
        {"id": f"acct-{slug(a.id)}", "class": "status-row"},
        badge(f"acct-{a.status}"),
        h.Div(
            h.Strong(a.name),
            h.Span({"class": "tag"}, KIND_LABEL.get(a.kind, a.kind)),
            h.P({"class": "muted small"}, account_detail(a)),
            h.P({"class": "used"}, icon("tasks"), "Used by ", used),
            h.P(
                {"class": "muted small"},
                f"Last used {when(a.last_used)}" if a.last_used else "",
            )
            if a.last_used
            else None,
            h.P(
                "Code: ",
                h.Code({"class": "big-code"}, str(device.get("code", ""))),
                " ",
                h.A(
                    {
                        "class": "btn small primary",
                        "href": str(device.get("url", "")),
                        "target": "_blank",
                        "rel": "noopener",
                    },
                    "Open the sign-in page",
                ),
            )
            if device
            else None,
        ),
        h.Div(
            {"class": "row-actions"},
            h.Button(
                {"class": "btn small primary" if a.status == "needs-sign-in" else "btn small"},
                data.on("click", f"$acct = {dumps(a.id)}", at.post(ACCOUNT_SIGNIN.href())),
                *busy(f"_bsignin_{a.id}"),
                icon("key"),
                "Sign in",
            )
            if a.status != "open" and not device and can_sign_in
            else None,
            h.Button(
                {"class": "btn small ghost"},
                data.on("click", f"$acct = {dumps(a.id)}", at.post(ACCOUNT_SIGNOUT.href())),
                *busy(f"_bsignout_{a.id}"),
                "Sign out",
            )
            if can_sign_out
            else None,
            h.Details(
                {"class": "popover"},
                data.preserve_attr("open"),
                h.Summary({"class": "btn small ghost"}, icon("people"), "Who"),
                h.Form(
                    {"class": "card-form"},
                    data.signals({who_key: " ".join(a.agents)}, if_missing=True),
                    data.on(
                        "submit",
                        f"$acct = {dumps(a.id)}",
                        at.post(ACCOUNT_AGENTS.href()),
                        prevent=True,
                    ),
                    *busy(f"_bwho_{a.id}"),
                    h.Label(
                        "Only these agents (empty: every agent with it on its list)",
                        h.Input({"placeholder": "github worker"}, data.bind(who_key)),
                    ),
                    h.Button({"type": "submit", "class": "btn primary"}, "Save"),
                ),
            )
            if a.kind in ("mcp", "github")
            else None,
            h.Button(
                {"class": "btn small ghost", "aria-label": f"Remove {a.name}"},
                data.on("click", f"$acct = {dumps(a.id)}", at.post(ACCOUNT_REMOVE.href())),
                icon("trash"),
                "Remove",
            )
            if a.kind == "mcp"
            else None,
        ),
    )


def render_accounts(
    rows: list[Account], settings: Settings | None, devices: dict[str, dict[str, Any]]
) -> HtmlElement:
    return h.Section(
        {"id": "accounts"},
        data.signals({"acct": ""}, if_missing=True),
        h.P(
            {"class": "muted small"},
            "What Bench signs in to for you and your agents. The tokens stay on this machine "
            "in the OS keychain, out of the agents' reach, and never go in a prompt or a log.",
        ),
        h.Ul({"class": "rows"}, *[render_account(a, settings, devices.get(a.id)) for a in rows])
        if rows
        else h.P({"class": "empty"}, "No accounts yet. Add an MCP server below."),
        render_add_mcp(settings),
    )


def render_add_mcp(settings: Settings | None) -> HtmlElement:
    """Name and URL; Bench finds the sign-in, opens it, and puts the server on the agents'
    lists. Works before any agent app is set up."""
    names = " ".join(a.name for a in settings.agents.values() if not a.worker) if settings else ""
    return h.Form(
        {"id": "add-mcp", "class": "card card-form"},
        data.signals(
            {"m_name": "", "m_url": "", "m_client": "", "m_scopes": "", "m_agents": ""},
            if_missing=True,
        ),
        data.on("submit", at.post(MCP_ADD.href()), prevent=True),
        *busy("_bmcpadd"),
        h.H3("Add MCP server"),
        h.Div(
            {"class": "fields"},
            h.Label(
                "Name",
                h.Input(
                    {"placeholder": "linear", "required": True, "autocomplete": "off"},
                    data.bind("m_name"),
                ),
            ),
            h.Label(
                "URL",
                h.Input(
                    {"type": "url", "placeholder": "https://mcp.example.com/mcp", "required": True},
                    data.bind("m_url"),
                ),
            ),
            h.Label(
                "For agents",
                h.Input({"placeholder": names or "lead"}, data.bind("m_agents")),
            ),
        ),
        h.Details(
            h.Summary({"class": "muted small"}, "Client id and scopes (optional)"),
            h.Div(
                {"class": "fields"},
                h.Label(
                    "Client id",
                    h.Input({"autocomplete": "off"}, data.bind("m_client")),
                ),
                h.Label("Scopes", h.Input({"placeholder": "read write"}, data.bind("m_scopes"))),
            ),
        ),
        h.Button({"type": "submit", "class": "btn primary"}, icon("plus"), "Add and sign in"),
    )


# Connections → MCP servers ----------------------------------------------------------------


AUTH_WORD = {
    "signed-in": "acct-signed-in",
    "needs-sign-in": "acct-needs-sign-in",
    "signed-out": "acct-signed-out",
    "open": "acct-open",
    "api-key": "acct-api-key",
    "cli": "acct-cli",
}


def mcp_state(c: Connection) -> HtmlElement | None:
    """The sign-in state of an MCP server row: Bench's account, an API key, the CLI's own."""
    word = AUTH_WORD.get(c.auth)
    if word is None:
        return None
    note = {
        "api-key": "API key in the CLI's config",
        "cli": "Managed by the CLI",
    }.get(c.auth, "")
    return h.P(
        {"class": "small"}, badge(word), " ", h.Span({"class": "muted"}, note) if note else None
    )


def mcp_actions(c: Connection) -> list[HtmlElement | None]:
    """Sign in, Sign out and Test for an MCP server row. A server that answers 401 always
    gets Sign in: Bench's own, and the CLI's own when that CLI documents one."""
    key = dumps(c.key)
    url = str(c.spec.get("url", "")) if c.spec else ""
    out: list[HtmlElement | None] = []
    if c.account:
        acct = dumps(c.account)
        if c.auth != "signed-in" and c.auth != "open":
            out.append(
                h.Button(
                    {"class": "btn small primary" if c.used_by else "btn small"},
                    data.on("click", f"$acct = {acct}", at.post(ACCOUNT_SIGNIN.href())),
                    *busy(f"_bsignin_{c.key}"),
                    icon("key"),
                    "Sign in",
                )
            )
        elif c.auth == "signed-in":
            out.append(
                h.Button(
                    {"class": "btn small ghost"},
                    data.on("click", f"$acct = {acct}", at.post(ACCOUNT_SIGNOUT.href())),
                    *busy(f"_bsignout_{c.key}"),
                    "Sign out",
                )
            )
    elif url and c.auth in ("needs-sign-in", "cli", ""):
        out.append(
            h.Button(
                {
                    "class": "btn small primary"
                    if c.auth == "needs-sign-in" and c.used_by
                    else "btn small"
                },
                data.on("click", f"$conn = {key}", at.post(MCP_SIGNIN.href())),
                *busy(f"_bmcpsign_{c.key}"),
                icon("key"),
                "Sign in",
            )
        )
    if not c.account and c.auth in ("needs-sign-in", "cli"):
        if c.provider in CLI_MCP_LOGIN:
            out.append(
                h.Button(
                    {"class": "btn small ghost", "title": f"{c.provider} mcp login {c.name}"},
                    data.on("click", f"$conn = {key}", at.post(MCP_CLI_LOGIN.href())),
                    *busy(f"_bclilogin_{c.key}"),
                    "Sign in in the CLI",
                )
            )
        elif c.auth == "needs-sign-in":
            out.append(h.Span({"class": "muted small"}, "or sign in inside the CLI"))
    if c.spec and not c.spec.get("builtin"):
        out.append(
            h.Button(
                {"class": "btn small ghost"},
                data.on("click", f"$conn = {key}", at.post(CONNECTION_TEST.href())),
                *busy(f"_btest_{c.key.replace(':', '_')}"),
                icon("play"),
                "Test",
            )
        )
    return out
