"""Files in and out: uploads, workspace files for the browser, and what you do with an answer.

- POST /upload keeps a pasted, dropped or attached file (see app/files.py) and answers with
  its link; static/js/attach.js puts the link in the message box.
- GET /files/<path> serves a workspace file read-only (never hidden folders such as .bench).
  SVG and anything that is not plain data gets a sandbox, so a file never runs code here.
- GET /view/<path> shows a file: an image, a PDF, a Word document or a mail as text, code with
  colours.
- An answer can be copied as Markdown, saved into the project, opened as a page to read or
  print, or exported as a Word document.
"""

import asyncio
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from litewriter import LiteWriter
from stario import App, Context, Writer, h
from stario.datastar import SSE
from stario.markup import HtmlElement

from app import data as db_
from app.data import Message
from app.files import (
    IMAGES,
    MAX_UPLOAD,
    content_type,
    preview,
    public,
    store_upload,
    to_docx,
)
from app.layout import Chrome, back, icon, markdown, when
from app.repos import slug as slugify
from app.urls import (
    FILES,
    MEMORY,
    MESSAGE_DOCX,
    MESSAGE_MD,
    MESSAGE_PAGE,
    MESSAGE_SAVE,
    UPLOAD,
    VIEW,
)
from app.workspace import Workspace, WorkspaceError

ATTACHED = re.compile(r"\]\(/files/([^)\s]+)\)")


def attached_note(home: Path, text: str) -> str:
    """For the agent: the real paths of the files a message links (it cannot open a URL)."""
    paths = [home / rel for rel in ATTACHED.findall(text) if public(home, rel)]
    if not paths:
        return ""
    return "\n\nAttached files (open them with your tools):\n" + "\n".join(f"- {p}" for p in paths)


@dataclass(frozen=True, slots=True)
class OutputPage:
    ws: Workspace
    db: LiteWriter
    chrome: Chrome

    def register(self, app: App) -> None:
        app.add(UPLOAD, self.upload)
        app.add(FILES, self.file)
        app.add(VIEW, self.view)
        app.add(MESSAGE_MD, self.message_md)
        app.add(MESSAGE_PAGE, self.message_page)
        app.add(MESSAGE_SAVE, self.message_save)
        app.add(MESSAGE_DOCX, self.message_docx)

    def _project_of(self, agent: str) -> str:
        """A project is an agent: the project of the agent named, or ''."""
        try:
            return self.ws.settings().project_of(agent)
        except WorkspaceError:
            return ""

    # In ---------------------------------------------------------------------------

    async def upload(self, c: Context, w: Writer) -> None:
        name = c.req.query.get("name", "file")
        project = self._project_of(c.req.query.get("project", ""))
        body = await c.req.body(max_size=MAX_UPLOAD)
        if not body:
            w.json({"error": "The file is empty."}, 400)
            return
        path = await asyncio.to_thread(store_upload, self.ws.home, name, body, project)
        rel = path.relative_to(self.ws.home).as_posix()
        w.json(
            {
                "name": path.name,
                "url": f"/files/{rel}",
                "path": str(path),
                "image": path.suffix.lower() in IMAGES,
            },
            201,
        )

    async def file(self, c: Context, w: Writer) -> None:
        path = public(self.ws.home, c.match.params["path"])
        if path is None:
            w.text("no such file", 404)
            return
        kind = content_type(path)
        # A file from an agent or from outside never runs code in Bench's pages.
        if not kind.startswith(
            ("image/png", "image/jpeg", "image/gif", "image/webp", "text/plain")
        ):
            w.headers.set(
                "content-security-policy", "sandbox; default-src 'none'; style-src 'unsafe-inline'"
            )
        w.headers.set("x-content-type-options", "nosniff")
        if c.req.query.get("download"):
            w.headers.set("content-disposition", f'attachment; filename="{path.name}"')
        w.respond(await asyncio.to_thread(path.read_bytes), kind.encode())

    async def view(self, c: Context, w: Writer) -> None:
        rel = c.match.params["path"]
        path = public(self.ws.home, rel)
        if path is None:
            w.text("no such file", 404)
            return
        w.html(
            self.chrome.shell(
                "files",
                path.name,
                render_file(rel, path),
            )
        )

    # Out ----------------------------------------------------------------------------

    def _message(self, c: Context) -> Message | None:
        raw = c.match.params["id"]
        if not raw.isdecimal():
            return None
        return db_.get_message(self.db, int(raw))

    async def message_md(self, c: Context, w: Writer) -> None:
        m = self._message(c)
        if m is None:
            w.text("no such message", 404)
            return
        w.respond(m.body.encode(), b"text/plain; charset=utf-8")

    async def message_page(self, c: Context, w: Writer) -> None:
        m = self._message(c)
        if m is None:
            w.text("no such message", 404)
            return
        w.html(self.chrome.shell("chat", _title(m), render_message_page(m)))

    async def message_save(self, c: Context, w: Writer) -> None:
        """Keep an answer as a file: in the project's reports/, or in memory/notes/."""
        m = self._message(c)
        if m is None:
            SSE(w).patch_signals({"_toast": "No such message."})
            return
        project = self._project_of(m.thread[3:]) if m.thread.startswith("dm:") else ""
        if not project and (tid := db_.thread_task_id(m.thread)) is not None:
            task = db_.get_task(self.db, tid)
            project = task.project if task else ""
        folder = f"projects/{project}/reports" if project else "memory/notes"
        name = f"{datetime.now():%Y-%m-%d}-{slugify(_title(m), 40)}.md"
        path = self.ws.home / folder / name
        n = 1
        while path.exists():
            path = self.ws.home / folder / f"{Path(name).stem}-{n}.md"
            n += 1
        text = f"# {_title(m)}\n\n_From {m.agent or 'Bench'}, {when(m.created)}._\n\n{m.body}\n"
        await asyncio.to_thread(_write, path, text)
        rel = path.relative_to(self.ws.home).as_posix()
        SSE(w).patch_signals({"_toast": f"Saved as {rel}"})

    async def message_docx(self, c: Context, w: Writer) -> None:
        m = self._message(c)
        if m is None:
            w.text("no such message", 404)
            return
        title = _title(m)
        body = await asyncio.to_thread(to_docx, m.body, title)
        w.headers.set("content-disposition", f'attachment; filename="{slugify(title, 40)}.docx"')
        w.respond(body, b"application/vnd.openxmlformats-officedocument.wordprocessingml.document")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _title(m: Message) -> str:
    """The first heading or line of an answer, as its title."""
    for line in m.body.splitlines():
        line = line.strip().lstrip("#").strip().strip("*")
        if line:
            return line[:80]
    return f"Answer {m.id}"


