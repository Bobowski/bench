"""Tasks: work handed to agents. A task has messages, subtasks, a branch, and a history of runs."""

from dataclasses import dataclass

from litewriter import LiteWriter
from stario import App, Context, Writer, classes, h
from stario.datastar import SSE, at, data, read_signals
from stario.markup import HtmlElement

from app import data as db_
from app.avatars import state_of
from app.data import (
    BOARD_CHANGES,
    TASK_CHANGES,
    Approval,
    Message,
    Run,
    Task,
    is_person,
    task_thread,
)
from app.engine import Engine
from app.layout import (
    COMPOSER_KEYS,
    Chrome,
    back,
    badge,
    head,
    icon,
    markdown,
    project_chip,
    took,
    when,
)
from app.pages.chat import agent_options, attach_button, render_message
from app.pages.output import attached_note
from app.pages.proofview import money, proof_line, render_diff, render_proof
from app.pages.rail import render_approval, render_person
from app.proof import Proof, claims
from app.text import fence_pastes
from app.urls import (
    BRANCHES,
    NEW_TASK,
    RUN,
    TASK,
    TASK_CANCEL,
    TASK_DIFF,
    TASK_DISMISS,
    TASK_DONE,
    TASK_HAND,
    TASK_LIVE,
    TASK_RETRY,
    TASK_SAY,
    TASKS,
    TASKS_LIVE,
)
from app.workspace import WORKER, Settings, Workspace, WorkspaceError

FILTERS = (
    ("open", "Open"),
    ("waiting", "Waiting"),
    ("done", "Done"),
    ("failed", "Failed"),
    ("", "All"),
)


