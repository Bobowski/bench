"""OAuth sign-in for remote MCP servers (and the same code for Microsoft 365 and GitHub).

It follows the MCP authorization spec, revision 2026-07-28
(https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization), and RFC 8252
for a native app: Bench is a public client on this machine, the browser comes back to a loopback
address on Bench's own port.

1. `discover(url)`: an unsigned MCP request. A 401 names the protected-resource metadata in
   `WWW-Authenticate: Bearer resource_metadata="..."` (else Bench tries the RFC 9728 well-known
   URLs, path first, then root). That document names the authorization server; Bench reads its
   metadata from the RFC 8414 and OpenID Connect well-known URLs, in the order the spec gives,
   and uses it only when its `issuer` is the one it asked for.
2. `register(...)`: a client id from bench.toml or the form when you give one; else a Client ID
   Metadata Document when the server supports them and Bench has an HTTPS URL for one
   (`[accounts] client_metadata_url`: Bench on 127.0.0.1 cannot serve one itself); else dynamic
   client registration (RFC 7591), `application_type = "native"`, the loopback redirect.
3. `authorize_url(...)`: authorization code with PKCE S256, a `state`, the `resource` (RFC 8707).
   `check_callback` checks the state and the `iss` (RFC 9207) before the code goes anywhere.
4. `exchange`, `refresh` (an `invalid_grant` raises `InvalidGrant`), `revoke`.

Every call goes through httpx. `TRANSPORT` is the tests' seam: they set an `httpx.MockTransport`
that plays the authorization server and the MCP server, so no test reaches a real one.
"""

import base64
import hashlib
import re
import secrets
import time
from dataclasses import asdict, dataclass, field
from typing import Any, cast
from urllib.parse import urlencode, urlsplit, urlunsplit

import httpx
from stario.json import dumps, loads

MCP_VERSION = "2026-07-28"
TIMEOUT = 20.0
# Tests set an httpx.MockTransport here (the fake authorization and MCP servers). None: the network.
TRANSPORT: httpx.AsyncBaseTransport | None = None


class OAuthError(Exception):
    """A sign-in step failed; the text says which and why."""


class InvalidGrant(OAuthError):
    """The refresh token is no good any more: the account needs a new sign-in."""


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=TRANSPORT, timeout=TIMEOUT, follow_redirects=False, trust_env=True
    )


# Shapes ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AuthServer:
    """What Bench needs of an authorization server's metadata."""

    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    registration_endpoint: str = ""
    revocation_endpoint: str = ""
    device_authorization_endpoint: str = ""
    scopes_supported: tuple[str, ...] = ()
    cimd: bool = False  # client_id_metadata_document_supported
    iss_param: bool = False  # authorization_response_iss_parameter_supported

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> AuthServer:
        names = {f for f in cls.__dataclass_fields__}
        kept = {k: v for k, v in d.items() if k in names}
        kept["scopes_supported"] = tuple(cast(list[str], kept.get("scopes_supported") or ()))
        return cls(**kept)


@dataclass(frozen=True, slots=True)
class Discovery:
    """What `discover` learns: the server needs no sign-in, or this one."""

    url: str
    resource: str  # the canonical URI Bench sends as `resource`
    needs_auth: bool
    server: AuthServer | None = None
    scopes: tuple[str, ...] = ()  # from the 401 challenge, else the resource's scopes_supported


@dataclass(frozen=True, slots=True)
class Registration:
    """A client id, bound to the issuer that knows it."""

    client_id: str
    issuer: str
    client_secret: str = ""
    how: str = "registered"  # configured | metadata document | registered

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> Registration:
        return cls(
            str(d.get("client_id", "")),
            str(d.get("issuer", "")),
            str(d.get("client_secret", "")),
            str(d.get("how", "registered")),
        )


@dataclass(frozen=True, slots=True)
class Token:
    access_token: str
    refresh_token: str = ""
    expires_at: float = 0.0  # epoch seconds; 0: the server did not say
    scope: str = ""
    id_token: str = ""

    def expires_within(self, seconds: float) -> bool:
        return bool(self.expires_at) and self.expires_at - time.time() < seconds

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> Token:
        return cls(
            str(d.get("access_token", "")),
            str(d.get("refresh_token", "")),
            float(d.get("expires_at") or 0),
            str(d.get("scope", "")),
            str(d.get("id_token", "")),
        )


