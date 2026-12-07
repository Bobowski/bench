"""Accounts: what Bench signed in to for you and your agents.

Three kinds:

- `mcp`: a remote MCP server (OAuth per the MCP authorization spec, `app/oauth.py`). Its id is
  `mcp:<server name>`; the name is the one the agents' `mcp` lists use.
- `graph`: Microsoft 365, for the Graph source (`app/graph.py`). Authorization code with PKCE in
  the browser; `bench graph login` keeps the device code flow.
- `github`: the `gh` CLI's sign-in (status only), or Bench's own device-flow sign-in when you
  set `[accounts.github] client_id` (your own GitHub OAuth app: Bench has none).

What the pages show is a row in the `accounts` table. The tokens and the client registration
are one JSON value in the private store (`app/keys.py`), `account.<id>`: never in the workspace,
never in a prompt, never in a log.

Who may use an account: an MCP account goes to the agents that have the server on their `mcp`
list; its `agents` list narrows that (empty: all of them). A token that expires within five
minutes is refreshed before a run (one refresh at a time per account); a refresh that the server
refuses (`invalid_grant`) marks the account "needs sign-in".
"""

import asyncio
import base64
import contextlib
import re
import time
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, cast

from litewriter import LiteWriter, Tx
from stario import App, Relay
from stario.json import dumps, loads

from app import audit, oauth
from app.mcpaccess import McpGrant
from app.oauth import AuthServer, OAuthError, Pending, Registration, Token
from app.workspace import Agent, Settings, Workspace, WorkspaceError

KINDS = ("mcp", "graph", "github")
# signed-in | needs-sign-in | signed-out | open (no sign-in needed) | cli (gh's own sign-in)
STATUSES = ("signed-in", "needs-sign-in", "signed-out", "open", "cli")
SERVER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
REFRESH_BEFORE = 300.0  # seconds: refresh a token that expires sooner than this
CALLBACK = "/oauth/callback"
GITHUB_DEVICE = "https://github.com/login/device/code"
GITHUB_TOKEN = "https://github.com/login/oauth/access_token"
GITHUB_SCOPES = ("repo", "read:org")
MS_LOGIN = "https://login.microsoftonline.com"


@dataclass(frozen=True, slots=True)
class Account:
    id: str
    kind: str
    name: str
    issuer: str = ""
    resource: str = ""
    scopes: tuple[str, ...] = ()
    agents: tuple[str, ...] = ()  # who may use it; empty: every agent with the server on `mcp`
    expires: str = ""  # UTC, "YYYY-MM-DD HH:MM:SS"
    status: str = "signed-out"
    url: str = ""
    who: str = ""
    detail: str = ""
    last_used: str = ""

    def allows(self, agent: Agent) -> bool:
        """May this agent's runs use the account?"""
        if self.kind == "mcp":
            return self.name in agent.mcp and (not self.agents or agent.name in self.agents)
        if self.kind == "github":
            return github_agent(agent) and (not self.agents or agent.name in self.agents)
        return False  # Microsoft 365 is Bench's own (the Graph source), not an agent's

    def users(self, settings: Settings) -> tuple[str, ...]:
        """The agents whose runs get it."""
        return tuple(a.name for a in settings.agents.values() if self.allows(a))


def github_agent(agent: Agent) -> bool:
    """An agent that works on GitHub: `gh` (or `*`) on its shell list, or a GitHub MCP server."""
    return (
        "gh" in agent.shell or "*" in agent.shell or any("github" in m.lower() for m in agent.mcp)
    )


def mcp_id(name: str) -> str:
    return f"mcp:{name}"


def resolve(name: str) -> str:
    """An account id from what you type: `graph`, `github`, `mcp:linear` or `linear`."""
    name = name.strip()
    if name in ("graph", "github", "microsoft", "m365"):
        return "graph" if name in ("graph", "microsoft", "m365") else "github"
    return name if name.startswith("mcp:") else mcp_id(name)


def _key(account_id: str) -> str:
    return "account." + re.sub(r"[^\w.-]", "_", account_id)