@dataclass(frozen=True, slots=True)
class TasksPage:
    ws: Workspace
    db: LiteWriter
    engine: Engine
    chrome: Chrome

    def register(self, app: App) -> None:
        app.add(TASKS, self.show)
        app.add(TASKS_LIVE, self.list_live)
        app.add(NEW_TASK, self.new)
        app.add(TASK, self.detail)
        app.add(TASK_LIVE, self.detail_live)
        app.add(TASK_SAY, self.say)
        app.add(TASK_CANCEL, self.cancel)
        app.add(TASK_RETRY, self.retry)
        app.add(TASK_DIFF, self.diff)
        app.add(TASK_DISMISS, self.dismiss)
        app.add(TASK_HAND, self.hand)
        app.add(TASK_DONE, self.done)

    def settings(self) -> Settings | None:
        try:
            return self.ws.settings()
        except WorkspaceError:
            return None

    def listing(self, c: Context) -> HtmlElement:
        status = c.req.query.get("status", "open")
        status = status if status in dict(FILTERS) else "open"
        # ?agent=acme: that agent's tasks; for a project agent, all the work for its project.
        settings = self.settings()
        agent = c.req.query.get("agent", "")
        agent = agent if settings and agent in settings.agents else ""
        project = settings.project_of(agent) if settings else ""
        rows = db_.list_tasks(
            self.db,
            status=status,
            agent="" if project else agent,
            project=project,
            limit=200,
        )
        return render_list(status, rows, db_.child_counts(self.db), self.chrome, agent)

    async def show(self, c: Context, w: Writer) -> None:
        w.html(
            self.chrome.shell(
                "tasks",
                "Tasks",
                head(
                    "Tasks",
                    "",
                    h.A({"class": "btn", "href": BRANCHES.href()}, icon("branch"), "Branches"),
                    render_new(self.settings()),
                ),
                self.listing(c),
            )
        )

    async def list_live(self, c: Context, w: Writer) -> None:
        sse = SSE(w)
        async with self.db.watch(BOARD_CHANGES) as changes:
            async for _ in c.alive(changes):
                sse.patch_elements(self.listing(c))

    async def new(self, c: Context, w: Writer) -> None:
        signals = await read_signals(c.req)
        settings = self.settings()
        agent = str(signals.get("agent", "")).strip()
        brief = str(signals.get("brief", "")).strip()
        person = " ".join(str(signals.get("person", "")).split())[:80]
        if agent == "@":
            agent = f"@{person}" if person else ""
        if settings is None or not (agent in settings.agents or is_person(agent)) or not brief:
            SSE(w).patch_signals({"_toast": "Pick who does it and say what to do."})
            return
        title = brief.splitlines()[0][:80]
        brief = fence_pastes(brief[:100_000])
        brief += attached_note(self.ws.home, brief)
        project = settings.project_of(agent)
        task_id = await self.db.write(db_.add_task, agent, title, brief, project)
        self.engine.wake()
        SSE(w).navigate(TASK.href(task_id))

    # Detail -------------------------------------------------------------------

    def _task(self, c: Context) -> Task | None:
        raw = c.match.params["id"]
        return db_.get_task(self.db, int(raw)) if raw.isdecimal() else None

    async def view(self, task: Task) -> HtmlElement:
        thread = task_thread(task.id)
        proof = await self.engine.proof(task)
        approvals = db_.list_approvals(self.db, "pending", thread)
        return render_task(
            task,
            db_.list_messages(self.db, thread),
            approvals,
            db_.list_runs(self.db, thread, limit=20),
            self.ws.read(f"tasks/{task.id}.md"),
            db_.children(self.db, task.id),
            self.chrome,
            db_.open_descendants(self.db, task.id),
            task.id in db_.stuck_tasks(self.db),
            proof,
            claims(task.result, proof) if task.status == "done" else [],
            db_.task_cost(self.db, task.id),
        )

    async def detail(self, c: Context, w: Writer) -> None:
        task = self._task(c)
        if task is None:
            w.text("no such task", 404)
            return
        w.html(
            self.chrome.shell(
                "tasks",
                f"#{task.id} {task.title}",
                back(TASKS.href(), "Tasks"),
                await self.view(task),
            )
        )

    async def detail_live(self, c: Context, w: Writer) -> None:
        task = self._task(c)
        if task is None:
            w.empty()
            return
        sse = SSE(w)
        async with self.db.watch(TASK_CHANGES, id=task.id, thread=task_thread(task.id)) as changes:
            async for _ in c.alive(changes):
                current = db_.get_task(self.db, task.id)
                if current is None:
                    return
                sse.patch_elements(await self.view(current))

    async def say(self, c: Context, w: Writer) -> None:
        task = self._task(c)
        text = str((await read_signals(c.req)).get("note", "")).strip()
        if task is None or task.status == "cancelled" or not text:
            SSE(w).patch_signals({"_toast": "Write a message first."})
            return

        text = fence_pastes(text)

        note = attached_note(self.ws.home, text)

        await self.db.write(db_.note_task, task, text, note)
        self.engine.wake()
        SSE(w).patch_signals({"note": ""})

    async def done(self, c: Context, w: Writer) -> None:
        """A person's task: what came back goes to the agent that asked."""
        task = self._task(c)
        s = await read_signals(c.req)
        if task is None or not is_person(task.agent):
            SSE(w).patch_signals({"_toast": "Only a task for a person is marked done here."})
            return
        result = str(s.get("result", "")).strip()[:20_000]
        if not await self.engine.finish_by_hand(task.id, not s.get("failed"), result):
            SSE(w).patch_signals({"_toast": "This task is not open."})
            return
        SSE(w).patch_signals({f"_res{task.id}": "", "_toast": f"#{task.id} → {task.requested_by}"})

    async def dismiss(self, c: Context, w: Writer) -> None:
        task = self._task(c)
        if task is not None:
            await self.db.write(db_.dismiss_task, task.id)
        w.empty()

    async def hand(self, c: Context, w: Writer) -> None:
        task = self._task(c)
        settings = self.settings()
        agent = str((await read_signals(c.req)).get(f"to{task.id if task else 0}", ""))
        if task is None or settings is None or agent not in settings.agents:
            SSE(w).patch_signals({"_toast": "Pick an agent."})
            return
        new_id = await self.db.write(db_.hand_over, task.id, agent)
        self.engine.wake()
        SSE(w).patch_signals({"_toast": f"#{new_id} → {agent}"})

    async def diff(self, c: Context, w: Writer) -> None:
        task = self._task(c)
        if task is None:
            w.text("no such task", 404)
            return
        proof = await self.engine.proof(task)
        text = await self.engine.diff(task)
        w.html(
            self.chrome.shell(
                "tasks",
                f"Change of #{task.id}",
                back(TASK.href(task.id), f"#{task.id}"),
                render_diff(task, text, proof),
            )
        )

    async def retry(self, c: Context, w: Writer) -> None:
        task = self._task(c)
        if task is None or not await self.db.write(db_.retry_task, task.id):
            SSE(w).patch_signals({"_toast": "It is running or waiting: nothing to retry."})
            return
        self.engine.wake()
        SSE(w).patch_signals({"_toast": f"#{task.id} runs again."})

    async def cancel(self, c: Context, w: Writer) -> None:
        task = self._task(c)
        ids = await self.engine.cancel(task.id) if task is not None else []
        if not ids:
            SSE(w).patch_signals({"_toast": "The task is not open."})
            return
        more = f" and {len(ids) - 1} subtask(s)" if len(ids) > 1 else ""
        SSE(w).patch_signals({"_toast": f"#{ids[0]}{more} cancelled."})


def retry_button(t: Task, small: bool = False) -> HtmlElement:
    return h.Button(
        {"type": "button", "class": "btn small" if small else "btn"},
        data.on("click", at.post(TASK_RETRY.href(t.id))),
        icon("refresh"),
        "Retry",
    )


