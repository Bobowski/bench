"""How proof looks: the change of a task, Bench's own check, a run as steps."""

from urllib.parse import quote

from stario import h
from stario.datastar import data
from stario.markup import HtmlElement

from app.data import Task
from app.layout import icon, markdown
from app.proof import Proof
from app.runlog import RunView, Step
from app.urls import TASK_DIFF


def money(cost: float | None) -> str:
    return f"${cost:.2f}" if cost is not None else ""


def editor_links(path: str) -> list[HtmlElement]:
    """Open a folder in VS Code or Cursor (their URL schemes), and copy its path."""
    if not path:
        return []
    q = quote(path)
    return [
        h.A({"class": "btn small ghost", "href": f"vscode://file{q}"}, icon("code"), "VS Code"),
        h.A({"class": "btn small ghost", "href": f"cursor://file{q}"}, icon("code"), "Cursor"),
        h.Button(
            {"type": "button", "class": "btn small ghost", "title": path},
            data.on("click", f"app.rich.copy(evt.currentTarget, {path!r})"),
            icon("copy"),
            "Copy path",
        ),
    ]


def proof_line(task_id: int, p: Proof | None) -> HtmlElement | None:
    """One line on a question card: what would be pushed or merged, with a link to it."""
    if p is None or p.empty:
        return None
    return h.P(
        {"class": "proof-line"},
        icon("branch"),
        h.Span(p.line()),
        h.A({"href": TASK_DIFF.href(task_id)}, "See the change"),
        h.A({"href": p.pr, "target": "_blank", "rel": "noopener"}, "PR") if p.pr else None,
    )


def render_proof(t: Task, p: Proof, gaps: list[str], cost: float | None) -> HtmlElement | None:
    """ "Checked by Bench": git's view of the task next to what the agent says."""
    if p.empty and not gaps and cost is None and not t.branch:
        return None
    facts = [
        ("Commits", str(len(p.commits))),
        ("Changed", f"+{p.added} −{p.removed}" if p.files else "0"),
        ("Uncommitted", str(len(p.dirty))),
        ("Tests", ("passed" if p.tests[-1].ok else "FAILED") if p.tests else "not run"),
        ("Cost", money(cost) or "—"),
    ]
    checkout = f"git -C {p.repo} switch {p.branch}" if p.branch and p.repo and not p.workdir else ""
    return h.Section(
        {"class": "proof"},
        h.H2(icon("check"), "Checked by Bench"),
        *[h.P({"class": "gap"}, icon("alert"), g) for g in gaps],
        h.Dl(
            {"class": "facts"},
            *[
                h.Div(
                    {
                        "class": "fact"
                        + (" bad" if v == "FAILED" or (k == "Uncommitted" and v != "0") else "")
                    },
                    h.Dt(k),
                    h.Dd(v),
                )
                for k, v in facts
            ],
        ),
        h.A(
            {"class": "pr-badge", "href": p.pr, "target": "_blank", "rel": "noopener"},
            icon("github"),
            f"PR #{p.pr.rsplit('/', 1)[-1]}",
        )
        if p.pr
        else None,
        h.Ul(
            {"class": "commits"},
            *[
                h.Li(h.Code(c.sha), " ", c.subject, h.Span({"class": "muted"}, f" · {c.when}"))
                for c in p.commits[:12]
            ],
        )
        if p.commits
        else None,
        h.Ul(
            {"class": "files-changed"},
            *[
                h.Li(
                    h.Code(f.path),
                    h.Span({"class": "plus"}, f"+{f.added}"),
                    h.Span({"class": "minus"}, f"−{f.removed}"),
                )
                for f in p.files[:30]
            ],
        )
        if p.files
        else None,
        h.P({"class": "muted small"}, "Uncommitted: ", ", ".join(p.dirty[:8])) if p.dirty else None,
        h.Div(
            {"class": "proof-actions"},
            h.A({"class": "btn small", "href": TASK_DIFF.href(t.id)}, icon("code"), "See the diff")
            if p.files or p.dirty
            else None,
            *editor_links(p.workdir),
            h.Button(
                {"type": "button", "class": "btn small ghost", "title": checkout},
                data.on("click", f"app.rich.copy(evt.currentTarget, {checkout!r})"),
                icon("copy"),
                "Copy checkout",
            )
            if checkout
            else None,
        ),
        h.P({"class": "muted small"}, p.error) if p.error else None,
    )