def message_actions(m: Message) -> HtmlElement:
    """Under an answer: Copy (Markdown), Save to the project, Open as a page, Word."""
    from stario.datastar import at, data

    return h.Div(
        {"class": "msg-actions"},
        h.Button(
            {"type": "button", "class": "btn small ghost", "title": "Copy as Markdown"},
            data.on("click", f"app.rich.copyMessage(evt.currentTarget, '{MESSAGE_MD.href(m.id)}')"),
            icon("copy"),
            "Copy",
        ),
        h.Button(
            {
                "type": "button",
                "class": "btn small ghost",
                "title": "Save as a file in the project",
            },
            data.on("click", at.post(MESSAGE_SAVE.href(m.id))),
            icon("save"),
            "Save",
        ),
        h.A(
            {
                "class": "btn small ghost",
                "href": MESSAGE_PAGE.href(m.id),
                "title": "Open as a page",
            },
            icon("out"),
            "Open",
        ),
        h.A(
            {"class": "btn small ghost", "href": MESSAGE_DOCX.href(m.id), "title": "Word document"},
            icon("file"),
            ".docx",
        ),
    )


def render_message_page(m: Message) -> HtmlElement:
    return h.Article(
        {"class": "reading"},
        h.P({"class": "muted small"}, f"{m.agent or 'Bench'} · {when(m.created)}"),
        h.Div({"class": "prose"}, markdown(m.body)),
        h.Div(
            {"class": "reading-actions"},
            h.A({"class": "btn", "href": MESSAGE_DOCX.href(m.id)}, icon("file"), "Word document"),
            h.Button(
                {"type": "button", "class": "btn ghost", "onclick": "print()"}, "Print or PDF"
            ),
        ),
    )


def render_file(rel: str, path: Path) -> HtmlElement:
    p = preview(path)
    url = FILES.href(rel)
    folder = str(Path(rel).parent)
    if p.kind == "image":
        shown: HtmlElement = h.Img({"class": "viewer-img", "src": url, "alt": path.name})
    elif p.kind == "pdf":
        shown = h.Iframe({"class": "viewer-pdf", "src": url, "title": path.name})
    elif p.kind == "markdown":
        shown = h.Div({"class": "prose viewer"}, markdown(p.text, base=folder))
    elif p.kind == "code":
        shown = h.Div({"class": "prose viewer"}, markdown(f"```{p.lang}\n{p.text}\n```"))
    elif p.kind == "text":
        shown = h.Pre({"class": "log viewer"}, p.text)
    else:
        shown = h.P(
            {"class": "viewer muted"}, "This file has no text to show. Download it to open it."
        )
    return h.Div(
        {"class": "item-page"},
        back(MEMORY.href(), "Files"),
        h.Div(
            {"class": "page-head"},
            h.Div(h.H1(path.name), h.P({"class": "lede"}, f"{rel} · {p.note}")),
            h.Div(
                {"class": "head-actions"},
                h.A({"class": "btn ghost", "href": url + "?download=1"}, icon("save"), "Download"),
                h.A(
                    {"class": "btn ghost", "href": MEMORY.href(query={"path": rel})},
                    icon("note"),
                    "Edit",
                )
                if rel.endswith(".md")
                else None,
            ),
        ),
        shown,
    )