def render_row(t: Task, counts: dict[int, tuple[int, int]], ui: Chrome) -> HtmlElement:
    done, total = counts.get(t.id, (0, 0))
    return h.Li(
        {"class": "task-row"},
        badge(t.status),
        h.Div(
            h.A({"class": "title", "href": TASK.href(t.id)}, f"#{t.id} {t.title}"),
            h.P(
                {"class": "meta"},
                ui.av(t.agent, state_of(t.status), 20),
                t.agent,
                f" · from {t.requested_by}" if t.requested_by != "you" else "",
                project_chip(t.project),
                h.Span({"class": "sub-count"}, icon("tasks"), f"{done}/{total}") if total else None,
            ),
        ),
        h.Span({"class": "date", "title": t.updated}, when(t.updated)),
    )


def render_list(
    status: str,
    rows: list[Task],
    counts: dict[int, tuple[int, int]],
    ui: Chrome,
    agent: str = "",
) -> HtmlElement:
    keep = {"agent": agent or None}
    return h.Section(
        {"id": "task-list"},
        data.init(at.get(TASKS_LIVE.href(query={"status": status, **keep}))),
        h.Nav(
            {"class": "tabs", "aria-label": "Filter"},
            *[
                h.A(
                    classes({"active": key == status}),
                    {"href": TASKS.href(query={"status": key, **keep})},
                    label,
                )
                for key, label in FILTERS
            ],
            h.A(
                {"class": "filter-chip", "href": TASKS.href(query={"status": status})},
                ui.av(agent, "idle", 18),
                agent,
                h.Span({"aria-label": "Show every agent"}, " ×"),
            )
            if agent
            else None,
        ),
        h.Ul({"class": "task-rows"}, *[render_row(t, counts, ui) for t in rows])
        if rows
        else h.P(
            {"class": "empty-line"},
            f"No tasks here for {agent}." if agent else "No tasks here.",
        ),
    )


def render_new(settings: Settings | None) -> HtmlElement | None:
    if settings is None:
        return None
    return h.Details(
        {"class": "popover"},
        data.preserve_attr("open"),  # a live repaint keeps it open
        h.Summary({"class": "btn primary"}, icon("plus"), "New task"),
        h.Form(
            {"class": "card-form", "data-attach": True},
            data.signals({"agent": WORKER, "brief": "", "person": ""}),
            data.attr("data-project", "$agent"),  # a file for a project agent: its inbox
            data.on("submit", at.post(NEW_TASK.href()), prevent=True),
            h.Textarea(
                {
                    "rows": 4,
                    "placeholder": "What to do, and what done looks like",
                    "aria-label": "Task",
                },
                data.bind("brief"),
            ),
            h.Div(
                {"class": "fields"},
                h.Label(
                    "Agent",
                    h.Select(
                        data.bind("agent"),
                        *agent_options(settings),
                        h.Option({"value": "@"}, "a person…"),
                    ),
                ),
                h.Label(
                    data.show("$agent == '@'"),
                    "Who",
                    h.Input({"placeholder": "Ana"}, data.bind("person")),
                ),
            ),
            h.Div(
                {"class": "form-foot"},
                attach_button(),
                h.Span({"class": "muted small"}, "Paste or drop files into the box."),
                h.Button({"type": "submit", "class": "btn primary"}, "Start"),
            ),
        ),
    )


def render_run_row(r: Run) -> HtmlElement:
    spent = f" · {money(r.cost)}" if r.cost is not None else ""
    return h.Li(
        {"class": "mini-row"},
        badge(r.status),
        h.Div(
            h.A({"href": RUN.href(r.id)}, f"Run {r.id}"),
            h.Span(
                {"class": "muted small"},
                f" · {took(r.started, r.ended)} · {when(r.started)}{spent}",
            ),
        ),
    )


def render_subtasks(kids: list[Task], ui: Chrome) -> HtmlElement | None:
    if not kids:
        return None
    groups: dict[str, list[Task]] = {}
    for k in kids:
        groups.setdefault(k.batch, []).append(k)
    blocks: list[HtmlElement] = []
    for batch, items in groups.items():
        finished = sum(1 for k in items if k.status in ("done", "failed", "cancelled"))
        blocks.append(
            h.Div(
                {"class": "sub-group"},
                h.P({"class": "side-label"}, f"{batch}  {finished}/{len(items)}")
                if batch
                else None,
                h.Ul(
                    {"class": "rows"},
                    *[
                        h.Li(
                            {"class": "mini-row"},
                            ui.av(k.agent, state_of(k.status), 30),
                            h.Div(
                                h.A({"href": TASK.href(k.id)}, f"#{k.id} {k.title}"),
                                h.P({"class": "muted small"}, badge(k.status), " ", k.agent),
                            ),
                        )
                        for k in items
                    ],
                ),
            )
        )
    return h.Section(h.H2(icon("tasks"), "Subtasks"), *blocks)