def render_diff(t: Task, diff: str, p: Proof) -> HtmlElement:
    files = _split_diff(diff)
    return h.Div(
        {"class": "diff-page"},
        h.Div(
            {"class": "page-head"},
            h.Div(
                h.H1(f"#{t.id} {t.title}"),
                h.P({"class": "lede"}, f"{p.branch or 'working copy'} · {p.line()}"),
            ),
            h.Div({"class": "head-actions"}, *editor_links(p.workdir)),
        ),
        *[
            h.Details(
                {"class": "diff-file", "open": i < 12},
                h.Summary(
                    h.Code(name),
                    h.Span({"class": "plus"}, f"+{plus}"),
                    h.Span({"class": "minus"}, f"−{minus}"),
                ),
                h.Div({"class": "prose"}, markdown(f"```diff\n{body}\n```")),
            )
            for i, (name, body, plus, minus) in enumerate(files)
        ]
        if files
        else [h.P({"class": "empty-line"}, "No changes.")],
    )


def _split_diff(diff: str) -> list[tuple[str, str, int, int]]:
    out: list[tuple[str, str, int, int]] = []
    chunks = diff.split("\ndiff --git ")
    for i, chunk in enumerate(chunks):
        chunk = chunk if i == 0 else "diff --git " + chunk
        if not chunk.strip():
            continue
        first = chunk.splitlines()[0]
        name = first.split(" b/", 1)[-1] if " b/" in first else first
        lines = chunk.splitlines()
        plus = sum(1 for x in lines if x.startswith("+") and not x.startswith("+++"))
        minus = sum(1 for x in lines if x.startswith("-") and not x.startswith("---"))
        out.append((name, chunk[:200_000], plus, minus))
    return out


def render_steps(view: RunView) -> HtmlElement:
    """A finished run: what it said, each tool with its output, the edits, the cost."""
    meta = [
        x
        for x in (
            money(view.cost),
            f"{view.turns} turns" if view.turns else "",
            f"{view.tokens:,} tokens" if view.tokens else "",
            f"{len(view.files)} files edited" if view.files else "",
            f"{view.errors} tool errors" if view.errors else "",
        )
        if x
    ]
    return h.Section(
        {"class": "steps"},
        h.P({"class": "chips"}, *[h.Span({"class": "chip"}, m) for m in meta]) if meta else None,
        h.Ol({"class": "step-list"}, *[_step(s) for s in view.steps]),
    )


def _step(s: Step) -> HtmlElement:
    if s.kind == "text":
        return h.Li(
            {"class": "step text" + (" bad" if s.is_error else "")},
            h.Div({"class": "prose"}, markdown(s.summary[:6000])),
        )
    mark = "✕" if s.is_error else ("✓" if s.done else "…")
    body: list[HtmlElement | None] = [
        h.Div({"class": "prose"}, markdown(f"```diff\n{s.detail}\n```")) if s.detail else None,
        h.Pre({"class": "log"}, s.output) if s.output else None,
    ]
    head = h.Span(
        h.Span({"class": "step-mark"}, mark), h.Strong(s.name), " ", h.Code(s.summary[:240])
    )
    if not any(body):
        return h.Li({"class": "step tool" + (" bad" if s.is_error else "")}, head)
    return h.Li(
        {"class": "step tool" + (" bad" if s.is_error else "")},
        h.Details({"open": s.is_error}, h.Summary(head), *body),
    )
