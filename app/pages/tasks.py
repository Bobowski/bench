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
    AV,
    COMPOSER_KEYS,
    Chrome,
    back,
    badge,
    busy,
    head,
    icon,
    markdown,
    meta,
    project_chip,
    speech,
    took,
    when,
    you,
)
from app.pages.chat import agent_options, attach_button, composer_buttons, render_message
from app.pages.output import attached_note
from app.pages.proofview import money, render_diff, render_proof
from app.pages.rail import remind_ask_minutes, render_approval, render_ask, render_person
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
    TASK_RESTORE,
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
        app.add(TASK_RESTORE, self.restore)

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
        ids = [t.id for t in rows]
        asking = {a.task_id for a in db_.list_approvals(self.db, "pending") if a.task_id}
        return render_list(
            status,
            rows,
            db_.child_counts(self.db),
            self.chrome,
            agent,
            db_.last_words(self.db, ids),
            db_.crews(self.db, ids),
            asking,
        )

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
        messages = db_.list_messages(self.db, thread)
        asks = db_.approvals_by_id(self.db, [m.ref for m in messages if m.ref])
        # A question with no bubble in the thread (from before bubbles had one) shows at the end.
        approvals = [a for a in db_.list_approvals(self.db, "pending", thread) if a.id not in asks]
        return render_task(
            task,
            messages,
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
            asks,
            remind_ask_minutes(self.settings()),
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
            SSE(w).patch_signals({"_toast": "It runs again by itself, or it is still running."})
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
        SSE(w).patch_signals(
            {"_toast": f"#{ids[0]}{more} cancelled.", "_undo": TASK_RESTORE.href(ids[0])}
        )

    async def restore(self, c: Context, w: Writer) -> None:
        """Undo a cancel: the task goes back to queued with its thread and session."""
        task = self._task(c)
        ids = await self.db.write(db_.restore_task, task.id) if task is not None else []
        if not ids:
            SSE(w).patch_signals({"_toast": "Only a cancelled task can come back."})
            return
        self.engine.wake()
        SSE(w).patch_signals({"_toast": f"#{ids[0]} is back in the queue."})


def retry_button(t: Task, small: bool = False) -> HtmlElement:
    return h.Button(
        {"type": "button", "class": "btn small" if small else "btn"},
        data.on("click", at.post(TASK_RETRY.href(t.id))),
        *busy(f"_bretry{t.id}"),
        icon("refresh"),
        "Retry",
    )


def quote(text: str) -> str:
    """The first line of what an agent said, plain, for a one-line quote."""
    line = next((x.strip() for x in text.splitlines() if x.strip()), "")
    return line.lstrip("#>*- ").replace("**", "").replace("`", "")[:160]


def render_row(
    t: Task,
    counts: dict[int, tuple[int, int]],
    ui: Chrome,
    said: str = "",
    crew: list[db_.Crew] | None = None,
) -> HtmlElement:
    """A task in the list: the agent's face, the title, the last thing it said, the workers
    of its subtasks; the status word and the time on the right."""
    done, total = counts.get(t.id, (0, 0))
    line = quote(said or (t.result if t.status in ("done", "failed") else ""))
    return h.Li(
        {"id": f"t{t.id}", "class": "task-row"},
        ui.av(t.agent, state_of(t.status), AV.lg),
        h.Div(
            h.A({"class": "title", "href": TASK.href(t.id)}, f"#{t.id} {t.title}"),
            h.P({"class": "quote"}, f"“{line}”") if line else None,
            h.P(
                {"class": "meta"},
                h.Span(t.agent, f" · from {t.requested_by}" if t.requested_by != "you" else ""),
                project_chip(t.project),
                h.Span(
                    {"class": "sub-count", "title": "Subtasks done"},
                    h.Span(
                        {"class": "stack"},
                        *[ui.av(k.agent, state_of(k.status), AV.xs) for k in (crew or [])[:5]],
                    ),
                    f"{done}/{total}",
                )
                if total
                else None,
            ),
        ),
        h.Div(
            {"class": "task-side"},
            badge(t.status),
            h.Span({"class": "date", "title": t.updated}, when(t.updated)),
        ),
    )


GROUPS = (("needs", "Needs you"), ("running", "Running"), ("done", "Done"))


def bucket(t: Task, asking: set[int]) -> str:
    if t.status == "failed" or t.id in asking or (is_person(t.agent) and t.status == "waiting"):
        return "needs"
    return "running" if t.status in db_.OPEN_TASK_STATES else "done"


def render_list(
    status: str,
    rows: list[Task],
    counts: dict[int, tuple[int, int]],
    ui: Chrome,
    agent: str = "",
    said: dict[int, str] | None = None,
    crews: dict[int, list[db_.Crew]] | None = None,
    asking: set[int] | None = None,
) -> HtmlElement:
    keep = {"agent": agent or None}
    groups: dict[str, list[Task]] = {}
    for t in rows:
        groups.setdefault(bucket(t, asking or set()), []).append(t)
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
                {
                    "class": "chip chip-av",
                    "href": TASKS.href(query={"status": status}),
                    "title": "Show every agent",
                },
                ui.av(agent, "idle", AV.xs),
                agent,
                icon("x"),
            )
            if agent
            else None,
        ),
        *[
            h.Section(
                {"class": "task-group"},
                h.H2(
                    label,
                    h.Span(
                        {"class": "count act" if key == "needs" else "count"},
                        str(len(groups[key])),
                    ),
                ),
                h.Ul(
                    {"class": "rows"},
                    *[
                        render_row(
                            t, counts, ui, (said or {}).get(t.id, ""), (crews or {}).get(t.id)
                        )
                        for t in groups[key]
                    ],
                ),
            )
            for key, label in GROUPS
            if groups.get(key)
        ],
        None
        if rows
        else h.P(
            {"class": "empty"},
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
            *busy("_bnew"),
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
        {"id": f"run{r.id}", "class": "mini-row"},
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
                h.P({"class": "eyebrow"}, f"{batch}  {finished}/{len(items)}") if batch else None,
                h.Ul(
                    {"class": "rows"},
                    *[
                        h.Li(
                            {"id": f"sub{k.id}", "class": "mini-row"},
                            ui.av(k.agent, state_of(k.status), AV.md),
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


def render_sub(k: Task, ui: Chrome) -> HtmlElement:
    """A subtask in the parent's thread: its agent tells you how it went, with a link."""
    line = quote(k.result) if k.status in ("done", "failed") else ""
    return speech(
        ui.av(k.agent, state_of(k.status), AV.lg),
        meta(
            h.Strong(k.agent),
            h.A({"href": TASK.href(k.id)}, f"task #{k.id}"),
            badge(k.status),
        ),
        h.A({"class": "task-link", "href": TASK.href(k.id)}, k.title),
        h.P({"class": "muted"}, line) if line else None,
        key=f"sub{k.id}",
    )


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
    asks: dict[int, Approval] | None = None,
    ask_minutes: int = 15,
) -> HtmlElement:
    """A task is a conversation about one piece of work: a head that starts it (who, what,
    how it goes), the thread (the brief, the agent's updates, subtask results, questions),
    the message box, and a calm side column (proof, branch, progress, history)."""
    assert ui is not None
    kids = kids or []
    is_open = t.status in db_.OPEN_TASK_STATES
    also = ", ".join(f"#{i}" for i in below or [])
    ask = f"Cancel #{t.id}? It also stops {also}." if also else f"Cancel #{t.id}?"
    done = sum(1 for k in kids if k.status in ("done", "failed", "cancelled"))
    brief_shown = bool(messages) and messages[0].role == "you"
    person = is_person(t.agent)
    # The result is often the agent's last message already: say it once.
    said = any(m.role == "agent" and m.body.strip() == t.result.strip() for m in messages)
    asks = asks or {}
    return h.Div(
        {"id": "task"},
        data.init(at.get(TASK_LIVE.href(t.id))),
        h.Header(
            {"class": "task-head"},
            ui.av(t.agent, state_of(t.status), AV.xl),
            h.Div(
                meta(
                    h.Strong(t.agent[1:] if person else t.agent),
                    f"asked by {t.requested_by}",
                    badge(t.status),
                    h.Span({"class": "when", "title": t.updated}, when(t.updated)),
                ),
                h.H1(f"#{t.id} {t.title}"),
                h.Div(
                    {"class": "chips"},
                    project_chip(t.project),
                    h.A({"class": "chip", "href": TASK.href(t.parent_id)}, f"↑ #{t.parent_id}")
                    if t.parent_id
                    else None,
                    h.Span({"class": "chip"}, icon("branch"), h.Code(t.branch))
                    if t.branch
                    else None,
                    h.A(
                        {"class": "chip", "href": t.pr, "target": "_blank", "rel": "noopener"},
                        icon("github"),
                        f"PR #{t.pr.rsplit('/', 1)[-1]}",
                    )
                    if t.pr
                    else None,
                    h.Span({"class": "chip"}, icon("tasks"), f"{done}/{len(kids)} subtasks")
                    if kids
                    else None,
                    h.Span({"class": "chip muted"}, money(cost)) if cost is not None else None,
                ),
            ),
            h.Div(
                {"class": "head-actions"},
                h.Button(
                    {"class": "btn danger"},
                    data.on("click", f"confirm({ask!r}) && {at.post(TASK_CANCEL.href(t.id))}"),
                    {"title": ask},
                    icon("stop"),
                    "Cancel",
                )
                if is_open
                else None,
                h.Button(
                    {"type": "button", "class": "btn"},
                    data.on("click", at.post(TASK_RESTORE.href(t.id))),
                    *busy(f"_brestore{t.id}"),
                    icon("back"),
                    "Restore",
                )
                if t.status == "cancelled"
                else None,
                retry_button(t) if t.status in ("failed", "cancelled") or stuck else None,
            ),
        ),
        h.Div(
            {"class": "task-grid"},
            h.Div(
                {"class": "thread"},
                None
                if brief_shown or not t.brief.strip()
                else speech(
                    you(AV.md) if t.requested_by == "you" else ui.av(t.requested_by, "idle", AV.lg),
                    meta(
                        h.Strong("You" if t.requested_by == "you" else t.requested_by), "the brief"
                    ),
                    h.Div({"class": "prose"}, markdown(t.brief[:6000])),
                    you_side=t.requested_by == "you",
                    key="brief",
                ),
                *[
                    (
                        render_ask(asks[m.ref], ui, proof, f"m{m.id}", ask_minutes)
                        if m.role == "ask" and m.ref in asks
                        else render_message(m, ui, key=f"m{m.id}")
                    )
                    for m in messages
                    if m.role != "ask" or m.ref in asks
                ],
                *[render_sub(k, ui) for k in kids],
                speech(
                    ui.av(t.agent, state_of(t.status), AV.lg),
                    meta(
                        h.Strong(t.agent),
                        h.Span({"class": "failed"}, "failed")
                        if t.status == "failed"
                        else "the result",
                    ),
                    h.Div({"class": "prose"}, markdown(t.result)),
                    key="result",
                )
                if t.result and not person and not said
                else None,
                render_person(t, ui) if person and t.status == "waiting" else None,
                *[render_approval(a, ui, proof) for a in approvals],
                h.Form(
                    {"class": "composer", "data-attach": True, "data-project": t.project},
                    data.signals({"note": ""}),
                    data.on("submit", at.post(TASK_SAY.href(t.id)), prevent=True),
                    *busy("_bnote"),
                    h.Div(
                        {"class": "composer-row"},
                        h.Textarea(
                            {
                                "rows": 1,
                                "placeholder": f"Message {t.agent}…",
                                "aria-label": f"Message {t.agent}",
                            },
                            data.bind("note"),
                            data.on("keydown", COMPOSER_KEYS),
                        ),
                        composer_buttons(ui),
                    ),
                ),
            ),
            h.Aside(
                render_proof(t, proof, gaps or [], cost) if proof is not None else None,
                render_subtasks(kids, ui),
                h.Section(
                    h.H2(icon("branch"), "Branch"),
                    h.P(h.Code(t.branch)),
                    h.P({"class": "muted small"}, f"from {t.base[:8]}"),
                    h.P({"class": "muted small"}, "Worktree: ", h.Code(t.workdir))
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
                    {"id": "history"},
                    h.H2(icon("activity"), "History"),
                    h.Ul({"class": "rows"}, *[render_run_row(r) for r in runs]),
                )
                if runs
                else None,
            ),
        ),
    )
