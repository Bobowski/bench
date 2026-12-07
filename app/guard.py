"""Who may use the web pages: this laptop's browser, after `bench open`.

Two locks, both on every request:

- The Host header must name this machine (127.0.0.1, localhost, ::1). A page on another site
  that points its own domain at 127.0.0.1 (DNS rebinding) sends its own host name, so it is
  refused before it can read anything.
- Every page needs the web key cookie. `bench open` (and `bench serve`) opens
  `/open?key=<web key>`; that sets the cookie (HttpOnly, SameSite=Lax) and goes to the log.
  Another site cannot send it with a post, and another user of the laptop has no key.

The JSON API keeps its own lock (the bearer token in `.bench/token`), so `/api` needs no cookie,
only the right host. Static files carry no data and need neither.
"""

import hashlib
import hmac
from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path

from stario import Context, Handler, Writer, h
from stario.cookies import set_cookie

from app.workspace import Workspace

COOKIE = "bench_key"
LOCAL = ("127.0.0.1", "localhost", "::1")
OPEN = "/open"
PUBLIC = ("/static/", "/fonts/", "/favicon")
# The workspace folder of that request: paths in answers become links to its files.
HOME: ContextVar[Path | None] = ContextVar("bench_home", default=None)


def web_key(token: str) -> str:
    """The key in the `bench open` URL: derived from the API token, so the token itself never
    lands in the browser's history."""
    return hmac.new(token.encode(), b"bench-web", hashlib.sha256).hexdigest()[:40]


def host_ok(host: str) -> bool:
    """True for this machine's names, with or without a port."""
    host = host.strip().lower()
    if host.startswith("["):
        name = host[1 : host.find("]")] if "]" in host else ""
    else:
        name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    return name in LOCAL or name.endswith(".localhost")


def open_url(base: str, ws: Workspace) -> str:
    return f"{base.rstrip('/')}{OPEN}?key={web_key(ws.token())}"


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


def guard(ws: Workspace) -> Callable[[Handler], Handler]:
    """The middleware: host first, then the cookie (or the key in /open)."""

    def middleware(inner: Handler) -> Handler:
        async def handler(c: Context, w: Writer) -> None:
            HOME.set(ws.home)
            if not host_ok(c.req.headers.get("host", "")):
                w.text("This address is not Bench's. Use http://127.0.0.1.", status=421)
                return
            path = c.req.path
            if (
                path == OPEN
                or path.startswith(PUBLIC)
                or path == "/api"
                or path.startswith("/api/")
            ):
                await inner(c, w)
                return
            key = web_key(ws.token())
            if not hmac.compare_digest(c.req.cookies.get(COOKIE, ""), key):
                if c.req.headers.get("datastar-request"):
                    w.text("Bench is locked: run `bench open`.", status=401)
                else:
                    _locked(w)
                return
            await inner(c, w)

        return handler

    return middleware


def open_page(ws: Workspace) -> Handler:
    """GET /open?key=...: the right key sets the cookie and goes to the log."""

    async def handler(c: Context, w: Writer) -> None:
        key = web_key(ws.token())
        sent = c.req.query.get("key", "")
        if sent and hmac.compare_digest(sent, key):
            set_cookie(w, COOKIE, key, max_age=31_536_000, samesite="lax")
            w.redirect("/", 303)
            return
        _locked(w)

    return handler
