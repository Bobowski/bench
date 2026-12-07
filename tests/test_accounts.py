"""Accounts and MCP sign-in against a fake authorization server and a fake MCP server, both in
this process (httpx.MockTransport). No test reaches a real server or the real keychain."""

import asyncio
import dataclasses
import json
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from stario.markup import render

from app import accounts as acc
from app import data, mcpaccess, oauth
from app.accounts import Account, Accounts, save_secret, upsert
from app.engine import Engine
from app.mcpaccess import McpGrant, Redactor, claude_config
from app.providers import RunRequest, claude_command, decide
from app.urls import (
    ACCOUNT_SIGNOUT,
    API_ACCOUNT_LOGIN,
    API_ACCOUNTS,
    API_MCP_TOKEN,
    MCP_ADD,
    OAUTH_CALLBACK,
    SETUP,
)
from app.workspace import Workspace
from tests.conftest import FAKE_TOML, sql
from tests.test_api import auth
from tests.test_security import StubApp

ISSUER = "https://auth.example.test"
MCP = "https://mcp.example.test/mcp"
REDIRECT = "http://127.0.0.1:7380/oauth/callback"


class FakeServers:
    """An authorization server and an MCP server that wants its tokens."""

    def __init__(self) -> None:
        self.codes: dict[str, dict[str, str]] = {}
        self.access: set[str] = set()
        self.refresh_tokens: set[str] = set()
        self.registered: list[dict] = []
        self.revoked: list[str] = []
        self.token_calls: list[dict[str, str]] = []
        self.refreshes = 0
        self.expires_in = 3600
        self.refuse_refresh = False
        self.header_names_metadata = True
        self.s256 = True
        self.issuer_in_doc = ISSUER
        self.n = 0

    def _new(self, prefix: str) -> str:
        self.n += 1
        return f"{prefix}-{self.n}-{'x' * 24}"

    def handler(self, request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        if host == "mcp.example.test":
            if path == "/mcp":
                token = request.headers.get("authorization", "").removeprefix("Bearer ")
                if token in self.access:
                    return httpx.Response(
                        200,
                        json={
                            "jsonrpc": "2.0",
                            "id": 1,
                            "result": {"serverInfo": {"name": "files"}},
                        },
                    )
                meta = 'resource_metadata="https://mcp.example.test/.well-known/oauth-protected-resource/mcp", '
                challenge = f'Bearer {meta if self.header_names_metadata else ""}scope="files:read"'
                return httpx.Response(401, headers={"WWW-Authenticate": challenge})
            if path == "/.well-known/oauth-protected-resource/mcp":
                return httpx.Response(
                    200,
                    json={
                        "resource": MCP,
                        "authorization_servers": [ISSUER],
                        "scopes_supported": ["files:read"],
                    },
                )
            return httpx.Response(404)
        if host == "auth.example.test":
            if path == "/.well-known/oauth-authorization-server":
                return httpx.Response(
                    200,
                    json={
                        "issuer": self.issuer_in_doc,
                        "authorization_endpoint": f"{ISSUER}/authorize",
                        "token_endpoint": f"{ISSUER}/token",
                        "registration_endpoint": f"{ISSUER}/register",
                        "revocation_endpoint": f"{ISSUER}/revoke",
                        "code_challenge_methods_supported": ["S256"] if self.s256 else ["plain"],
                        "authorization_response_iss_parameter_supported": True,
                    },
                )
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            if path == "/register":
                body = json.loads(request.content)
                self.registered.append(body)
                return httpx.Response(201, json={"client_id": f"client-{len(self.registered)}"})
            if path == "/token":
                self.token_calls.append(form)
                return self._token(form)
            if path == "/revoke":
                self.revoked.append(form["token"])
                self.access.discard(form["token"])
                self.refresh_tokens.discard(form["token"])
                return httpx.Response(200)
        return httpx.Response(404)

    def _token(self, form: dict[str, str]) -> httpx.Response:
        if form.get("resource") != MCP:
            return httpx.Response(400, json={"error": "invalid_target"})
        if form["grant_type"] == "authorization_code":
            grant = self.codes.pop(form.get("code", ""), None)
            if grant is None or oauth.s256(form.get("code_verifier", "")) != grant["challenge"]:
                return httpx.Response(
                    400, json={"error": "invalid_grant", "error_description": "PKCE"}
                )
            if form.get("redirect_uri") != grant["redirect_uri"]:
                return httpx.Response(400, json={"error": "invalid_grant"})
        elif form["grant_type"] == "refresh_token":
            self.refreshes += 1
            if self.refuse_refresh or form.get("refresh_token") not in self.refresh_tokens:
                return httpx.Response(400, json={"error": "invalid_grant"})
            self.refresh_tokens.discard(form["refresh_token"])
        access, refresh = self._new("at"), self._new("rt")
        self.access.add(access)
        self.refresh_tokens.add(refresh)
        return httpx.Response(
            200,
            json={
                "access_token": access,
                "refresh_token": refresh,
                "expires_in": self.expires_in,
                "token_type": "Bearer",
                "scope": "files:read",
            },
        )

    def authorize(self, url: str, iss: str | None = ISSUER) -> dict[str, str]:
        """The user signs in: the server answers the redirect URI with a code."""
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        assert q["code_challenge_method"] == "S256" and q["resource"] == MCP
        code = self._new("code")
        self.codes[code] = {"challenge": q["code_challenge"], "redirect_uri": q["redirect_uri"]}
        out = {"code": code, "state": q["state"]}
        if iss is not None:
            out["iss"] = iss
        return out


@pytest.fixture
def fake(monkeypatch):
    servers = FakeServers()
    monkeypatch.setattr(oauth, "TRANSPORT", httpx.MockTransport(servers.handler))
    return servers


MCP_TOML = FAKE_TOML.replace(
    'shell = ["bench", "git", "gh"]', 'shell = ["bench", "git", "gh"]\nmcp = ["files"]'
).replace(
    'description = "The one you talk to."', 'description = "The one you talk to."\nmcp = ["files"]'
)


@pytest.fixture
def mcp_home(home):
    (home / "bench.toml").write_text(MCP_TOML)
    return home


def stub() -> Any:
    return StubApp()


def row(db: Any, account_id: str) -> Account:
    found = acc.get_row(db, account_id)
    assert found is not None
    return found


def accounts_of(engine: Engine) -> Accounts:
    return Accounts(engine.ws, engine.db, "http://127.0.0.1:7380")


async def signed_in(fake: FakeServers, a: Accounts, agents: tuple[str, ...] = ()) -> Account:
    _, url = await a.add_mcp("files", MCP, agents=agents)
    return await a.finish(fake.authorize(url))


# Discovery and registration ----------------------------------------------------------


async def test_discovery_follows_the_401_to_the_authorization_server(fake):
    found = await oauth.discover(MCP)
    assert found.needs_auth and found.resource == MCP
    assert found.server is not None and found.server.issuer == ISSUER
    assert found.server.token_endpoint == f"{ISSUER}/token" and found.server.iss_param
    assert found.scopes == ("files:read",)  # the challenge's scope comes first
    # No resource_metadata in the challenge: the well-known URL with the path is tried.
    fake.header_names_metadata = False
    assert (await oauth.discover(MCP)).server is not None
    # A metadata document for another issuer is not used; a server without S256 is refused.
    fake.issuer_in_doc = "https://attacker.example"
    with pytest.raises(oauth.OAuthError, match="issuer"):
        await oauth.discover(MCP)
    fake.issuer_in_doc, fake.s256 = ISSUER, False
    with pytest.raises(oauth.OAuthError, match="S256"):
        await oauth.discover(MCP)


def test_the_well_known_urls_follow_the_spec():
    assert oauth.server_metadata_urls("https://a.test/tenant1") == [
        "https://a.test/.well-known/oauth-authorization-server/tenant1",
        "https://a.test/.well-known/openid-configuration/tenant1",
        "https://a.test/tenant1/.well-known/openid-configuration",
    ]
    assert oauth.resource_metadata_urls("https://a.test/public/mcp") == [
        "https://a.test/.well-known/oauth-protected-resource/public/mcp",
        "https://a.test/.well-known/oauth-protected-resource",
    ]
    assert oauth.canonical("HTTPS://MCP.Example.test/mcp/#x") == "https://mcp.example.test/mcp"
    assert oauth.parse_challenge('Bearer error="x", scope="a b"') == {"error": "x", "scope": "a b"}


async def test_registration_order_configured_metadata_document_then_dynamic(fake):
    server = (await oauth.discover(MCP)).server
    assert server is not None
    reg = await oauth.register(server, REDIRECT, client_id="mine")
    assert reg.client_id == "mine" and reg.how == "configured" and not fake.registered
    cimd = dataclasses.replace(server, cimd=True)
    reg = await oauth.register(cimd, REDIRECT, metadata_url="https://me.example/bench.json")
    assert reg.client_id == "https://me.example/bench.json" and not fake.registered
    reg = await oauth.register(server, REDIRECT)
    body = fake.registered[0]
    assert reg.client_id == "client-1" and reg.issuer == ISSUER
    assert body["application_type"] == "native" and body["redirect_uris"] == [REDIRECT]
    assert body["token_endpoint_auth_method"] == "none"


# Sign-in, callback, store ------------------------------------------------------------


async def test_sign_in_checks_pkce_and_keeps_the_token_in_the_private_store(fake, engine, home):
    a = accounts_of(engine)
    acct, url = await a.add_mcp("files", MCP)
    assert acct.status == "needs-sign-in" and "code_challenge=" in url and "state=" in url
    params = fake.authorize(url)
    # A wrong verifier: the server refuses the code (the fake checks S256 of the verifier).
    pending = a.pending[params["state"]]
    good = pending.verifier
    pending.verifier = "not-the-verifier"
    with pytest.raises(oauth.OAuthError, match="invalid_grant"):
        await a.finish(params)
    assert row(engine.db, "mcp:files").status == "needs-sign-in"
    # Start again: the right verifier.
    _, url = await a.add_mcp("files", MCP)
    params = fake.authorize(url)
    assert a.pending[params["state"]].verifier != good
    done = await a.finish(params)
    assert done.status == "signed-in" and done.scopes == ("files:read",) and done.issuer == ISSUER
    stored = acc.stored_token(engine.ws, "mcp:files")
    assert stored is not None and stored.access_token in fake.access
    # In the private store (a 0600 file outside the workspace; BENCH_KEYRING=0), never in it.
    files = list(engine.ws.keys.folder.glob("account.*"))
    assert files and all(f.stat().st_mode & 0o777 == 0o600 for f in files)
    assert home not in files[0].parents
    for f in home.rglob("*"):
        if f.is_file() and f.suffix not in (".sqlite3",):
            assert stored.access_token not in f.read_text(errors="ignore")
    assert stored.access_token not in json.dumps([r for r in sql(home, "SELECT * FROM accounts")])


async def test_the_callback_needs_the_right_state_once_and_the_right_issuer(fake, engine):
    a = accounts_of(engine)
    _, url = await a.add_mcp("files", MCP)
    params = fake.authorize(url)
    with pytest.raises(oauth.OAuthError, match="unknown"):
        await a.finish({**params, "state": "made-up"})
    # Another issuer: no code goes to the token endpoint.
    with pytest.raises(oauth.OAuthError, match="iss"):
        await a.finish({**params, "iss": "https://attacker.example"})
    assert not fake.token_calls
    # The state worked once (and was used up by the failed try).
    with pytest.raises(oauth.OAuthError, match="unknown"):
        await a.finish(params)
    # The server promised iss: an answer without it is refused.
    _, url = await a.add_mcp("files", MCP)
    with pytest.raises(oauth.OAuthError, match="no iss"):
        await a.finish(fake.authorize(url, iss=None))


async def test_refresh_before_expiry_once_and_invalid_grant_needs_sign_in(fake, engine):
    a = accounts_of(engine)
    fake.expires_in = 60  # inside the five minutes: every use refreshes
    await signed_in(fake, a)
    first = acc.stored_token(engine.ws, "mcp:files")
    assert first is not None
    fake.expires_in = 3600
    tokens = await asyncio.gather(*(a.token("mcp:files") for _ in range(5)))
    assert fake.refreshes == 1 and len(set(tokens)) == 1 and tokens[0] != first.access_token
    assert tokens[0] in fake.access
    # A token far from expiry is used as it is.
    assert await a.token("mcp:files") == tokens[0] and fake.refreshes == 1
    # The server refuses the refresh: the account needs a sign-in, no token goes out.
    fake.expires_in = 60
    await signed_in(fake, a)
    fake.refuse_refresh = True
    assert await a.token("mcp:files") is None
    found = row(engine.db, "mcp:files")
    assert found.status == "needs-sign-in" and "invalid_grant" in found.detail


async def test_sign_out_revokes_and_forgets(fake, engine):
    a = accounts_of(engine)
    await signed_in(fake, a)
    token = acc.stored_token(engine.ws, "mcp:files")
    assert token is not None
    assert await a.sign_out("mcp:files")
    assert set(fake.revoked) == {token.access_token, token.refresh_token}
    assert acc.stored_token(engine.ws, "mcp:files") is None
    assert row(engine.db, "mcp:files").status == "signed-out"


# Delivery to the agents --------------------------------------------------------------


async def test_acp_session_carries_the_header_only_for_allowed_agents(fake, mcp_home, tmp_path):
    from litewriter import LiteWriter
    from stario import Relay

    from app.data import schema

    ws = Workspace(mcp_home)
    async with LiteWriter(mcp_home / ".bench" / "bench.sqlite3", schema=schema) as db:
        engine = Engine(ws, db, Relay(), "http://127.0.0.1:1", user_home=tmp_path)
        engine.accounts = accounts_of(engine)
        await signed_in(fake, engine.accounts, agents=("github",))
        token = acc.stored_token(ws, "mcp:files")
        assert token is not None
        settings = ws.settings()
        seen = {}
        for name in ("github", "lead"):
            out = tmp_path / f"{name}.json"
            agent = settings.agents[name]
            req = RunRequest(
                f"FAKE_MCP: {out}",
                mcp_home,
                mcp_home,
                agent,
                settings.providers["fake"],
                thread="chat",
            )
            run_id = await db.write(data.start_run, name, "chat", "fake")
            result = await engine._spawn(stub(), req, settings, run_id, None, 1)
            assert result.ok, result.error
            seen[name] = json.loads(out.read_text())
        assert seen["github"] == [
            {
                "type": "http",
                "name": "files",
                "url": MCP,
                "headers": [{"name": "Authorization", "value": f"Bearer {token.access_token}"}],
            }
        ]
        assert seen["lead"] == []  # lead has `files` on its list, but the account is github's
        # The token never reaches a run log, the live log or the answer.
        req = RunRequest(
            "FAKE_ECHO_MCP",
            mcp_home,
            mcp_home,
            settings.agents["github"],
            settings.providers["fake"],
            thread="chat",
        )
        run_id = await db.write(data.start_run, "github", "chat", "fake")
        result = await engine._spawn(stub(), req, settings, run_id, None, 1)
        assert "[redacted]" in result.answer and token.access_token not in result.answer
        logs = "".join(p.read_text() for p in ws.runs_dir.glob(f"{run_id}*"))
        assert "[redacted]" in logs and token.access_token not in logs


async def test_a_cli_without_http_mcp_gets_none_and_a_note(fake, mcp_home, tmp_path):
    text = MCP_TOML.replace(
        '[providers.fake]\nkind = "fake"',
        '[providers.fake]\nkind = "fake"\nargs = ["--no-http-mcp"]',
    )
    (mcp_home / "bench.toml").write_text(text)
    from litewriter import LiteWriter
    from stario import Relay

    from app.data import schema

    ws = Workspace(mcp_home)
    async with LiteWriter(mcp_home / ".bench" / "bench.sqlite3", schema=schema) as db:
        engine = Engine(ws, db, Relay(), "http://127.0.0.1:1", user_home=tmp_path)
        engine.accounts = accounts_of(engine)
        await signed_in(fake, engine.accounts)
        settings = ws.settings()
        out = tmp_path / "s.json"
        req = RunRequest(
            f"FAKE_MCP: {out}",
            mcp_home,
            mcp_home,
            settings.agents["github"],
            settings.providers["fake"],
            thread="chat",
        )
        run_id = await db.write(data.start_run, "github", "chat", "fake")
        await engine._spawn(stub(), req, settings, run_id, None, 1)
        assert json.loads(out.read_text()) == []
        assert "sign in inside the CLI" in (ws.runs_dir / f"{run_id}.log").read_text()


FAKE_CLAUDE = """#!{python}
import json, sys
args = sys.argv[1:]
sys.stdin.read()
conf = args[args.index("--mcp-config") + 1] if "--mcp-config" in args else ""
text = open(conf).read() if conf else ""
open({out!r}, "w").write(json.dumps({{"args": args, "config": text}}))
token = ""
if text:
    for s in json.loads(text)["mcpServers"].values():
        token = s.get("headers", {{}}).get("Authorization", token)
print(json.dumps({{"type": "assistant", "session_id": "s1", "message": {{"content": [{{"type": "text", "text": "I see " + token}}]}}}}))
print(json.dumps({{"type": "result", "result": "done " + token, "session_id": "s1"}}))
"""


async def test_claude_gets_a_per_run_config_that_is_deleted_after(
    fake, mcp_home, tmp_path, monkeypatch
):
    out = tmp_path / "claude.json"
    script = tmp_path / "claude"
    script.write_text(FAKE_CLAUDE.format(python=sys.executable, out=str(out)))
    script.chmod(0o755)
    text = MCP_TOML + f'\n[providers.cc]\nkind = "claude"\ncommand = "{script}"\n'
    text = text.replace(
        'provider = "fake"\ndescription = "Pull requests."',
        'provider = "cc"\ndescription = "Pull requests."',
    )
    (mcp_home / "bench.toml").write_text(text)
    from litewriter import LiteWriter
    from stario import Relay

    from app.data import schema

    ws = Workspace(mcp_home)
    async with LiteWriter(mcp_home / ".bench" / "bench.sqlite3", schema=schema) as db:
        engine = Engine(ws, db, Relay(), "http://127.0.0.1:1", user_home=tmp_path)
        engine.accounts = accounts_of(engine)
        await signed_in(fake, engine.accounts)
        token = acc.stored_token(ws, "mcp:files")
        assert token is not None
        settings = ws.settings()
        agent = settings.agents["github"]

        async def run_once() -> tuple[dict, Any, int]:
            req = RunRequest(
                "hi", mcp_home, mcp_home, agent, settings.providers["cc"], thread="chat"
            )
            run_id = await db.write(data.start_run, "github", "chat", "cc")
            result = await engine._spawn(stub(), req, settings, run_id, None, 1)
            return json.loads(out.read_text()), result, run_id

        seen, result, run_id = await run_once()
        args = seen["args"]
        assert "--strict-mcp-config" in args
        path = Path(args[args.index("--mcp-config") + 1])
        assert ws.keys.folder in path.parents and not path.exists()  # private, and gone
        server = json.loads(seen["config"])["mcpServers"]["files"]
        assert server["type"] == "http" and server["url"] == MCP
        assert server["headersHelper"].endswith("bench mcp-token files")
        assert token.access_token not in seen["config"]
        # Without a `bench` to run, the header is static, and the redaction keeps it out of
        # the run files and the answer.
        monkeypatch.setattr(mcpaccess, "helper_command", lambda server: "")
        seen, result, run_id = await run_once()
        assert token.access_token in seen["config"]
        assert token.access_token not in result.answer and "[redacted]" in result.answer
        for f in ws.runs_dir.glob(f"{run_id}*"):
            assert token.access_token not in f.read_text(), f


def test_claude_command_and_config_shapes(mcp_home):
    settings = Workspace(mcp_home).settings()
    grants = (McpGrant("files", MCP, "tok-123456789"),)
    conf = claude_config(grants, {"other": {"command": "x"}}, helper=False)
    assert conf["mcpServers"]["files"]["headers"] == {"Authorization": "Bearer tok-123456789"}
    assert conf["mcpServers"]["other"] == {"command": "x"}
    from app.workspace import Provider

    req = RunRequest(
        "x", mcp_home, mcp_home, settings.agents["github"], Provider("cc", "claude", "claude")
    )
    assert "--strict-mcp-config" not in claude_command(req)
    assert Redactor.of("short", "tok-123456789")("a tok-123456789 short") == "a [redacted] short"


def test_agents_may_not_run_the_token_helper_or_the_account_commands(mcp_home):
    agent = Workspace(mcp_home).settings().agents["github"]
    for cmd in ("bench mcp-token files", "bench account ls", "bench mcp add x https://x"):
        assert decide(agent, {"kind": "execute", "rawInput": {"command": cmd}}) == "deny", cmd


async def test_gh_token_goes_only_to_agents_that_work_on_github(engine, home, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "ghp-from-env-123")
    s = Workspace(home).settings()

    def env(name: str) -> dict[str, str]:
        a = s.agents[name]
        req = RunRequest("x", home, home, a, s.providers[a.provider], thread="chat")
        return engine._env(req, 1, None, s.pass_env)

    assert env("github")["GH_TOKEN"] == "ghp-from-env-123"
    assert "GH_TOKEN" not in env("lead") and "GH_TOKEN" not in env("scribe")


# The API and the pages ---------------------------------------------------------------


async def test_account_endpoints_are_the_owners_and_the_token_is_the_runs(fake, client, home):
    (home / "bench.toml").write_text(MCP_TOML)
    assert (
        await client.get(API_ACCOUNTS.href(), headers=auth(home, agent="github"))
    ).status_code == 403
    r = await client.post(
        API_ACCOUNT_LOGIN.href(), json={"name": "graph"}, headers=auth(home, agent="lead")
    )
    assert r.status_code == 403
    # A signed-in account, as the sign-in leaves it.
    ws = Workspace(home)
    save_secret(
        ws, "mcp:files", {"token": oauth.Token("at-abcdefghijkl", "", time.time() + 3600).to_json()}
    )
    sql(
        home,
        "INSERT INTO accounts (id, kind, name, url, status, agents) VALUES (?, 'mcp', 'files', ?, 'signed-in', ?)",
        "mcp:files",
        MCP,
        '["github"]',
    )
    rows = (await client.get(API_ACCOUNTS.href(), headers=auth(home))).json()["accounts"]
    files = next(x for x in rows if x["id"] == "mcp:files")
    assert files["used_by"] == ["github"] and "at-abcdefghijkl" not in json.dumps(rows)
    url = API_MCP_TOKEN.href("files")
    assert (await client.get(url, headers=auth(home))).status_code == 403  # the owner
    assert (await client.get(url, headers=auth(home, agent="lead"))).status_code == 403
    r = await client.get(url, headers=auth(home, agent="github"))
    assert r.status_code == 200 and r.json() == {
        "headers": {"Authorization": "Bearer at-abcdefghijkl"}
    }


async def test_add_mcp_server_in_settings_signs_in_and_lists_it(fake, client, home):
    r = await client.post(
        MCP_ADD.href(), json={"m_name": "files", "m_url": MCP, "m_agents": "github"}
    )
    assert r.status_code == 200
    found = re.search(r'window.location = "([^"]+)"', r.text)
    assert found and found[1].startswith(f"{ISSUER}/authorize")
    url = found[1]
    assert 'mcp = ["files"]' in (home / "bench.toml").read_text()
    # The browser comes back without the session cookie (a cross-site redirect).
    params = fake.authorize(url)
    jar = dict(client.cookies)
    client.cookies.clear()
    r = await client.get(OAUTH_CALLBACK.href(query=params))
    assert r.status_code == 200 and "Signed in to files" in r.text
    r = await client.get(OAUTH_CALLBACK.href(query=params))  # once only
    assert r.status_code == 400
    assert (await client.get(SETUP.href())).status_code == 401  # the rest stays locked
    client.cookies.update(jar)
    page = (await client.get(SETUP.href(query={"tab": "accounts"}))).text
    assert "files" in page and "Signed in" in page and "files:read" in page
    page = (await client.get(SETUP.href(query={"tab": "connections"}))).text
    assert "Add MCP server" in page
    r = await client.post(ACCOUNT_SIGNOUT.href(), json={"acct": "mcp:files"})
    assert r.status_code == 200 and fake.revoked


def test_graph_token_moves_out_of_the_workspace_once(home):
    from app.graph import GraphClient

    ws = Workspace(home)
    old = home / ".bench" / "graph.json"
    old.write_text(
        json.dumps(
            {
                "access_token": "ms-access-1234567",
                "refresh_token": "r",
                "expires_at": time.time() + 999,
            }
        )
    )
    client = GraphClient(ws, ws.settings().graph)
    assert client.access_token() == "ms-access-1234567"
    assert not old.exists()
    assert acc.stored_token(ws, "graph") is not None


async def test_an_upsert_keeps_the_row(engine):
    await engine.db.write(upsert, Account("mcp:x", "mcp", "x", url=MCP, status="open"))
    a = Accounts(engine.ws, engine.db, "http://127.0.0.1:7380")
    assert [x.id for x in a.all() if x.kind == "mcp"] == ["mcp:x"]
    assert {x.id for x in a.all()} >= {"github", "mcp:x"}


GRAPH_TOML = (
    FAKE_TOML + '\n[sources.graph]\nenabled = true\nclient_id = "entra-app"\ntenant = "contoso"\n'
)


async def test_microsoft_365_signs_in_with_pkce_on_the_loopback(engine, home, monkeypatch):
    (home / "bench.toml").write_text(GRAPH_TOML)
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/contoso/oauth2/v2.0/token"
        seen.update({k: v[0] for k, v in parse_qs(request.content.decode()).items()})
        return httpx.Response(
            200,
            json={
                "access_token": "ms-at-1234567890",
                "refresh_token": "ms-rt-1234567890",
                "expires_in": 3600,
            },
        )

    monkeypatch.setattr(oauth, "TRANSPORT", httpx.MockTransport(handler))
    a = accounts_of(engine)
    result = await a.sign_in("graph")
    q = {k: v[0] for k, v in parse_qs(urlsplit(result["url"]).query).items()}
    assert result["url"].startswith(
        "https://login.microsoftonline.com/contoso/oauth2/v2.0/authorize"
    )
    assert q["client_id"] == "entra-app" and q["redirect_uri"] == REDIRECT
    assert "resource" not in q and "OnlineMeetingTranscript.Read.All" in q["scope"]
    done = await a.finish({"code": "c1", "state": q["state"]})
    assert done.status == "signed-in" and oauth.s256(seen["code_verifier"]) == q["code_challenge"]
    from app.graph import GraphClient

    ws = Workspace(home)
    assert GraphClient(ws, ws.settings().graph).access_token() == "ms-at-1234567890"


async def test_github_device_flow_needs_your_own_client_id(engine, home, monkeypatch):
    a = accounts_of(engine)
    with pytest.raises(oauth.OAuthError, match="no GitHub app"):
        await a.sign_in("github")
    (home / "bench.toml").write_text(
        FAKE_TOML + '\n[accounts.github]\nclient_id = "my-oauth-app"\n'
    )
    polls = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login/device/code":
            return httpx.Response(
                200,
                json={
                    "device_code": "d1",
                    "user_code": "ABCD-1234",
                    "verification_uri": "https://github.com/login/device",
                    "interval": 0,
                    "expires_in": 60,
                },
            )
        polls.append(1)
        if len(polls) < 2:
            return httpx.Response(200, json={"error": "authorization_pending"})
        return httpx.Response(
            200, json={"access_token": "gho_device_123456", "scope": "repo,read:org"}
        )

    monkeypatch.setattr(oauth, "TRANSPORT", httpx.MockTransport(handler))
    info = await a.sign_in("github")
    assert info["code"] == "ABCD-1234" and a.devices["github"]["code"] == "ABCD-1234"
    for _ in range(50):
        if row(engine.db, "github").status == "signed-in":
            break
        await asyncio.sleep(0.05)
    assert row(engine.db, "github").status == "signed-in" and "github" not in a.devices
    s = Workspace(home).settings()
    assert await a.github_token(s.agents["github"]) == "gho_device_123456"
    assert await a.github_token(s.agents["lead"]) == ""  # lead does not work on GitHub


async def test_mcp_rows_show_sign_in_even_without_a_provider(engine, home):
    from stario import Relay

    from app.connectors import Connection, Connections
    from app.pages.setup import render_conn

    await engine.db.write(
        upsert, Account("mcp:files", "mcp", "files", url=MCP, status="needs-sign-in")
    )
    conns = Connections(engine.ws, Relay(), accounts=accounts_of(engine), home=home)
    rows = await conns._mcp(engine.ws.settings())
    managed = next(r for r in rows if r.key == "mcp:bench:files")
    assert managed.auth == "needs-sign-in" and managed.status == "warn"
    html = render(render_conn(managed))
    assert "Sign in" in html and "mcp:files" in html
    # A server from a CLI's config that answers 401 gets Bench's Sign in, and the CLI's own
    # sign-in when that CLI documents one; one with an API key says so.
    cli_row = Connection(
        "mcp:claude:docs",
        "MCP servers",
        "docs",
        "warn",
        "needs sign-in (401)",
        (),
        "claude",
        "http",
        {"url": MCP},
        auth="needs-sign-in",
    )
    html = render(render_conn(cli_row))
    assert "Sign in in the CLI" in html and html.count("Sign in") >= 2
    copilot_row = Connection(
        "mcp:copilot:x",
        "MCP servers",
        "x",
        "warn",
        "",
        (),
        "copilot",
        "http",
        {"url": MCP},
        auth="needs-sign-in",
    )
    assert "or sign in inside the CLI" in render(render_conn(copilot_row))
    key_row = Connection(
        "mcp:cursor:k",
        "MCP servers",
        "k",
        "unknown",
        "",
        (),
        "cursor",
        "http",
        {"url": MCP, "headers": {"Authorization": "Bearer ${K}"}},
        auth="api-key",
    )
    assert "API key" in render(render_conn(key_row))


async def test_api_mcp_add_is_the_owners_and_returns_the_sign_in_url(fake, client, home):
    from app.urls import API_MCP_ADD

    body = {"name": "files", "url": MCP, "agents": ["github"]}
    r = await client.post(API_MCP_ADD.href(), json=body, headers=auth(home, agent="github"))
    assert r.status_code == 403
    r = await client.post(
        API_MCP_ADD.href(), json={**body, "agents": ["nobody"]}, headers=auth(home)
    )
    assert r.status_code == 400
    r = await client.post(API_MCP_ADD.href(), json=body, headers=auth(home))
    out = r.json()
    assert (
        r.status_code == 201 and out["status"] == "needs-sign-in" and out["added_to"] == ["github"]
    )
    assert out["url"].startswith(f"{ISSUER}/authorize?")


async def test_only_https_endpoints_count(monkeypatch):
    """The issuer, the metadata URL a challenge names, and the registration and revocation
    endpoints must be HTTPS (or this machine): Bench sends no token over plain HTTP."""
    assert oauth._safe("https://a.test/revoke") == "https://a.test/revoke"
    assert oauth._safe("http://127.0.0.1:9/revoke") == "http://127.0.0.1:9/revoke"
    assert oauth._safe("http://a.test/revoke") == "" and oauth._safe(None) == ""
    with pytest.raises(oauth.OAuthError, match="not HTTPS"):
        await oauth.auth_server("http://auth.example.test")
    fake = FakeServers()
    monkeypatch.setattr(oauth, "TRANSPORT", httpx.MockTransport(fake.handler))
    found = await oauth.discover(MCP)
    assert found.server is not None and found.server.revocation_endpoint.startswith("https://")


def test_the_redactor_learns_a_token_in_mid_run():
    r = Redactor.of("tok-123456789")
    assert r("fresh-token-abcdef") == "fresh-token-abcdef"
    r.add("fresh-token-abcdef")
    assert r("a fresh-token-abcdef b tok-123456789") == "a [redacted] b [redacted]"