@dataclass(slots=True)
class Pending:
    """One sign-in that waits for the browser: kept in memory, good for ten minutes, once."""

    account: str
    state: str
    verifier: str
    redirect_uri: str
    server: AuthServer
    registration: Registration
    resource: str  # '' for a server that takes no resource parameter (Microsoft Entra v2)
    scopes: tuple[str, ...]
    created: float = field(default_factory=time.time)
    extra: dict[str, Any] = field(default_factory=dict)

    def expired(self, now: float | None = None) -> bool:
        return (now or time.time()) - self.created > 600


# Small parts -------------------------------------------------------------------------


def canonical(url: str) -> str:
    """The canonical URI of a server (RFC 8707): lowercase scheme and host, no fragment, no
    trailing slash."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("https", "http") or not parts.netloc:
        raise OAuthError(f"{url!r} is not an http(s) URL")
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ""))


def secure(url: str) -> bool:
    """HTTPS, or plain HTTP to this machine (a local MCP server)."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" or (
        parts.scheme == "http" and host in ("127.0.0.1", "localhost", "::1")
    )


_PARAM = re.compile(r'([A-Za-z_][\w-]*)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^\s,]+))')


def parse_challenge(header: str) -> dict[str, str]:
    """The parameters of a `Bearer` challenge in WWW-Authenticate (RFC 6750 / RFC 9728)."""
    m = re.search(r"\bBearer\b(.*)", header, re.I | re.S)
    if not m:
        return {}
    return {k.lower(): (q.replace('\\"', '"') if q else t) for k, q, t in _PARAM.findall(m[1])}


def pkce() -> tuple[str, str]:
    """A PKCE verifier and its S256 challenge (RFC 7636)."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _safe(url: object) -> str:
    """An endpoint URL from metadata, or '' when it is missing or not HTTPS (or loopback)."""
    return url if isinstance(url, str) and secure(url) else ""


def _json(r: httpx.Response) -> dict[str, Any]:
    try:
        value = loads(r.content or b"{}")
    except ValueError:
        return {}
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


# 1. Discovery ------------------------------------------------------------------------


def _initialize() -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": MCP_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "bench", "version": "1"},
        },
    }


def mcp_headers(token: str = "") -> dict[str, str]:
    h = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": MCP_VERSION,
    }
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


async def probe(url: str, token: str = "") -> tuple[int, str]:
    """One MCP `initialize` POST: its status and its WWW-Authenticate header. Bench reads only
    the head, so a server that answers with a long event stream does not hold it."""
    async with client() as http:
        async with http.stream(
            "POST", url, content=dumps(_initialize()), headers=mcp_headers(token)
        ) as r:
            return r.status_code, r.headers.get("www-authenticate", "")


def resource_metadata_urls(url: str) -> list[str]:
    """The RFC 9728 well-known URLs of a server, path first, then root."""
    p = urlsplit(url)
    base = f"{p.scheme}://{p.netloc}"
    path = p.path.rstrip("/")
    root = f"{base}/.well-known/oauth-protected-resource"
    return [f"{root}{path}", root] if path else [root]


def server_metadata_urls(issuer: str) -> list[str]:
    """The authorization server metadata URLs to try, in the spec's order."""
    p = urlsplit(issuer)
    base = f"{p.scheme}://{p.netloc}"
    path = p.path.rstrip("/")
    if path:
        return [
            f"{base}/.well-known/oauth-authorization-server{path}",
            f"{base}/.well-known/openid-configuration{path}",
            f"{base}{path}/.well-known/openid-configuration",
        ]
    return [
        f"{base}/.well-known/oauth-authorization-server",
        f"{base}/.well-known/openid-configuration",
    ]


