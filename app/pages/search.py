"""Search: one box over your log, the chats, tasks and results, and the workspace files.

"What did Ana say about the budget?" finds the meeting card, the scribe's note, the task
that followed, and the decision in decisions.md.
"""

import asyncio
import re
from dataclasses import dataclass
from pathlib import Path

from litewriter import LiteWriter
from stario import App, Context, Writer, h
from stario.markup import HtmlElement

from app import data as db_
from app.data import Hit, thread_task_id
from app.layout import Chrome, head, icon, project_chip
from app.urls import CHAT, DM, HOME, LOG_ITEM, MEMORY, SEARCH, TASK, VIEW
from app.workspace import Workspace

KINDS = {"message": "Log and chat", "item": "What came in", "task": "Tasks", "file": "Files"}
FILE_TYPES = (".md", ".txt", ".csv", ".vtt")


@dataclass(frozen=True, slots=True)
class FileHit:
    rel: str
    snippet: str


def search_files(home: Path, text: str, project: str = "", limit: int = 30) -> list[FileHit]:
    """Workspace files that hold every word (no index: a few thousand notes read fast)."""
    words = [w for w in re.findall(r"\w+", text.lower()) if len(w) > 1]
    if not words:
        return []
    roots = [home / "projects" / project] if project else [home]
    out: list[FileHit] = []
    for root in roots:
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(home)
            if (
                not path.is_file()
                or path.suffix.lower() not in FILE_TYPES
                or any(p.startswith(".") for p in rel.parts)
                or rel.parts[0] == "drop"
            ):
                continue
            try:
                body = path.read_text(errors="replace")[:400_000]
            except OSError:
                continue
            low = body.lower()
            if all(w in low for w in words):
                at = low.find(words[0])
                start = max(0, at - 80)
                out.append(FileHit(rel.as_posix(), body[start : at + 160].replace("\n", " ")))
                if len(out) >= limit:
                    return out
    return out


def _href(hit: Hit, db: LiteWriter) -> str:
    if hit.kind == "item":
        return LOG_ITEM.href(hit.ref)
    if hit.kind == "task":
        return TASK.href(hit.ref)
    message = db_.get_message(db, hit.ref)
    thread = message.thread if message else ""
    if (tid := thread_task_id(thread)) is not None:
        return TASK.href(tid)
    if thread == "me":
        return HOME.href()
    if thread.startswith("dm:"):
        return DM.href(thread[3:])
    return CHAT.href()


def _snippet(text: str) -> HtmlElement:
    """'… the [[budget]] is …' with the matches marked."""
    parts = re.split(r"\[\[|\]\]", text)
    return h.P(
        {"class": "snippet"},
        *[h.Mark(p) if i % 2 else p for i, p in enumerate(parts) if p],
    )


@dataclass(frozen=True, slots=True)
class SearchPage:
    ws: Workspace
    db: LiteWriter
    chrome: Chrome

    def register(self, app: App) -> None:
        app.add(SEARCH, self.show)

    async def show(self, c: Context, w: Writer) -> None:
        q = c.req.query.get("q", "").strip()[:200]
        hits = db_.search(self.db, q) if q else []
        files = await asyncio.to_thread(search_files, self.ws.home, q) if q else []
        w.html(
            self.chrome.shell(
                "",
                f"Search: {q}" if q else "Search",
                head("Search", "Everything: the log, chats, tasks and files."),
                h.Form(
                    {"class": "search-page", "method": "get", "action": SEARCH.href()},
                    h.Input(
                        {
                            "type": "search",
                            "name": "q",
                            "value": q,
                            "placeholder": "What did Ana say about the budget?",
                            "aria-label": "Search",
                            "autofocus": True,
                        }
                    ),
                    h.Button({"type": "submit", "class": "btn primary"}, icon("search"), "Search"),
                ),
                render_results(q, hits, files, self.db),
            )
        )


def render_results(q: str, hits: list[Hit], files: list[FileHit], db: LiteWriter) -> HtmlElement:
    if not q:
        return h.P({"class": "muted"}, "Type a few words. Every word must match.")
    if not hits and not files:
        return h.P({"class": "empty-line"}, f"Nothing found for “{q}”.")
    groups: dict[str, list[HtmlElement]] = {}
    for hit in hits:
        groups.setdefault(hit.kind, []).append(
            h.Li(
                {"class": "hit"},
                h.A({"href": _href(hit, db)}, h.Strong(_title(hit))),
                " ",
                project_chip(hit.project),
                _snippet(hit.snippet),
            )
        )
    for f in files:
        link = MEMORY.href(query={"path": f.rel}) if f.rel.endswith(".md") else VIEW.href(f.rel)
        groups.setdefault("file", []).append(
            h.Li(
                {"class": "hit"},
                h.A({"href": link}, h.Code(f.rel)),
                h.P({"class": "snippet"}, f.snippet),
            )
        )
    return h.Div(
        {"class": "results"},
        *[
            h.Section(
                h.H2(KINDS[kind], h.Span({"class": "count"}, str(len(rows)))),
                h.Ul({"class": "hits"}, *rows),
            )
            for kind, rows in sorted(groups.items(), key=lambda kv: list(KINDS).index(kv[0]))
        ],
    )


def _title(hit: Hit) -> str:
    if hit.kind == "task":
        return f"#{hit.ref} {hit.title}"
    if hit.kind == "message":
        base = hit.title
        if (tid := thread_task_id(base)) is not None:
            return f"In task #{tid}"
        place = (
            "Log"
            if base == "me"
            else "Chat with " + (base[3:] if base.startswith("dm:") else "the lead")
        )
        return place
    return hit.title
