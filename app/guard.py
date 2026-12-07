"""Who may use the web pages: this laptop's browser, after `bench open`.

Two locks, both on every request:

- The Host header must name this machine (127.0.0.1, localhost, ::1). A page on another site
  that points its own domain at 127.0.0.1 (DNS rebinding) sends its own host name, so it is
  refused before it can read anything.
- Every page needs a session cookie. `bench open` (and `bench serve`) asks the API for a
  one-time key (good for two minutes) and opens `/open?key=<key>`. That key starts a session:
  a random id in the cookie `bench_<port>_session` (HttpOnly, SameSite=Strict), its SHA-256 in
  the database. A session lasts 30 days after its last use. The key works once, so a key in
  the browser's history opens nothing, and a cookie for one port does not open another.

The JSON API keeps its own lock (a bearer token), so `/api` needs no cookie, only the right
host. Static files carry no data and need neither.

`/oauth/callback` needs the right host but no cookie: the browser comes back to it from the
sign-in site, and a browser does not send a SameSite=Strict cookie on that cross-site
redirect. Its lock is the `state` value instead: Bench made it for a sign-in that a signed-in
page (or your owner token) started, it is good for ten minutes, and it works once
(`app/accounts.py`). A wrong or old state changes nothing.
"""

import hashlib
import secrets
from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path

from litewriter import LiteWriter
from stario import Context, Handler, Writer, h
from stario.cookies import set_cookie

from app import data
from app.workspace import Workspace

LOCAL = ("127.0.0.1", "localhost", "::1")
OPEN = "/open"
CALLBACK = "/oauth/callback"
PUBLIC = ("/static/", "/fonts/", "/favicon")
SESSION_DAYS = 30
OPEN_KEY_SECONDS = 120
# The workspace folder of that request: paths in answers become links to its files.
HOME: ContextVar[Path | None] = ContextVar("bench_home", default=None)


def cookie_name(port: int | str) -> str:
    """One cookie name per port: a session for one Bench does not open another."""
    return f"bench_{port}_session"


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def host_ok(host: str) -> bool:
    """True for this machine's names, with or without a port."""
    host = host.strip().lower()
    if host.startswith("["):
        name = host[1 : host.find("]")] if "]" in host else ""
    else:
        name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    return name in LOCAL or name.endswith(".localhost")


async def mint_open_key(db: LiteWriter) -> str:
    """A one-time key for /open: it works once, for two minutes."""
    key = secrets.token_urlsafe(24)
    await db.write(data.add_open_key, digest(key), OPEN_KEY_SECONDS)
    return key


def open_url(base: str, key: str) -> str:
    return f"{base.rstrip('/')}{OPEN}?key={key}"


async def start_session(db: LiteWriter, w: Writer, port: int | str) -> str:
    """A new session for this browser: the id goes in the cookie, its hash in the database."""
    sid = secrets.token_urlsafe(32)
    await db.write(data.add_web_session, digest(sid), SESSION_DAYS)
    _cookie(w, port, sid)
    return sid


def _cookie(w: Writer, port: int | str, sid: str) -> None:
    set_cookie(
        w, cookie_name(port), sid, max_age=SESSION_DAYS * 86400, httponly=True, samesite="strict"
    )


def _locked(w: Writer) -> None:
    w.html(
        h.HtmlDocument(
            {"lang": "en"},
            h.Head(h.Meta({"charset": "utf-8"}), h.Title("Bench is locked")),
            h.Body(
                {"style": "font: 16px/1.5 system-ui; max-width: 34rem; margin: 15vh auto;"},
                h.H1("Bench is locked"),
                h.P("Open it from the terminal, so only you can use it:"),
                h.Pre("bench open"),
                h.P("bench serve opens it for you when it starts."),
            ),
        ),
        status=401,
    )


def guard(ws: Workspace, db: LiteWriter, port: int | str) -> Callable[[Handler], Handler]:
    """The middleware: host first, then the session cookie (or the key in /open)."""
    name = cookie_name(port)

    def middleware(inner: Handler) -> Handler:
        async def handler(c: Context, w: Writer) -> None:
            HOME.set(ws.home)
            if not host_ok(c.req.headers.get("host", "")):
                w.text("This address is not Bench's. Use http://127.0.0.1.", status=421)
                return
            path = c.req.path
            if (
                path in (OPEN, CALLBACK)
                or path.startswith(PUBLIC)
                or path == "/api"
                or path.startswith("/api/")
            ):
                await inner(c, w)
                return
            sid = c.req.cookies.get(name, "")
            left = data.web_session_left(db, digest(sid)) if sid else None
            if left is None:
                if c.req.headers.get("datastar-request"):
                    w.text("Bench is locked: run `bench open`.", status=401)
                else:
                    _locked(w)
                return
            if left < SESSION_DAYS - 1:  # in use: it lasts 30 days from now (once a day)
                await db.write(data.renew_web_session, digest(sid), SESSION_DAYS)
                _cookie(w, port, sid)
            await inner(c, w)

        return handler

    return middleware


def open_page(db: LiteWriter, port: int | str) -> Handler:
    """GET /open?key=...: a good one-time key starts a session and goes to the log."""

    async def handler(c: Context, w: Writer) -> None:
        sent = c.req.query.get("key", "")
        if sent and await db.write(data.use_open_key, digest(sent)):
            await start_session(db, w, port)
            w.redirect("/", 303)
            return
        _locked(w)

    return handler