async def auth_server(issuer: str) -> AuthServer:
    """The metadata of one authorization server. A document whose `issuer` is not the one
    Bench asked for is not used (RFC 8414 §3.3); a server without PKCE S256 is refused."""
    if not secure(issuer):
        raise OAuthError(f"the authorization server {issuer!r} is not HTTPS: Bench stops here")
    tried: list[str] = []
    async with client() as http:
        for url in server_metadata_urls(issuer):
            try:
                r = await http.get(url, headers={"Accept": "application/json"})
            except httpx.HTTPError as e:
                tried.append(f"{url}: {e}")
                continue
            if r.status_code != 200:
                tried.append(f"{url}: HTTP {r.status_code}")
                continue
            d = _json(r)
            if d.get("issuer") != issuer:
                tried.append(f"{url}: its issuer {d.get('issuer')!r} is not {issuer!r}")
                continue
            methods = cast(list[str], d.get("code_challenge_methods_supported") or [])
            if "S256" not in methods:
                raise OAuthError(
                    f"{issuer} does not offer PKCE S256 (code_challenge_methods_supported), "
                    "so Bench does not sign in there"
                )
            for key in ("authorization_endpoint", "token_endpoint"):
                if not isinstance(d.get(key), str) or not secure(d[key]):
                    raise OAuthError(f"{issuer}: {key} is missing or not HTTPS")
            return AuthServer(
                issuer=issuer,
                authorization_endpoint=d["authorization_endpoint"],
                token_endpoint=d["token_endpoint"],
                # An endpoint that is not HTTPS (or this machine) does not count: Bench sends
                # a client registration or a refresh token only over a safe line.
                registration_endpoint=_safe(d.get("registration_endpoint")),
                revocation_endpoint=_safe(d.get("revocation_endpoint")),
                device_authorization_endpoint=_safe(d.get("device_authorization_endpoint")),
                scopes_supported=tuple(cast(list[str], d.get("scopes_supported") or [])),
                cimd=d.get("client_id_metadata_document_supported") is True,
                iss_param=d.get("authorization_response_iss_parameter_supported") is True,
            )
    raise OAuthError(f"no metadata for the authorization server {issuer}: " + "; ".join(tried))


async def discover(url: str) -> Discovery:
    """Find out whether an MCP server wants a sign-in, and where."""
    resource = canonical(url)
    if not secure(url):
        raise OAuthError("Bench signs in only to HTTPS servers (or http on this machine)")
    try:
        status, header = await probe(url)
    except httpx.HTTPError as e:
        raise OAuthError(f"{url} is unreachable: {e}") from e
    if status < 400:
        return Discovery(url, resource, needs_auth=False)
    if status not in (401, 403):
        raise OAuthError(f"{url} answered HTTP {status}")
    challenge = parse_challenge(header)
    candidates = (
        [challenge["resource_metadata"]]
        if challenge.get("resource_metadata")
        else resource_metadata_urls(url)
    )
    meta: dict[str, Any] = {}
    async with client() as http:
        for candidate in candidates:
            if not secure(candidate):
                continue  # a challenge may name any URL: Bench reads only HTTPS (or loopback)
            try:
                r = await http.get(candidate, headers={"Accept": "application/json"})
            except httpx.HTTPError:
                continue
            if r.status_code == 200 and (meta := _json(r)).get("authorization_servers"):
                break
            meta = {}
    if not meta:
        raise OAuthError(
            f"{url} wants a sign-in but publishes no protected-resource metadata: use an API "
            "key in Secrets, or sign in inside the CLI"
        )
    claimed = str(meta.get("resource") or resource)
    try:
        claimed = canonical(claimed)
    except OAuthError as e:
        raise OAuthError(f"the server's metadata names a bad resource: {e}") from e
    if not (resource == claimed or resource.startswith(claimed + "/")):
        raise OAuthError(f"the metadata is for {claimed}, not for {resource}: Bench stops here")
    servers = [str(s) for s in cast(list[object], meta["authorization_servers"])]
    found = await auth_server(servers[0])
    scopes = tuple(challenge["scope"].split()) if challenge.get("scope") else ()
    if not scopes:
        scopes = tuple(str(s) for s in cast(list[object], meta.get("scopes_supported") or []))
    return Discovery(url, claimed, True, found, scopes)