def stamp(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%d %H:%M:%S") if epoch else ""


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")


# The private store -------------------------------------------------------------------


def load_secret(ws: Workspace, account_id: str) -> dict[str, Any]:
    raw = ws.keys.get(_key(account_id))
    if not raw:
        return {}
    try:
        value = loads(raw)
    except ValueError:
        return {}
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def save_secret(ws: Workspace, account_id: str, value: dict[str, Any]) -> None:
    ws.keys.put(_key(account_id), dumps(value))


def drop_secret(ws: Workspace, account_id: str) -> None:
    ws.keys.delete(_key(account_id))


def stored_token(ws: Workspace, account_id: str) -> Token | None:
    t = load_secret(ws, account_id).get("token")
    return Token.from_json(cast(dict[str, Any], t)) if isinstance(t, dict) else None


# Rows --------------------------------------------------------------------------------

_COLUMNS = (
    "id, kind, name, issuer, resource, scopes, agents, expires, status, url, who, detail, last_used"
)


def _row(r: tuple[Any, ...]) -> Account:
    agents = loads(r[6] or "[]")
    return Account(
        id=r[0],
        kind=r[1],
        name=r[2],
        issuer=r[3],
        resource=r[4],
        scopes=tuple(str(r[5]).split()),
        agents=tuple(
            str(x) for x in cast(list[object], agents if isinstance(agents, list) else [])
        ),
        expires=r[7],
        status=r[8],
        url=r[9],
        who=r[10],
        detail=r[11],
        last_used=r[12],
    )


def list_rows(db: LiteWriter | Tx) -> list[Account]:
    rows = db.query(f"SELECT {_COLUMNS} FROM accounts ORDER BY kind, name", tuple)
    return [_row(r) for r in rows]


def get_row(db: LiteWriter | Tx, account_id: str) -> Account | None:
    r = db.one(f"SELECT {_COLUMNS} FROM accounts WHERE id = :i", tuple, i=account_id)
    return _row(r) if r else None


def upsert(tx: Tx, a: Account) -> None:
    tx.execute(
        "INSERT INTO accounts (id, kind, name, issuer, resource, scopes, agents, expires, status,"
        " url, who, detail, last_used, updated) VALUES (:id, :kind, :name, :issuer, :resource,"
        " :scopes, :agents, :expires, :status, :url, :who, :detail, :last_used, datetime('now'))"
        " ON CONFLICT(id) DO UPDATE SET kind = excluded.kind, name = excluded.name,"
        " issuer = excluded.issuer, resource = excluded.resource, scopes = excluded.scopes,"
        " agents = excluded.agents, expires = excluded.expires, status = excluded.status,"
        " url = excluded.url, who = excluded.who, detail = excluded.detail,"
        " last_used = excluded.last_used, updated = datetime('now')",
        id=a.id,
        kind=a.kind,
        name=a.name,
        issuer=a.issuer,
        resource=a.resource,
        scopes=" ".join(a.scopes),
        agents=dumps(list(a.agents)),
        expires=a.expires,
        status=a.status,
        url=a.url,
        who=a.who,
        detail=a.detail,
        last_used=a.last_used,
    )


def set_status(
    tx: Tx, account_id: str, status: str, detail: str = "", expires: str | None = None
) -> None:
    tx.execute(
        "UPDATE accounts SET status = :s, detail = :d, expires = coalesce(:e, expires),"
        " updated = datetime('now') WHERE id = :i",
        s=status,
        d=detail,
        e=expires,
        i=account_id,
    )


def touch(tx: Tx, account_ids: list[str]) -> None:
    for i in account_ids:
        tx.execute("UPDATE accounts SET last_used = datetime('now') WHERE id = :i", i=i)


def delete_row(tx: Tx, account_id: str) -> None:
    tx.execute("DELETE FROM accounts WHERE id = :i", i=account_id)


CHANGES = "SELECT count(*), max(updated) FROM accounts"


def who_of(id_token: str) -> str:
    """The user name in an OpenID id_token, for display only (its signature is not checked:
    nothing trusts it)."""
    try:
        payload = id_token.split(".")[1]
        claims = loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except IndexError, ValueError:
        return ""
    if not isinstance(claims, dict):
        return ""
    c = cast(dict[str, Any], claims)
    return str(c.get("preferred_username") or c.get("email") or c.get("name") or "")


# The service -------------------------------------------------------------------------


@dataclass(slots=True)
class Accounts:
    ws: Workspace
    db: LiteWriter
    base_url: str  # Bench's own address: the redirect URI is on its port
    relay: Relay[str] | None = None
    pending: dict[str, Pending] = field(default_factory=dict)  # by state
    locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    devices: dict[str, dict[str, Any]] = field(default_factory=dict)  # device sign-ins running
    gh_status: tuple[float, str, str] = (0.0, "", "")  # (checked at, status, detail)
    app: App | None = None

    @property
    def redirect_uri(self) -> str:
        return self.base_url.rstrip("/") + CALLBACK

    def start(self, app: App) -> None:
        self.app = app

    def changed(self) -> None:
        if self.relay is not None:
            self.relay.publish("connections", "accounts")

    def _settings(self) -> Settings | None:
        try:
            return self.ws.settings()
        except WorkspaceError:
            return None

    # Reading ------------------------------------------------------------------------

    def all(self) -> list[Account]:
        """Every account: the rows, plus Microsoft 365 and GitHub when they are set up."""
        rows = {a.id: a for a in list_rows(self.db)}
        s = self._settings()
        if "graph" not in rows and (
            (s is not None and s.graph.client_id) or stored_token(self.ws, "graph")
        ):
            token = stored_token(self.ws, "graph")
            rows["graph"] = Account(
                "graph",
                "graph",
                "Microsoft 365",
                status="signed-in" if token else "signed-out",
                expires=stamp(token.expires_at) if token else "",
            )
        elif "graph" in rows:
            has = stored_token(self.ws, "graph") is not None
            g = rows["graph"]
            if has and g.status != "signed-in":
                rows["graph"] = replace(g, status="signed-in", detail="")
            elif not has and g.status == "signed-in":
                rows["graph"] = replace(g, status="signed-out")
        if "github" not in rows:
            checked, status, detail = self.gh_status
            rows["github"] = Account(
                "github",
                "github",
                "GitHub",
                status="cli" if status == "ok" else "signed-out",
                detail=detail,
            )
        order = {k: i for i, k in enumerate(KINDS)}
        return sorted(rows.values(), key=lambda a: (order.get(a.kind, 9), a.name))

    def get(self, account_id: str) -> Account | None:
        return next((a for a in self.all() if a.id == account_id), None)

    def mcp_accounts(self) -> list[Account]:
        return [a for a in list_rows(self.db) if a.kind == "mcp"]

    async def check_gh(self, every: float = 60) -> tuple[str, str]:
        """`gh auth status`, at most once a minute."""
        checked, status, detail = self.gh_status
        if time.time() - checked < every and status:
            return status, detail
        from app.connectors import run

        code, out = await run(["gh", "auth", "status"], 20)
        if code == 127:
            status, detail = "off", "`gh` is not installed"
        elif code != 0:
            status, detail = "warn", "`gh` is not signed in: run `gh auth login`"
        else:
            line = next((ln.strip(" ✓-") for ln in out.splitlines() if "Logged in" in ln), "")
            status, detail = "ok", line[:160] or "signed in through `gh`"
        self.gh_status = (time.time(), status, detail)
        return status, detail

    # Signing in ---------------------------------------------------------------------

    async def add_mcp(
        self,
        name: str,
        url: str,
        client_id: str = "",
        scopes: tuple[str, ...] = (),
        agents: tuple[str, ...] = (),
    ) -> tuple[Account, str]:
        """Discover a server's sign-in, keep it as an account. Returns the account and the URL
        to open in the browser ('' when the server needs no sign-in)."""
        name = name.strip()
        if not SERVER_NAME.match(name):
            raise OAuthError("A server name is letters, digits, '.', '_' and '-' (up to 64).")
        found = await oauth.discover(url.strip())
        await self.db.write(audit.record, "account", mcp_id(name), f"added {url.strip()}"[:300])
        old = get_row(self.db, mcp_id(name))
        keep = agents or (old.agents if old else ())
        if not found.needs_auth:
            acct = Account(
                mcp_id(name),
                "mcp",
                name,
                resource=found.resource,
                agents=keep,
                status="open",
                url=url.strip(),
                detail="no sign-in needed",
            )
            await self.db.write(upsert, acct)
            self.changed()
            return acct, ""
        assert found.server is not None
        acct = Account(
            mcp_id(name),
            "mcp",
            name,
            issuer=found.server.issuer,
            resource=found.resource,
            scopes=scopes or found.scopes,
            agents=keep,
            status=old.status if old and old.status == "signed-in" else "needs-sign-in",
            url=url.strip(),
            who=old.who if old else "",
            expires=old.expires if old else "",
        )
        await self.db.write(upsert, acct)
        self.changed()
        return acct, await self._begin(acct, found.server, client_id)

    async def _begin(self, acct: Account, server: AuthServer, client_id: str = "") -> str:
        s = self._settings()
        conf = s.accounts.mcp.get(acct.name, {}) if s is not None else {}
        secret = load_secret(self.ws, acct.id)
        known = (
            Registration.from_json(cast(dict[str, Any], secret["registration"]))
            if isinstance(secret.get("registration"), dict)
            else None
        )
        reg = await oauth.register(
            server,
            self.redirect_uri,
            client_id or conf.get("client_id", ""),
            metadata_url=s.accounts.client_metadata_url if s is not None else "",
            known=known,
        )
        scopes = acct.scopes or tuple(conf.get("scopes", "").split())
        # The registration and the server are kept now, so a later refresh needs no discovery.
        secret.update(registration=reg.to_json(), server=server.to_json())
        await asyncio.to_thread(save_secret, self.ws, acct.id, secret)
        pending, url = oauth.start(acct.id, server, reg, self.redirect_uri, acct.resource, scopes)
        self._keep(pending)
        return url

    def _keep(self, p: Pending) -> None:
        for state in [k for k, v in self.pending.items() if v.expired()]:
            del self.pending[state]
        self.pending[p.state] = p

    async def sign_in(self, account_id: str) -> dict[str, str]:
        """Start a sign-in. Returns {"url": ...} to open, or for GitHub's device flow
        {"url": ..., "code": ...}."""
        await self.db.write(audit.record, "account", account_id, "sign-in started")
        if account_id == "graph":
            return {"url": await self.start_graph()}
        if account_id == "github":
            return await self.start_github()
        acct = get_row(self.db, account_id)
        if acct is None or acct.kind != "mcp":
            raise OAuthError("no such account")
        found = await oauth.discover(acct.url)
        if not found.needs_auth:
            await self.db.write(set_status, acct.id, "open", "no sign-in needed")
            self.changed()
            return {"url": ""}
        assert found.server is not None
        if acct.issuer and acct.issuer != found.server.issuer:
            # Another authorization server now: the old client id is not good there.
            secret = load_secret(self.ws, acct.id)
            secret.pop("registration", None)
            await asyncio.to_thread(save_secret, self.ws, acct.id, secret)
        acct = replace(
            acct,
            issuer=found.server.issuer,
            resource=found.resource,
            scopes=acct.scopes or found.scopes,
        )
        await self.db.write(upsert, acct)
        return {"url": await self._begin(acct, found.server)}

    async def start_graph(self) -> str:
        s = self._settings()
        if s is None or not s.graph.client_id:
            raise OAuthError("set [sources.graph] client_id in bench.toml first")
        from app.graph import scopes as graph_scopes

        tenant = s.graph.tenant
        base = f"{MS_LOGIN}/{tenant}/oauth2/v2.0"
        server = AuthServer(
            issuer=f"{MS_LOGIN}/{tenant}/v2.0",
            authorization_endpoint=f"{base}/authorize",
            token_endpoint=f"{base}/token",
        )
        reg = Registration(s.graph.client_id, server.issuer, "", "configured")
        wanted = ("openid", "profile", *graph_scopes(s.graph))
        if get_row(self.db, "graph") is None:
            await self.db.write(
                upsert, Account("graph", "graph", "Microsoft 365", issuer=server.issuer)
            )
        # Entra v2 takes scopes, not a `resource` parameter.
        pending, url = oauth.start("graph", server, reg, self.redirect_uri, "", wanted)
        self._keep(pending)
        return url

    async def start_github(self) -> dict[str, str]:
        s = self._settings()
        client_id = s.accounts.github_client_id if s is not None else ""
        if not client_id:
            raise OAuthError(
                "Bench has no GitHub app of its own: sign in with `gh auth login`, or set "
                "[accounts.github] client_id to your own OAuth app (device flow on)"
            )
        start = await oauth.device_start(GITHUB_DEVICE, client_id, GITHUB_SCOPES)
        info = {
            "url": str(start.get("verification_uri", "https://github.com/login/device")),
            "code": str(start.get("user_code", "")),
        }
        self.devices["github"] = {**info, "until": time.time() + int(start.get("expires_in", 900))}
        if get_row(self.db, "github") is None:
            await self.db.write(upsert, Account("github", "github", "GitHub", status="signed-out"))
        poll = self._poll_github(
            client_id, str(start["device_code"]), int(start.get("interval", 5))
        )
        if self.app is not None:
            self.app.create_task(poll)
        else:
            asyncio.get_running_loop().create_task(poll)  # stario: ok - the CLI path, no app
        self.changed()
        return info

    async def _poll_github(self, client_id: str, device_code: str, interval: int) -> None:
        try:
            while time.time() < float(self.devices.get("github", {}).get("until", 0)):
                await asyncio.sleep(interval)  # stario: ok - GitHub sets the pace of a poll
                got = await oauth.device_poll(GITHUB_TOKEN, client_id, device_code)
                if isinstance(got, Token):
                    await asyncio.to_thread(
                        save_secret, self.ws, "github", {"token": got.to_json()}
                    )
                    acct = Account(
                        "github",
                        "github",
                        "GitHub",
                        scopes=tuple(got.scope.replace(",", " ").split()),
                        status="signed-in",
                        issuer="https://github.com",
                        expires=stamp(got.expires_at),
                    )
                    await self.db.write(upsert, acct)
                    return
                if got == "slow_down":
                    interval += 5
                elif got != "authorization_pending":
                    await self.db.write(
                        set_status, "github", "signed-out", f"sign-in failed: {got}"
                    )
                    return
        finally:
            self.devices.pop("github", None)
            self.changed()

    async def finish(self, params: dict[str, str]) -> Account:
        """The browser came back to /oauth/callback. The state must be one Bench made, within
        ten minutes, and it works once."""
        state = params.get("state", "")
        pending = self.pending.pop(state, None) if state else None
        if pending is None or pending.expired():
            raise OAuthError("This sign-in is unknown or too old. Start it again in Settings.")
        try:
            code = oauth.check_callback(pending, params)
            token = await oauth.exchange(pending, code)
        except OAuthError as e:
            await self.db.write(set_status, pending.account, "needs-sign-in", str(e)[:300])
            self.changed()
            raise
        secret = load_secret(self.ws, pending.account)
        secret.update(
            token=token.to_json(),
            registration=pending.registration.to_json(),
            server=pending.server.to_json(),
        )
        await asyncio.to_thread(save_secret, self.ws, pending.account, secret)
        acct = get_row(self.db, pending.account)
        name = acct.name if acct else pending.account
        kind = acct.kind if acct else pending.account.split(":")[0]
        base = acct or Account(pending.account, kind, name)
        done = replace(
            base,
            issuer=pending.server.issuer,
            resource=pending.resource,
            scopes=tuple(token.scope.split()) or pending.scopes,
            status="signed-in",
            expires=stamp(token.expires_at),
            who=who_of(token.id_token) or base.who,
            detail="",
        )
        await self.db.write(upsert, done)
        await self.db.write(audit.record, "account", done.id, "signed in")
        self.changed()
        return done

    # Tokens -------------------------------------------------------------------------

    def _lock(self, account_id: str) -> asyncio.Lock:
        return self.locks.setdefault(account_id, asyncio.Lock())

    async def token(self, account_id: str) -> str | None:
        """A good access token, refreshed first when it expires within five minutes. None:
        not signed in (or the refresh was refused: the account now needs a sign-in)."""
        async with self._lock(account_id):
            secret = load_secret(self.ws, account_id)
            raw = secret.get("token")
            if not isinstance(raw, dict):
                return None
            token = Token.from_json(cast(dict[str, Any], raw))
            if not token.expires_within(REFRESH_BEFORE):
                return token.access_token
            server = secret.get("server")
            reg = secret.get("registration")
            if not isinstance(server, dict) or not isinstance(reg, dict):
                return token.access_token if not token.expires_within(0) else None
            acct = get_row(self.db, account_id)
            try:
                fresh = await oauth.refresh(
                    AuthServer.from_json(cast(dict[str, Any], server)),
                    Registration.from_json(cast(dict[str, Any], reg)),
                    token,
                    acct.resource if acct else "",
                )
            except oauth.InvalidGrant as e:
                secret.pop("token", None)
                await asyncio.to_thread(save_secret, self.ws, account_id, secret)
                await self.db.write(set_status, account_id, "needs-sign-in", str(e)[:300])
                self.changed()
                return None
            except OAuthError as e:
                # The server is down: the old token while it is good, else nothing this time.
                await self.db.write(
                    set_status, account_id, "signed-in", f"refresh failed: {e}"[:300]
                )
                return token.access_token if not token.expires_within(0) else None
            secret["token"] = fresh.to_json()
            await asyncio.to_thread(save_secret, self.ws, account_id, secret)
            await self.db.write(set_status, account_id, "signed-in", "", stamp(fresh.expires_at))
            self.changed()
            return fresh.access_token

    async def grant(self, agent: Agent, server: str) -> McpGrant | None:
        """One server for one agent's run, with a fresh token; None when the agent may not
        use it or Bench does not manage it."""
        acct = get_row(self.db, mcp_id(server))
        if acct is None or not acct.allows(agent) or not acct.url:
            return None
        if acct.status == "open":
            return McpGrant(server, acct.url, "")
        token = await self.token(acct.id)
        return McpGrant(server, acct.url, token) if token else None

    async def grants(self, agent: Agent) -> tuple[McpGrant, ...]:
        """Every Bench-managed MCP server this agent's run gets."""
        found = [g for s in agent.mcp if (g := await self.grant(agent, s)) is not None]
        if found:
            await self.db.write(touch, [mcp_id(g.name) for g in found])
        return tuple(found)

    def managed(self, agent: Agent) -> bool:
        """True when Bench signs in to any of this agent's MCP servers."""
        names = {a.name for a in self.mcp_accounts() if a.url}
        return any(s in names for s in agent.mcp)

    async def github_token(self, agent: Agent) -> str:
        """Bench's own GitHub sign-in (device flow), for an agent that works on GitHub."""
        acct = get_row(self.db, "github")
        if acct is None or acct.status != "signed-in" or not acct.allows(agent):
            return ""
        return await self.token("github") or ""

    def known_tokens(self) -> list[str]:
        """Every token Bench holds for an account, for the redaction of log lines."""
        out: list[str] = []
        for a in self.all():
            t = stored_token(self.ws, a.id)
            if t is not None:
                out += [t.access_token, t.refresh_token]
        return [x for x in out if x]

    # Changing -----------------------------------------------------------------------

    async def sign_out(self, account_id: str) -> bool:
        """Revoke at the server when it has an endpoint for that, then forget the tokens.
        The account stays (Sign in starts again); the client registration is kept."""
        secret = load_secret(self.ws, account_id)
        raw, server, reg = secret.get("token"), secret.get("server"), secret.get("registration")
        revoked = False
        if isinstance(raw, dict) and isinstance(server, dict) and isinstance(reg, dict):
            with contextlib.suppress(OAuthError):
                revoked = await oauth.revoke(
                    AuthServer.from_json(cast(dict[str, Any], server)),
                    Registration.from_json(cast(dict[str, Any], reg)),
                    Token.from_json(cast(dict[str, Any], raw)),
                )
        secret.pop("token", None)
        if account_id in ("graph", "github"):
            await asyncio.to_thread(drop_secret, self.ws, account_id)
        else:
            await asyncio.to_thread(save_secret, self.ws, account_id, secret)
        if get_row(self.db, account_id) is not None:
            await self.db.write(set_status, account_id, "signed-out", "", "")
        await self.db.write(audit.record, "account", account_id, "signed out")
        self.changed()
        return revoked

    async def remove(self, account_id: str) -> None:
        await self.sign_out(account_id)
        await asyncio.to_thread(drop_secret, self.ws, account_id)
        await self.db.write(delete_row, account_id)
        await self.db.write(audit.record, "account", account_id, "removed")
        self.changed()

    async def set_agents(self, account_id: str, agents: tuple[str, ...]) -> None:
        acct = get_row(self.db, account_id)
        if acct is None:
            raise OAuthError("no such account")
        s = self._settings()
        if s is not None and (bad := [a for a in agents if a not in s.agents]):
            raise OAuthError(f"no agent {', '.join(bad)}")
        await self.db.write(upsert, replace(acct, agents=agents))
        await self.db.write(
            audit.record, "account", account_id, "who: " + (", ".join(agents) or "every agent")
        )
        self.changed()
