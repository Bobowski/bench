"""Files: the workspace. You read and edit the same Markdown the agents read and edit."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from stario import App, Context, Writer, classes, h
from stario.datastar import SSE, at, data, read_signals
from stario.markup import HtmlElement

from app import audit, tomledit
from app.files import IMAGES
from app.layout import AV, Chrome, busy, icon, markdown
from app.urls import MEMORY, SAVE_FILE, VIEW
from app.workspace import ALWAYS_READ, MAX_FILE, Workspace, WorkspaceError

BAD_PATH = "Only .md files in agents, memory, projects, tasks or skills."
# Sidebar groups: (title, folder prefix). Projects come first, one group each; task progress
# files are on their task's page, not here.
GROUPS = (
    ("Notes", "memory/notes/"),
    ("Agents", "agents/"),
    ("Skills", "skills/"),
    ("Journal", "memory/journal/"),
)
PROJECT_NAMES = {"PROJECT.md": "Brief", "decisions.md": "Decisions", "risks.md": "Risks"}
JOURNAL_DAYS = 7


@dataclass(frozen=True, slots=True)
class MemoryPage:
    ws: Workspace
    chrome: Chrome

    def register(self, app: App) -> None:
        app.add(MEMORY, self.show)
        app.add(SAVE_FILE, self.save)

    async def show(self, c: Context, w: Writer) -> None:
        try:
            projects = {p.slug: p.name for p in self.ws.settings().projects.values()}
        except WorkspaceError:
            projects = {}
        for slug, name in projects.items():
            self.ws.ensure_project(slug, name)
        rel = c.req.query.get("path", "memory/index.md")
        path = self.ws.resolve(rel)
        text = path.read_text(errors="replace")[:MAX_FILE] if path and path.is_file() else ""
        w.html(
            self.chrome.shell(
                "files",
                "Files",
                render(
                    self.ws.files(),
                    rel,
                    path is not None,
                    path is not None and path.exists(),
                    text,
                    lambda name: self.chrome.av(name, "idle", AV.xs),
                    projects,
                    {k: self.ws.project_files(k) for k in projects},
                ),
            )
        )

    async def save(self, c: Context, w: Writer) -> None:
        s = await read_signals(c.req)
        rel, content = str(s.get("path", "")), str(s.get("content", ""))
        path = self.ws.resolve(rel)
        if path is None or path.is_dir():
            SSE(w).patch_signals({"_toast": BAD_PATH})
            return
        if len(content) > MAX_FILE:
            SSE(w).patch_signals({"_toast": "Too large to edit here."})
            return
        if rel == "bench.toml":
            try:
                await asyncio.to_thread(tomledit.write, path, content)
            except WorkspaceError as e:
                SSE(w).patch_signals({"_toast": f"Not saved: {e}"})
                return
            await self.chrome.db.write(audit.record, "settings", "bench.toml", "edited in Files")
            SSE(w).navigate(MEMORY.href(query={"path": rel}))
            return
        await asyncio.to_thread(_write, path, content)
        SSE(w).navigate(MEMORY.href(query={"path": rel}))


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".md.tmp")
    tmp.write_text(content)
    tmp.replace(path)


def _label(rel: str, prefix: str) -> str:
    name = rel.removeprefix(prefix)
    return name.removesuffix("/SKILL.md").removesuffix("/PROJECT.md").removesuffix(".md")


def _link(rel: str, label: str, active: str, mark: HtmlElement | None = None) -> HtmlElement:
    return h.A(
        classes("side-item", {"active": rel == active, "with-av": mark is not None}),
        {"href": MEMORY.href(query={"path": rel})},
        mark,
        label,
    )


def render(
    files: list[str],
    rel: str,
    allowed: bool,
    exists: bool,
    text: str,
    av: Callable[[str], HtmlElement],
    projects: dict[str, str] | None = None,
    attachments: dict[str, list[str]] | None = None,
) -> HtmlElement:
    always = [f for f in ALWAYS_READ if f in files]
    names = {
        "BENCH.md": "How Bench works",
        "memory/instructions.md": "Your rules",
        "memory/index.md": "Memory index",
    }
    side: list[HtmlElement] = [
        h.P({"class": "eyebrow"}, icon("pin"), "Read every run"),
        *[_link(f, names.get(f, f), rel) for f in always],
        _link("bench.toml", "Settings (bench.toml)", rel),
    ]
    for slug, name in (projects or {}).items():
        prefix = f"projects/{slug}/"
        mine = [f for f in files if f.startswith(prefix)]
        order = {k: i for i, k in enumerate(PROJECT_NAMES)}
        mine.sort(key=lambda f: (order.get(f.removeprefix(prefix), 9), f))
        side += [
            h.P({"class": "eyebrow"}, icon("folder"), name),
            *[
                _link(f, PROJECT_NAMES.get(f.removeprefix(prefix), _label(f, prefix)), rel)
                for f in mine
            ],
            *[
                h.A(
                    {"class": "side-file", "href": VIEW.href(f), "title": f},
                    icon("image" if Path(f).suffix.lower() in IMAGES else "file"),
                    f.removeprefix(prefix),
                )
                for f in (attachments or {}).get(slug, [])
            ],
        ]
    for title, prefix in GROUPS:
        items = [f for f in files if f.startswith(prefix)]
        if prefix == "memory/journal/":
            items = sorted(items, reverse=True)[:JOURNAL_DAYS]
        if items:
            side += [
                h.P({"class": "eyebrow"}, title),
                *[
                    _link(
                        f,
                        _label(f, prefix),
                        rel,
                        av(_label(f, prefix)) if prefix == "agents/" else None,
                    )
                    for f in items
                ],
            ]
    title = names.get(rel, rel.rsplit("/", 1)[-1].removesuffix(".md"))
    shown = text  # the editor keeps the whole file; the view shows its title once
    first, _, rest = text.partition("\n")
    if rel.endswith(".toml"):
        shown = f"```toml\n{text}\n```"
    elif first.startswith("# "):
        title, shown = first[2:].strip() or title, rest.lstrip("\n")
    return h.Div(
        {"class": "docs"},
        h.Nav(
            {"class": "sidebar", "aria-label": "Files"},
            *side,
            h.Form(
                {"method": "get", "action": MEMORY.href(), "class": "new-file"},
                h.Input(
                    {
                        "name": "path",
                        "placeholder": "memory/notes/topic.md",
                        "aria-label": "New note path",
                    }
                ),
                h.Button(
                    {
                        "type": "submit",
                        "class": "btn ghost icon-btn",
                        "aria-label": "New note",
                        "title": "New note",
                    },
                    icon("plus"),
                ),
            ),
        ),
        h.Div(
            {"class": "doc"},
            h.Div(
                {"class": "doc-head"},
                h.Div(
                    h.H1(title),
                    h.P(
                        {"class": "path"},
                        rel,
                        h.Span({"class": "tag"}, icon("pin"), "read every run")
                        if rel in ALWAYS_READ
                        else None,
                    ),
                ),
            ),
            h.Div(
                data.signals({"path": rel, "content": text, "_editing": not exists}),
                h.Div(
                    {"class": "doc-actions"},
                    h.Button(
                        {"class": "btn"},
                        data.show("!$_editing"),
                        data.on("click", "$_editing = true"),
                        "Edit",
                    ),
                ),
                h.Div(
                    {"class": "prose"},
                    data.show("!$_editing"),
                    markdown(shown, base=str(Path(rel).parent))
                    if shown.strip()
                    else h.P({"class": "muted"}, "Empty."),
                ),
                h.Form(
                    {"class": "editor"},
                    data.show("$_editing"),
                    data.on("submit", at.post(SAVE_FILE.href()), prevent=True),
                    *busy("_bsave"),
                    h.Textarea(
                        {"rows": 24, "aria-label": "Content", "spellcheck": "false"},
                        data.bind("content"),
                    ),
                    h.Div(
                        {"class": "doc-actions"},
                        h.Button({"type": "submit", "class": "btn primary"}, "Save"),
                        h.Button(
                            {"type": "button", "class": "btn ghost"},
                            data.on("click", "$_editing = false"),
                            "Cancel",
                        )
                        if exists
                        else None,
                    ),
                ),
            )
            if allowed
            else h.P({"class": "callout bad"}, icon("alert"), BAD_PATH),
        ),
    )