# 2. Registration ---------------------------------------------------------------------


async def register(
    server: AuthServer,
    redirect_uri: str,
    client_id: str = "",
    client_secret: str = "",
    metadata_url: str = "",
    known: Registration | None = None,
) -> Registration:
    """A client id for this authorization server, by the spec's order: configured, a Client ID
    Metadata Document, dynamic registration. A stored registration counts only for the issuer
    that gave it."""
    if client_id:
        return Registration(client_id, server.issuer, client_secret, "configured")
    if known is not None and known.issuer == server.issuer and known.client_id:
        return known
    if server.cimd and metadata_url.startswith("https://") and urlsplit(metadata_url).path:
        return Registration(metadata_url, server.issuer, "", "metadata document")
    if not server.registration_endpoint:
        raise OAuthError(
            f"{server.issuer} takes no dynamic registration and Bench has no client id for it: "
            "register an app there (redirect URI " + redirect_uri + ") and give its client id"
        )
    body = {
        "client_name": "Bench",
        "redirect_uris": [redirect_uri],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "application_type": "native",
    }
    async with client() as http:
        try:
            r = await http.post(server.registration_endpoint, json=body)
        except httpx.HTTPError as e:
            raise OAuthError(f"registration failed: {e}") from e
    d = _json(r)
    if r.status_code >= 400 or not d.get("client_id"):
        why = d.get("error_description") or d.get("error") or f"HTTP {r.status_code}"
        raise OAuthError(f"{server.issuer} refused the registration: {why}")
    return Registration(
        str(d["client_id"]), server.issuer, str(d.get("client_secret") or ""), "registered"
    )


def client_metadata(metadata_url: str, redirect_uri: str) -> dict[str, Any]:
    """The Client ID Metadata Document to host at `metadata_url` (HTTPS), if you host one."""
    return {
        "client_id": metadata_url,
        "client_name": "Bench",
        "redirect_uris": [redirect_uri],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }


# 3. Authorization --------------------------------------------------------------------


def start(
    account: str,
    server: AuthServer,
    registration: Registration,
    redirect_uri: str,
    resource: str,
    scopes: tuple[str, ...],
    extra: dict[str, Any] | None = None,
) -> tuple[Pending, str]:
    """A new pending sign-in and the URL to open in the browser."""
    verifier, challenge = pkce()
    pending = Pending(
        account,
        secrets.token_urlsafe(32),
        verifier,
        redirect_uri,
        server,
        registration,
        resource,
        scopes,
        extra=extra or {},
    )
    return pending, authorize_url(pending, challenge)


