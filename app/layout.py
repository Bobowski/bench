"""Shared markup: the page shell, the top bar, icons, status badges, times.

One visual language for the whole app:

- a status is always a symbol plus one word (`badge`), the same on every page;
- a time is local and short (`when`): "14:50", "Yesterday 09:10", "5 Dec 14:50";
- an icon is a small stroke SVG (`icon`), never an emoji;
- an avatar has one of six sizes (`AV`); a request in flight marks its button (`busy`).

The tokens and components are in static/css/style.css and DESIGN-SYSTEM.md; /design shows
them all.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html import escape
from pathlib import Path

from litewriter import LiteWriter
from markdown_it import MarkdownIt
from pygments import highlight as pygments_highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import TextLexer, get_lexer_by_name
from pygments.util import ClassNotFound
from stario import Assets, Files, Route, classes, h
from stario.datastar import ModuleScript, at, data
from stario.datastar.format import SignalValue
from stario.markup import HtmlElement, SafeString, baked, svg
from stario.markup.types import Attrs

from app import system, urls
from app.avatars import Avatars
from app.connectors import Connections
from app.files import workspace_rel
from app.guard import HOME
from app.workspace import Workspace, WorkspaceError

ASSETS = Assets(Path(__file__).resolve().parents[1] / "static", url_prefix="/static")
STYLE_CSS = ASSETS.href("css/style.css")
DATASTAR_JS = ASSETS.href("js/datastar.js")
# Fonts keep their file names (the CSS points at them), so they are served from /fonts as is.
FONT_FILES = Files(ASSETS.directory / "fonts", "/fonts")
FONTS = FONT_FILES.href("fonts.css")
# Client behaviour lives in static/js/<name>.js — each file defines app.<name>.
SCRIPTS: tuple[str, ...] = tuple(
    ASSETS.href(f"js/{name}.js")
    for name in ("eyes", "dictate", "popover", "attach", "rich", "notify", "live")
)
# Mermaid is large: rich.js loads it only when a page shows a diagram.
MERMAID_JS = ASSETS.href("js/vendor/mermaid.min.js")
FAVICON = ASSETS.href("favicon.svg")

# Icons: 24x24 stroke paths.
ICONS = {
    "chat": "M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12Z",
    "tasks": "M9 11l3 3 8-8M20 12v7a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h11",
    "clock": "M12 7v5l3 2M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z",
    "files": "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z",
    "gear": "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6ZM19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1Z",
    "activity": "M22 12h-4l-3 9L9 3l-3 9H2",
    "plus": "M12 5v14M5 12h14",
    "ask": "M9.1 9a3 3 0 0 1 5.8 1c0 2-3 3-3 3M12 17h.01M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z",
    "alert": "M12 9v4M12 17h.01M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z",
    "branch": "M6 3v12M18 9a3 3 0 1 0 0-6 3 3 0 0 0 0 6ZM6 21a3 3 0 1 0 0-6 3 3 0 0 0 0 6ZM18 9a9 9 0 0 1-9 9",
    "file": "M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9l-6-6ZM14 3v6h6",
    "pause": "M10 4H6v16h4zM18 4h-4v16h4z",
    "play": "M6 4l14 8-14 8Z",
    "trash": "M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6",
    "stop": "M6 6h12v12H6z",
    "refresh": "M21 12a9 9 0 1 1-3-6.7L21 8M21 3v5h-5",
    "send": "M22 2 11 13M22 2l-7 20-4-9-9-4Z",
    "back": "M19 12H5M12 19l-7-7 7-7",
    "pin": "M12 17v5M5 17h14l-2-7V4H7v6Z",
    "user": "M20 21a8 8 0 0 0-16 0M12 13a5 5 0 1 0 0-10 5 5 0 0 0 0 10Z",
    "inbox": "M22 12h-6l-2 3h-4l-2-3H2M5.5 5.1 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.5-6.9A2 2 0 0 0 16.8 4H7.2a2 2 0 0 0-1.7 1.1Z",
    "hash": "M4 9h16M4 15h16M10 3 8 21M16 3l-2 18",
    "mail": "M4 4h16a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM22 6l-10 7L2 6",
    "meeting": "M15 10l6-3.5v11L15 14M3 6h12v12H3z",
    "people": "M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8ZM23 21v-2a4 4 0 0 0-3-3.9M16 3.1a4 4 0 0 1 0 7.8",
    "github": "M9 19c-4 1.5-4-2-6-2.5M15 21v-3.5a3 3 0 0 0-.9-2.4c3-.3 6-1.4 6-6.6a5 5 0 0 0-1.4-3.6 4.7 4.7 0 0 0-.1-3.5s-1.1-.3-3.6 1.4a12.4 12.4 0 0 0-6.5 0C5.9.6 4.8 1 4.8 1a4.7 4.7 0 0 0-.1 3.5A5 5 0 0 0 3.3 8c0 5.2 3 6.3 6 6.6a3 3 0 0 0-.9 2.4V21",
    "note": "M12 20h9M16.5 3.5a2.1 2.1 0 1 1 3 3L7 19l-4 1 1-4Z",
    "check": "M20 6 9 17l-5-5",
    "out": "M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6",
    "hand": "M5 12h14M13 6l6 6-6 6",
    "mic": "M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3ZM19 11a7 7 0 0 1-14 0M12 18v3M8.5 21h7",
    "folder": "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM3 10h18",
    "search": "M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16ZM21 21l-4.3-4.3",
    "clip": "m21 11-8.5 8.5a6 6 0 0 1-8.5-8.5l8.5-8.5a4 4 0 0 1 5.7 5.7l-8.6 8.5a2 2 0 0 1-2.8-2.8l7.8-7.8",
    "copy": "M9 9h11v11H9zM5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1",
    "save": "M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2ZM17 21v-8H7v8M7 3v5h8",
    "bell": "M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9M13.7 21a2 2 0 0 1-3.4 0",
    "code": "m16 18 6-6-6-6M8 6l-6 6 6 6",
    "image": "M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2ZM8.5 10a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3ZM21 15l-5-5L5 21",
    "x": "M18 6 6 18M6 6l12 12",
    "key": "M15 7a3 3 0 1 1-6 0 3 3 0 0 1 6 0ZM12 10v11M12 15h3M12 18h2",
    "dice": "M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2ZM8.5 8.5h.01M15.5 15.5h.01M15.5 8.5h.01M8.5 15.5h.01M12 12h.01",
}


def icon(name: str, label: str = "") -> HtmlElement:
    """A stroke icon. With a label it is announced; without one it is decoration."""
    attrs: dict[str, str | bool] = {"viewBox": "0 0 24 24", "class": "icon"}
    if label:
        attrs.update({"role": "img", "aria-label": label})
    else:
        attrs["aria-hidden"] = "true"
    return svg.Svg(attrs, svg.Path({"d": ICONS[name]}))


# Status: one symbol and one word, the same everywhere ----------------------------

STATUS = {
    # tasks and runs
    "queued": ("◷", "Queued", "s-muted"),
    "running": ("●", "Running", "s-run"),
    "waiting": ("⏸", "Waiting", "s-warn"),
    "done": ("✓", "Done", "s-ok"),
    "ok": ("✓", "Done", "s-ok"),
    "failed": ("✕", "Failed", "s-bad"),
    "cancelled": ("–", "Cancelled", "s-muted"),
    "empty": ("–", "Skipped", "s-muted"),
    # connections
    "conn-ok": ("✓", "OK", "s-ok"),
    "conn-warn": ("!", "Check", "s-warn"),
    "conn-error": ("✕", "Broken", "s-bad"),
    "conn-off": ("○", "Off", "s-muted"),
    "conn-unknown": ("?", "Not checked", "s-muted"),
    "conn-checking": ("●", "Checking", "s-run"),
    # accounts (sign-ins)
    "acct-signed-in": ("✓", "Signed in", "s-ok"),
    "acct-needs-sign-in": ("!", "Sign in", "s-warn"),
    "acct-signed-out": ("○", "Signed out", "s-muted"),
    "acct-open": ("✓", "Open", "s-ok"),
    "acct-cli": ("✓", "Via CLI", "s-ok"),
    "acct-api-key": ("•", "API key", "s-muted"),
    # upgrades
    "up-approval": ("?", "Needs you", "s-act"),
    "up-requested": ("●", "Queued", "s-run"),
    "up-checking": ("●", "Checking", "s-run"),
    "up-draining": ("●", "Draining", "s-run"),
    "up-starting": ("●", "Starting", "s-run"),
    "up-live": ("✓", "Live", "s-ok"),
    "up-failed": ("✕", "Failed", "s-bad"),
    "up-rejected": ("–", "Rejected", "s-muted"),
    # the audit trail: a permission decision
    "allow": ("✓", "Allowed", "s-ok"),
    "deny": ("✕", "Denied", "s-bad"),
    # budgets
    "paused": ("⏸", "Paused", "s-warn"),
}


@dataclass(frozen=True, slots=True)
class _Notice:
    id: int
    title: str
    text: str


@dataclass(frozen=True, slots=True)
class AvatarSizes:
    """The six avatar sizes, in px. Under 48 an avatar only blinks (a busy list stays calm)."""

    xs: int = 18  # chips, @mentions, the files list
    sm: int = 24  # a line of meta, a system line, a table cell
    md: int = 32  # a message, a row, a rail card, the agent list
    lg: int = 40  # a conversation title, a run title
    xl: int = 72  # an empty conversation
    hero: int = 92  # the agent card


AV = AvatarSizes()


def busy(signal: str) -> tuple[Attrs, Attrs]:
    """While the element's Datastar request runs, it has the class `is-busy` (a small spinner).
    Put it on the element whose `data.on` sends the request: a button, or a form. A name may
    hold any text (an agent's name): what is not a letter, digit or _ becomes _."""
    name = re.sub(r"\W", "_", signal)
    return data.indicator(name), data.class_("is-busy", f"${name}")


# Speech: the agents talk to you -------------------------------------------------------

Part = HtmlElement | str | None


def meta(*parts: Part) -> HtmlElement:
    """The line above a bubble: **name** · task #n · time. Empty parts are left out."""
    shown = [p for p in parts if p not in (None, "")]
    out: list[Part] = []
    for i, p in enumerate(shown):
        out += [" · ", p] if i else [p]
    return h.P({"class": "msg-meta"}, *out)


def speech(
    mark: HtmlElement | None,
    head: HtmlElement,
    *content: Part,
    after: list[HtmlElement | None] | None = None,
    kind: str = "",
    you_side: bool = False,
    key: str = "",
    signals: Mapping[str, SignalValue] | None = None,
) -> HtmlElement:
    """One bubble: the speaker's avatar (outside, at the bottom), the meta line, the bubble,
    then what comes `after` it (reply chips, a form). `kind`: "" (information), "ask" (waits
    for you: yellow), "held" (an answer you can take back: dashed). Your own messages are
    `you_side` (right, mirrored tail). No stripes, no coloured edges: a failure shows as the
    worried face and a red word in the meta line. `signals` are this bubble's own (kept
    when a stream repaints it)."""
    return h.Article(
        {"id": key} if key else {},
        classes("msg", {kind: bool(kind), "from-you": you_side}),
        data.signals(signals, if_missing=True) if signals else {},
        mark,
        h.Div({"class": "msg-body"}, head, h.Div({"class": "bubble"}, *content), *(after or [])),
    )


def badge(status: str) -> HtmlElement:
    symbol, word, cls = STATUS.get(status, ("•", status.capitalize(), "s-muted"))
    return h.Span(classes("badge", cls), h.Span({"aria-hidden": "true"}, symbol), word)


# Times -------------------------------------------------------------------------------


def parse_time(stamp: str, local: bool) -> datetime | None:
    try:
        t = datetime.fromisoformat(stamp.replace(" ", "T"))
    except ValueError:
        return None
    if local:
        return t
    return t.replace(tzinfo=UTC).astimezone().replace(tzinfo=None)


def when(stamp: str | None, local: bool = False) -> str:
    """'14:50' today, 'Yesterday 09:10', '5 Dec 14:50'. SQLite stamps are UTC; timers are local."""
    if not stamp:
        return ""
    t = parse_time(stamp, local)
    if t is None:
        return stamp[:16]
    today = datetime.now().date()
    clock = t.strftime("%H:%M")
    if t.date() == today:
        return clock
    if t.date() == today - timedelta(days=1):
        return f"Yesterday {clock}"
    if t.date() == today + timedelta(days=1):
        return f"Tomorrow {clock}"
    day = f"{t.day} {t.strftime('%b')}"
    return f"{day} {clock}" if t.year == today.year else f"{day} {t.year}"


def took(start: str | None, end: str | None) -> str:
    """'42 s', '6 min', '1 h 5 min' between two SQLite stamps (end empty: until now)."""
    a = parse_time(start or "", False)
    b = parse_time(end, False) if end else datetime.now()
    if a is None or b is None:
        return ""
    s = max(0, int((b - a).total_seconds()))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min"
    return f"{s // 3600} h {s % 3600 // 60} min"


# Markdown ------------------------------------------------------------------------------

# Line breaks stay line breaks (a pasted list, an address); bare URLs become links.
_MD = (
    MarkdownIt("commonmark", {"html": False, "linkify": True, "breaks": True})
    .enable("table")
    .enable("linkify")
)
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_PATHLIKE = re.compile(r"^[~/\w.-]+/[\w./ -]+\.\w{1,6}$")
_FORMAT = HtmlFormatter(nowrap=True, classprefix="hl-")


def _resolve(target: str, env: dict) -> str | None:
    """A link or image target in an answer -> a URL in Bench, when it is a workspace file."""
    home = HOME.get()
    if home is None:
        return None
    base = env.get("base", "")
    rel = None
    if base and not target.startswith(("/", "~")):
        rel = workspace_rel(home, f"{base}/{target}")
    rel = rel or workspace_rel(home, target)
    if rel is None:
        return None
    if rel.endswith(".md"):
        return urls.MEMORY.href(query={"path": rel})
    return f"/files/{rel}"


def _highlight(code: str, lang: str) -> str:
    try:
        lexer = get_lexer_by_name(lang) if lang else TextLexer()
    except ClassNotFound:
        lexer = TextLexer()
    return pygments_highlight(code, lexer, _FORMAT)


def _code_block(code: str, lang: str) -> str:
    if lang == "mermaid":
        return f'<pre class="mermaid">{escape(code)}</pre>\n'
    return (
        '<div class="code"><div class="code-bar"><span>'
        f"{escape(lang)}</span>"
        '<button type="button" class="copy" aria-label="Copy the code">Copy</button></div>'
        f'<pre><code class="hl">{_highlight(code, lang)}</code></pre></div>\n'
    )


def _fence(self, tokens, idx, options, env) -> str:
    t = tokens[idx]
    lang = t.info.strip().split()[0].lower() if t.info and t.info.strip() else ""
    return _code_block(t.content, lang)


def _indented(self, tokens, idx, options, env) -> str:
    return _code_block(tokens[idx].content, "")


def _link_open(self, tokens, idx, options, env) -> str:
    t = tokens[idx]
    href = str(t.attrGet("href") or "")
    if inside := _resolve(href, env):
        t.attrSet("href", inside)
    elif href.startswith(("http://", "https://")):
        t.attrSet("target", "_blank")
        t.attrSet("rel", "noopener")
    return self.renderToken(tokens, idx, options, env)


def _image(self, tokens, idx, options, env) -> str:
    t = tokens[idx]
    src = str(t.attrGet("src") or "")
    if inside := _resolve(src, env):
        t.attrSet("src", inside)
    t.attrSet("loading", "lazy")
    return self.image(tokens, idx, options, env)


def _code_inline(self, tokens, idx, options, env) -> str:
    """`projects/acme/research/x.md` in an answer opens the file."""
    content = tokens[idx].content
    code = f"<code>{escape(content)}</code>"
    if _PATHLIKE.match(content) and (inside := _resolve(content, env)):
        return f'<a class="path-link" href="{escape(inside)}">{code}</a>'
    return code


def _table_open(self, tokens, idx, options, env) -> str:
    return '<div class="table-wrap">' + self.renderToken(tokens, idx, options, env)


def _table_close(self, tokens, idx, options, env) -> str:
    return self.renderToken(tokens, idx, options, env) + "</div>"


for _name, _fn in (
    ("fence", _fence),
    ("code_block", _indented),
    ("link_open", _link_open),
    ("image", _image),
    ("code_inline", _code_inline),
    ("table_open", _table_open),
    ("table_close", _table_close),
):
    _MD.add_render_rule(_name, _fn)


def markdown(text: str, base: str = "") -> SafeString:
    """Agent text as HTML. Raw HTML in the text is escaped, never sent as is; an HTML comment
    (a note to the agent in a template) is left out. Code is coloured, ```mermaid is a
    diagram, and paths to workspace files become links (`base`: the folder of the file shown,
    for relative links)."""
    return SafeString(_MD.render(_COMMENT.sub("", text), {"base": base}))


# Projects ------------------------------------------------------------------------------
# A project is an agent. Work done for it (by any agent) carries its agent's chip.

PROJECT_HUES = 6  # chip colours: .p0 … .p5


def project_hue(slug: str) -> int:
    return sum(slug.encode()) % PROJECT_HUES


def project_chip(agent: str) -> HtmlElement | None:
    """The chip of a project agent on work done for its project: the same colour everywhere."""
    if not agent:
        return None
    return h.Span(
        {"class": f"chip project p{project_hue(agent)}", "title": f"For the project agent {agent}"},
        agent,
    )


# The shell ---------------------------------------------------------------------------------

NAV: tuple[tuple[str, Route, str, str], ...] = (
    ("log", urls.HOME, "Log", "inbox"),
    ("chat", urls.CHAT, "Chat", "chat"),
    ("tasks", urls.TASKS, "Tasks", "tasks"),
    ("schedule", urls.SCHEDULE, "Schedule", "clock"),
    ("files", urls.MEMORY, "Files", "files"),
    ("settings", urls.SETUP, "Settings", "gear"),
)


@baked
def page(title: str, header: HtmlElement, body: HtmlElement) -> HtmlElement:
    return h.HtmlDocument(
        {"lang": "en"},
        h.Head(
            h.Meta({"charset": "utf-8"}),
            h.Meta({"name": "viewport", "content": "width=device-width, initial-scale=1"}),
            h.Title(title),
            h.Link({"rel": "stylesheet", "href": FONTS}),
            h.Link({"rel": "stylesheet", "href": STYLE_CSS}),
            h.Meta({"name": "bench-mermaid", "content": MERMAID_JS}),
            h.Link({"rel": "icon", "href": FAVICON, "type": "image/svg+xml"}),
            *[h.Script({"src": src, "defer": True}) for src in SCRIPTS],
            ModuleScript(DATASTAR_JS),
        ),
        h.Body(
            header,
            body,
            h.Output(
                {"id": "toast", "role": "status"},
                # $_undo: a URL that takes the last action back; the toast offers Undo for 8 s.
                data.signals({"_toast": "", "_undo": ""}, if_missing=True),
                data.show("$_toast"),
                data.effect(
                    "$_toast && setTimeout(() => { $_toast = ''; $_undo = '' },"
                    " $_undo ? 8000 : 4000)"
                ),
                data.on("bench-toast", "$_toast = evt.detail", window=True),
                h.Span(data.text("$_toast")),
                h.Button(
                    {"type": "button", "class": "btn small ghost toast-undo"},
                    data.show("$_undo"),
                    data.on("click", "@post($_undo); $_toast = ''; $_undo = ''"),
                    icon("back"),
                    "Undo",
                ),
            ),
        ),
    )


@dataclass(frozen=True, slots=True)
class Chrome:
    """The top bar on every page: the nav and two alerts (questions for you, broken connections)."""

    db: LiteWriter
    connections: Connections | None = None
    avatars: Avatars | None = None
    ws: Workspace | None = None

    def mic(self) -> HtmlElement | None:
        """The dictation button for a message box (and the language switch), or nothing."""
        if self.ws is None:
            return None
        try:
            d = self.ws.settings().dictation
        except WorkspaceError:
            return None
        if d.engine == "off" or (d.engine == "mac" and not system.is_mac()):
            return None  # the on-device engine is macOS only: no button that cannot work
        return h.Span(
            {"class": "mic-box"},
            h.Button(
                {
                    "type": "button",
                    "class": "mic",
                    "title": "Dictate (⌥Space) · Esc cancels",
                    "aria-label": "Dictate",
                    "aria-pressed": "false",
                    "dictate": f"{d.engine}|{','.join(d.languages)}",
                },
                data.on("click", "app.dictate.toggle(evt.currentTarget)"),
                icon("mic"),
                h.Span({"class": "mic-time", "aria-live": "polite"}),
            ),
            h.Button(
                {"type": "button", "class": "mic-lang", "title": "Dictation language"},
                data.on("click", "app.dictate.lang(evt.currentTarget)"),
                (d.languages[0] or "auto")[:2].upper(),
            )
            if len(d.languages) > 1
            else None,
        )

    def av(
        self, name: str, state: str = "idle", size: int = AV.md, label: bool = False
    ) -> HtmlElement:
        """An agent's avatar, or a plain circle before the avatars are wired. A person (a
        task's `@Name`) gets the person mark, not a bot."""
        if name.startswith("@"):
            return h.Span(
                {
                    "class": "you-mark person-mark",
                    "style": f"width: {size}px; height: {size}px",
                    "title": name[1:],
                },
                icon("user"),
            )
        if self.avatars is None:
            return h.Span({"class": "av-none"})
        return self.avatars.draw(name, state, size, label)

    def needs_you(self) -> int:
        """Questions, failed tasks not put away, and tasks for people: the tab title count."""
        return self.db.value(
            "SELECT (SELECT count(*) FROM approvals WHERE status = 'pending')"
            " + (SELECT count(*) FROM tasks WHERE status = 'failed' AND dismissed = 0"
            " AND updated > datetime('now', '-3 days'))"
            " + (SELECT count(*) FROM tasks WHERE agent LIKE '@%' AND status = 'waiting')"
        )

    def alerts(self) -> HtmlElement:
        needs = self.needs_you()
        broken = self.connections.counts()["error"] if self.connections else 0
        bell = self.db.one("SELECT id, title, text FROM notices ORDER BY id DESC LIMIT 1", _Notice)
        return h.Div(
            {"id": "alerts", "class": "alerts"},
            data.init(at.get(urls.ALERTS_LIVE.href())),
            data.signals(
                {
                    "_needs": needs,
                    # The newest notification: the tab shows it once (static/js/notify.js).
                    "_bell": {"id": bell.id, "title": bell.title, "text": bell.text}
                    if bell
                    else {"id": 0, "title": "", "text": ""},
                }
            ),
            h.A(
                {
                    "class": "pill pill-warn",
                    "href": urls.HOME.href() + "#rail",
                    "title": "Questions and failures that wait for you",
                },
                icon("ask"),
                str(needs),
                h.Span({"class": "pill-word"}, "need you"),
            )
            if needs
            else None,
            h.A(
                {
                    "class": "pill pill-bad",
                    "href": urls.SETUP.href(),
                    "title": "Connections that fail",
                },
                icon("alert"),
                str(broken),
                h.Span({"class": "pill-word"}, "broken"),
            )
            if broken
            else None,
        )

    def bar(self, active: str) -> HtmlElement:
        return h.Header(
            {"class": "topbar"},
            data.effect("app.notify.title($_needs)"),
            data.effect("app.notify.bell($_bell)"),
            h.A(
                {"class": "brand", "href": urls.HOME.href(), "aria-label": "Bench home"},
                h.Span({"class": "mark"}, "B"),
                h.Span({"class": "wordmark"}, "Bench"),
            ),
            h.Nav(
                {"aria-label": "Main"},
                *[
                    h.A(
                        classes("nav-item", {"active": key == active}),
                        {"href": route.href(), "title": name},
                        icon(glyph),
                        h.Span({"class": "nav-name"}, name),
                    )
                    for key, route, name, glyph in NAV
                ],
            ),
            h.Form(
                {
                    "class": "search-box",
                    "method": "get",
                    "action": urls.SEARCH.href(),
                    "role": "search",
                },
                icon("search"),
                h.Input(
                    {
                        "type": "search",
                        "name": "q",
                        "placeholder": "Search  /",
                        "aria-label": "Search everything",
                        "id": "search",
                    }
                ),
            ),
            h.A(
                {"class": "search-link", "href": urls.SEARCH.href(), "aria-label": "Search"},
                icon("search"),
            ),
            self.alerts(),
        )

    def shell(
        self,
        active: str,
        title: str,
        *main: HtmlElement | None,
        wide: bool = False,
    ) -> HtmlElement:
        attrs = {"id": "main", "class": "wide"} if wide else {"id": "main"}
        return page(f"{title} · Bench", self.bar(active), h.Main(attrs, *main))


# Keys in every message box: Enter sends, Shift+Enter is a new line, ⌥Space dictates.
COMPOSER_KEYS = (
    "if (evt.key === 'Enter' && !evt.shiftKey && !evt.isComposing) { evt.preventDefault();"
    " evt.target.form.requestSubmit() } else if (evt.altKey && evt.code === 'Space') {"
    " evt.preventDefault(); app.dictate.key(evt.target) }"
)


def head(title: str, lede: str = "", *actions: HtmlElement | None) -> HtmlElement:
    return h.Div(
        {"class": "page-head"},
        h.Div(h.H1(title), h.P({"class": "lede"}, lede) if lede else None),
        h.Div({"class": "head-actions"}, *actions) if any(actions) else None,
    )


def back(route_href: str, label: str) -> HtmlElement:
    return h.A({"class": "back", "href": route_href}, icon("back"), label)


def you(size: int = AV.md) -> HtmlElement:
    """The user's mark in a conversation."""
    return h.Span(
        {"class": "you-mark", "style": f"width: {size}px; height: {size}px", "aria-hidden": "true"},
        icon("user"),
    )