def render_task(
    t: Task,
    messages: list[Message],
    approvals: list[Approval],
    runs: list[Run],
    progress: str,
    kids: list[Task] | None = None,
    ui: Chrome | None = None,
    below: list[int] | None = None,
    stuck: bool = False,
    proof: Proof | None = None,
    gaps: list[str] | None = None,
    cost: float | None = None,
) -> HtmlElement:
    assert ui is not None
    is_open = t.status in db_.OPEN_TASK_STATES
    also = ", ".join(f"#{i}" for i in below or [])
    ask = f"Cancel #{t.id}? It also stops {also}." if also else f"Cancel #{t.id}?"
    return h.Div(
        {"id": "task"},
        data.init(at.get(TASK_LIVE.href(t.id))),
        head(
            f"#{t.id} {t.title}",
            "",
            h.Button(
                {"class": "btn danger"},
                data.on("click", f"confirm({ask!r}) && {at.post(TASK_CANCEL.href(t.id))}"),
                {"title": ask},
                icon("stop"),
                "Cancel",
            )
            if is_open
            else None,
            retry_button(t) if t.status in ("failed", "cancelled") or stuck else None,
        ),
        h.Div(
            {"class": "chips"},
            badge(t.status),
            h.Span({"class": "chip chip-av"}, ui.av(t.agent, state_of(t.status), 22), t.agent),
            project_chip(t.project),
            h.Span({"class": "chip"}, "from ", t.requested_by),
            h.A({"class": "chip", "href": TASK.href(t.parent_id)}, f"↑ #{t.parent_id}")
            if t.parent_id
            else None,
            h.Span({"class": "chip muted", "title": t.updated}, when(t.updated)),
        ),
        h.Div(
            {"class": "task-grid"},
            h.Div(
                h.Section(
                    h.H2(icon("ask"), "Needs you"),
                    proof_line(t.id, proof),
                    h.Ul({"class": "rows"}, *[render_approval(a, ui) for a in approvals]),
                )
                if approvals
                else None,
                h.Section(
                    h.H2(icon("user"), f"For {t.agent[1:]}"),
                    h.P(
                        {"class": "muted"},
                        f"{t.requested_by} handed this to a person. Bench does not contact "
                        "them: pass the brief on, then say what came back. It goes to "
                        f"{t.requested_by} as the result.",
                    ),
                    h.Ul({"class": "rows"}, render_person(t, ui)),
                )
                if is_person(t.agent) and t.status == "waiting"
                else None,
                render_proof(t, proof, gaps or [], cost) if proof is not None else None,
                h.Section(
                    h.H2(icon("file"), "Result"),
                    h.Div(
                        {
                            "class": "prose result failed"
                            if t.status == "failed"
                            else "prose result"
                        },
                        markdown(t.result),
                    ),
                )
                if t.result
                else None,
                h.Section(
                    h.H2(icon("chat"), "Messages"),
                    h.Div({"class": "thread"}, *[render_message(m, ui) for m in messages]),
                    h.Form(
                        {"class": "composer", "data-attach": True, "data-project": t.project},
                        data.signals({"note": ""}),
                        data.on("submit", at.post(TASK_SAY.href(t.id)), prevent=True),
                        h.Textarea(
                            {
                                "rows": 2,
                                "placeholder": f"Message {t.agent}…",
                                "aria-label": f"Message {t.agent}",
                            },
                            data.bind("note"),
                            data.on("keydown", COMPOSER_KEYS),
                        ),
                        h.Div(
                            {"class": "composer-side"},
                            h.Div(
                                {"class": "composer-buttons"},
                                attach_button(),
                                ui.mic(),
                                h.Button(
                                    {"type": "submit", "class": "btn send", "aria-label": "Send"},
                                    icon("send"),
                                    h.Span({"class": "btn-word"}, "Send"),
                                ),
                            ),
                        ),
                    ),
                ),
            ),
            h.Aside(
                render_subtasks(kids or [], ui),
                h.Section(
                    h.H2(icon("branch"), "Branch"),
                    h.P(h.Code(t.branch)),
                    h.P({"class": "muted small"}, f"from {t.base[:8]}"),
                    h.P(
                        {"class": "muted small"},
                        "Worktree: ",
                        h.Code(t.workdir),
                    )
                    if t.workdir
                    else None,
                )
                if t.branch
                else None,
                h.Section(
                    h.H2(icon("file"), "Progress"),
                    h.Div({"class": "prose small"}, markdown(progress)),
                )
                if progress.strip()
                else None,
                h.Section(
                    h.H2(icon("activity"), "History"),
                    h.Ul({"class": "rows"}, *[render_run_row(r) for r in runs]),
                )
                if runs
                else None,
            ),
        ),
    )