def authorize_url(p: Pending, challenge: str) -> str:
    q: dict[str, str] = {
        "response_type": "code",
        "client_id": p.registration.client_id,
        "redirect_uri": p.redirect_uri,
        "state": p.state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    if p.scopes:
        q["scope"] = " ".join(p.scopes)
    if p.resource:
        q["resource"] = p.resource
    sep = "&" if "?" in p.server.authorization_endpoint else "?"
    return f"{p.server.authorization_endpoint}{sep}{urlencode(q)}"


def check_callback(p: Pending, params: dict[str, str]) -> str:
    """The code of a good callback; raises OAuthError otherwise. The caller found `p` by the
    state already. `iss` follows RFC 9207 §2.4: when present it must be the issuer exactly;
    when the server promised it, it must be present. A response that fails the check shows no
    error text from it."""
    iss = params.get("iss")
    if iss is not None and iss != p.server.issuer:
        raise OAuthError("the answer came from another authorization server (iss): ignored")
    if iss is None and p.server.iss_param:
        raise OAuthError("the answer has no iss, which this authorization server promised")
    if params.get("error"):
        desc = params.get("error_description", "")[:200]
        raise OAuthError(f"sign-in refused: {params['error']} {desc}".strip())
    code = params.get("code", "")
    if not code:
        raise OAuthError("the answer has no code")
    return code


async def _token_call(server: AuthServer, reg: Registration, form: dict[str, str]) -> Token:
    form = {**form, "client_id": reg.client_id}
    auth = None
    if reg.client_secret:
        auth = httpx.BasicAuth(reg.client_id, reg.client_secret)
    async with client() as http:
        try:
            r = await http.post(
                server.token_endpoint,
                data=form,
                auth=auth or httpx.USE_CLIENT_DEFAULT,
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError as e:
            raise OAuthError(f"the token endpoint is unreachable: {e}") from e
    d = _json(r)
    if r.status_code >= 400 or "access_token" not in d:
        error = str(d.get("error") or f"HTTP {r.status_code}")
        if error == "invalid_grant":
            raise InvalidGrant(f"invalid_grant: {str(d.get('error_description', ''))[:200]}")
        raise OAuthError(
            f"token request failed: {error} {str(d.get('error_description', ''))[:200]}"
        )
    return token_from(d)


def token_from(d: dict[str, Any], old_refresh: str = "") -> Token:
    try:
        expires = float(d.get("expires_in") or 0)
    except TypeError, ValueError:
        expires = 0.0
    return Token(
        str(d["access_token"]),
        str(d.get("refresh_token") or old_refresh),
        time.time() + expires if expires > 0 else 0.0,
        str(d.get("scope") or ""),
        str(d.get("id_token") or ""),
    )


async def exchange(p: Pending, code: str) -> Token:
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": p.redirect_uri,
        "code_verifier": p.verifier,
    }
    if p.resource:
        form["resource"] = p.resource
    return await _token_call(p.server, p.registration, form)


async def refresh(
    server: AuthServer, reg: Registration, old: Token, resource: str, scopes: tuple[str, ...] = ()
) -> Token:
    if not old.refresh_token:
        raise InvalidGrant("no refresh token: sign in again")
    form = {"grant_type": "refresh_token", "refresh_token": old.refresh_token}
    if resource:
        form["resource"] = resource
    if scopes:
        form["scope"] = " ".join(scopes)
    fresh = await _token_call(server, reg, form)
    if not fresh.refresh_token:
        fresh = Token(
            fresh.access_token, old.refresh_token, fresh.expires_at, fresh.scope or old.scope
        )
    return fresh


async def revoke(server: AuthServer, reg: Registration, token: Token) -> bool:
    """Tell the server to forget the tokens (RFC 7009), when it has an endpoint for that.
    True when it answered 200."""
    if not server.revocation_endpoint:
        return False
    ok = True
    async with client() as http:
        for value, hint in (
            (token.refresh_token, "refresh_token"),
            (token.access_token, "access_token"),
        ):
            if not value:
                continue
            form = {"token": value, "token_type_hint": hint, "client_id": reg.client_id}
            auth = httpx.BasicAuth(reg.client_id, reg.client_secret) if reg.client_secret else None
            try:
                r = await http.post(
                    server.revocation_endpoint, data=form, auth=auth or httpx.USE_CLIENT_DEFAULT
                )
                ok = ok and r.status_code == 200
            except httpx.HTTPError:
                ok = False
    return ok


# Device flow (GitHub, Microsoft from the CLI) -------------------------------------------


async def device_start(endpoint: str, client_id: str, scopes: tuple[str, ...]) -> dict[str, Any]:
    async with client() as http:
        r = await http.post(
            endpoint,
            data={"client_id": client_id, "scope": " ".join(scopes)},
            headers={"Accept": "application/json"},
        )
    d = _json(r)
    if r.status_code >= 400 or "device_code" not in d:
        raise OAuthError(f"device sign-in failed: {d.get('error') or r.status_code}")
    return d


async def device_poll(token_endpoint: str, client_id: str, device_code: str) -> Token | str:
    """One poll: a Token, or the error word (authorization_pending, slow_down, ...)."""
    async with client() as http:
        r = await http.post(
            token_endpoint,
            data={
                "client_id": client_id,
                "device_code": device_code,
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            },
            headers={"Accept": "application/json"},
        )
    d = _json(r)
    if "access_token" in d:
        return token_from(d)
    return str(d.get("error") or f"HTTP {r.status_code}")
