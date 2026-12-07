"""Search: one box over your log, the chats, tasks and results, and the workspace files.

"What did Ana say about the budget?" finds the meeting card, the scribe's note, the task
that followed, and the decision in decisions.md.
"""

import asyncio
import os
import re
from dataclasses import dataclass
from pathlib import Path

from litewriter import LiteWriter
from stario import App, Context, Writer, classes, h
from stario.markup import HtmlElement

from app import data as db_
from app.data import Hit, thread_task_id
from app.layout import Chrome, head, icon, project_chip
from app.urls import CHAT, DM, HOME, LOG_ITEM, MEMORY, RUN, SEARCH, TASK, VIEW
from app.workspace import Workspace, WorkspaceError

KINDS = {
    "message": "Log and chat",
    "item": "What came in",
    "task": "Tasks",
    "run": "Runs",
    "file": "Files",
}
FILE_TYPES = (".md", ".txt", ".csv", ".vtt")


SKIP_DIRS = ("node_modules", "__pycache__", "venv", "site-packages", "target", "dist", "build")
MAX_INDEXED = 400_000  # characters of one file that go into the index


def scan_files(
    home: Path, known: dict[str, float]
) -> tuple[list[tuple[str, float, str, str]], list[str]]:
    """Workspace text files that changed since the index saw them, and the ones that went.
    Not hidden folders, not drop/ (its files are cards already)."""
    changed: list[tuple[str, float, str, str]] = []
    seen: set[str] = set()
    found: list[Path] = []
    for folder, dirs, files in os.walk(home):
        # Never walk into hidden folders (.bench with its worktrees and releases, .git),
        # dependencies, or drop/: a search must not read every checkout on the disk.
        top = Path(folder) == home
        dirs[:] = sorted(
            d
            for d in dirs
            if not d.startswith(".") and d not in SKIP_DIRS and not (top and d == "drop")
        )
        found += [
            Path(folder) / f
            for f in files
            if not f.startswith(".") and Path(f).suffix.lower() in FILE_TYPES
        ]
    for path in sorted(found):
        rel = path.relative_to(home)
        if not path.is_file():
            continue
        key = rel.as_posix()
        seen.add(key)
        try:
            mtime = path.stat().st_mtime
            if known.get(key) == mtime:
                continue
            body = path.read_text(errors="replace")[:MAX_INDEXED]
        except OSError:
            continue
        project = rel.parts[1] if rel.parts[0] == "projects" and len(rel.parts) > 2 else ""
        changed.append((key, mtime, project, body))
    return changed, [k for k in known if k not in seen]


async def refresh_index(ws: Workspace, db: LiteWriter) -> None:
    """Bring the file part of the search index up to date (only changed files are read)."""
    changed, gone = await asyncio.to_thread(scan_files, ws.home, db_.indexed_files(db))
    if changed or gone:
        await db.write(db_.index_files, changed, gone)


def _href(hit: Hit, db: LiteWriter) -> str:
    if hit.kind == "file":
        return (
            MEMORY.href(query={"path": hit.title})
            if hit.title.endswith(".md")
            else VIEW.href(hit.title)
        )
    if hit.kind == "run":
        return RUN.href(hit.ref)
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

    def _projects(self) -> list[str]:
        try:
            return sorted(self.ws.settings().projects)
        except WorkspaceError:
            return []

    async def show(self, c: Context, w: Writer) -> None:
        q = c.req.query.get("q", "").strip()[:200]
        kind = c.req.query.get("kind", "")
        kind = kind if kind in KINDS else ""
        project = c.req.query.get("project", "")
        projects = self._projects()
        project = project if project in projects else ""
        if q:
            await refresh_index(self.ws, self.db)
        hits = db_.search(self.db, q, project, 80, kind) if q else []
        w.html(
            self.chrome.shell(
                "",
                f"Search: {q}" if q else "Search",
                head("Search", "Everything: the log, chats, tasks, runs and files."),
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
                    h.Input({"type": "hidden", "name": "kind", "value": kind}),
                    h.Input({"type": "hidden", "name": "project", "value": project}),
                    h.Button({"type": "submit", "class": "btn"}, icon("search"), "Search"),
                ),
                render_filters(q, kind, project, projects) if q else None,
                render_results(q, hits, self.db),
            )
        )


def render_filters(q: str, kind: str, project: str, projects: list[str]) -> HtmlElement:
    """What to search in (all, or one kind) and for which project."""

    def href(**more: str) -> str:
        values = {"q": q, "kind": kind, "project": project, **more}
        return SEARCH.href(query={k: v or None for k, v in values.items()})

    return h.Div(
        {"class": "chips search-filters"},
        h.A(classes("chip-btn", {"active": not kind}), {"href": href(kind="")}, "All"),
        *[
            h.A(classes("chip-btn", {"active": k == kind}), {"href": href(kind=k)}, label)
            for k, label in KINDS.items()
        ],
        *[
            h.A(
                classes("chip-btn", {"active": p == project}),
                {"href": href(project="" if p == project else p)},
                p,
            )
            for p in projects
        ],
    )


def render_results(q: str, hits: list[Hit], db: LiteWriter) -> HtmlElement:
    if not q:
        return h.P({"class": "empty"}, "Type a few words. Every word must match.")
    if not hits:
        return h.P({"class": "empty"}, f"Nothing found for “{q}”.")
    groups: dict[str, list[HtmlElement]] = {}
    for hit in hits:
        groups.setdefault(hit.kind, []).append(
            h.Li(
                {"class": "row"},
                h.A(
                    {"href": _href(hit, db)},
                    h.Code(hit.title) if hit.kind == "file" else h.Strong(_title(hit)),
                ),
                " ",
                project_chip(hit.project),
                _snippet(hit.snippet),
            )
        )
    return h.Div(
        {"class": "results"},
        *[
            h.Section(
                h.H2(KINDS[kind], h.Span({"class": "count"}, str(len(rows)))),
                h.Ul({"class": "rows"}, *rows),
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
