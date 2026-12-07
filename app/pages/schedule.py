"""Schedule: jobs that repeat, and one-off reminders. Times are local."""

from dataclasses import dataclass
from datetime import datetime

from litewriter import LiteWriter
from stario import App, Context, Writer, h
from stario.datastar import SSE, at, data, read_signals
from stario.markup import HtmlElement

from app import data as db_
from app.data import TIMER_CHANGES, Timer
from app.engine import Engine
from app.layout import Chrome, busy, head, icon, project_chip, when
from app.pages.chat import agent_options
from app.schedule import PRESETS, ScheduleError, describe, iso, next_time, parse_when
from app.urls import (
    ADD_TIMER,
    DELETE_TIMER,
    RESTORE_TIMER,
    SCHEDULE,
    SCHEDULE_LIVE,
    TOGGLE_TIMER,
)
from app.workspace import Settings, Workspace, WorkspaceError


def resolve(choice: str, custom: str) -> tuple[str, str]:
    """A preset or a custom text -> (cron, when). A custom with five fields is a cron line."""
    if choice.startswith("cron:"):
        return choice[5:], ""
    if choice.startswith("when:"):
        return "", choice[5:]
    custom = custom.strip()
    return (custom, "") if len(custom.split()) == 5 or custom.startswith("@") else ("", custom)


@dataclass(frozen=True, slots=True)
class SchedulePage:
    ws: Workspace
    db: LiteWriter
    engine: Engine
    chrome: Chrome

    def register(self, app: App) -> None:
        app.add(SCHEDULE, self.show)
        app.add(SCHEDULE_LIVE, self.live)
        app.add(ADD_TIMER, self.add)
        app.add(TOGGLE_TIMER, self.toggle)
        app.add(DELETE_TIMER, self.delete)
        app.add(RESTORE_TIMER, self.restore)

    def settings(self) -> Settings | None:
        try:
            return self.ws.settings()
        except WorkspaceError:
            return None

    def timers(self) -> list[Timer]:
        return db_.list_timers(self.db)

    def listing(self) -> HtmlElement:
        return render_list(self.timers(), db_.deleted_timers(self.db))

    async def show(self, c: Context, w: Writer) -> None:
        w.html(
            self.chrome.shell(
                "schedule",
                "Schedule",
                head("Schedule", "", render_add(self.settings())),
                self.listing(),
            )
        )

    async def live(self, c: Context, w: Writer) -> None:
        sse = SSE(w)
        async with self.db.watch(TIMER_CHANGES) as changes:
            async for _ in c.alive(changes):
                sse.patch_elements(self.listing())

    async def add(self, c: Context, w: Writer) -> None:
        s = await read_signals(c.req)
        settings = self.settings()
        agent, prompt = str(s.get("agent", "")), str(s.get("prompt", "")).strip()
        cron, whenever = resolve(str(s.get("choice", "")), str(s.get("custom", "")))
        if settings is None or agent not in settings.agents or not prompt or not (cron or whenever):
            SSE(w).patch_signals({"_toast": "Say what to do and when."})
            return
        try:
            due = next_time(cron, datetime.now()) if cron else parse_when(whenever, datetime.now())
        except ScheduleError as e:
            SSE(w).patch_signals({"_toast": str(e)})
            return
        await self.db.write(
            db_.add_timer, agent, prompt, cron, iso(due), settings.project_of(agent)
        )
        self.engine.wake()
        SSE(w).patch_signals(
            {"prompt": "", "custom": "", "_toast": f"Next: {when(iso(due), local=True)}"}
        )

    def _id(self, c: Context) -> int | None:
        raw = c.match.params["id"]
        return int(raw) if raw.isdecimal() else None

    async def toggle(self, c: Context, w: Writer) -> None:
        timer_id = self._id(c)
        timer = next((t for t in db_.list_timers(self.db) if t.id == timer_id), None)
        if timer is None:
            SSE(w).patch_signals({"_toast": "Not found."})
            return
        await self.db.write(db_.set_timer_active, timer.id, not timer.active)
        w.empty()

    async def delete(self, c: Context, w: Writer) -> None:
        timer_id = self._id(c)
        if timer_id is None or not await self.db.write(db_.delete_timer, timer_id):
            SSE(w).patch_signals({"_toast": "Not found."})
            return
        SSE(w).patch_signals(
            {"_toast": f"Timer #{timer_id} deleted.", "_undo": RESTORE_TIMER.href(timer_id)}
        )

    async def restore(self, c: Context, w: Writer) -> None:
        timer_id = self._id(c)
        if timer_id is None or not await self.db.write(db_.restore_timer, timer_id):
            SSE(w).patch_signals({"_toast": "Too late: it was deleted more than 7 days ago."})
            return
        self.engine.wake()
        SSE(w).patch_signals({"_toast": f"Timer #{timer_id} is back."})


def render_row(t: Timer) -> HtmlElement:
    return h.Li(
        {"id": f"tm{t.id}", "class": "status-row"},
        h.Span(
            {"class": "badge s-ok" if t.active else "badge s-muted"},
            icon("clock"),
            describe(t.cron) if t.cron else "Once",
        ),
        h.Div(
            h.P({"class": "title"}, t.prompt.splitlines()[0][:120] if t.prompt else ""),
            h.P(
                {"class": "meta"},
                t.agent,
                " ",
                project_chip(t.project),
                f" · last {when(t.last_fired, local=True)}" if t.last_fired else "",
            ),
        ),
        h.Div(
            {"class": "row-actions"},
            h.Span(
                {"class": "date"}, f"Next {when(t.next_due, local=True)}" if t.active else "Paused"
            ),
            h.Button(
                {
                    "class": "btn ghost icon-btn",
                    "aria-label": "Pause" if t.active else "Resume",
                    "title": "Pause" if t.active else "Resume",
                },
                data.on("click", at.post(TOGGLE_TIMER.href(t.id))),
                icon("pause" if t.active else "play"),
            ),
            h.Button(
                {"class": "btn ghost icon-btn", "aria-label": "Delete", "title": "Delete"},
                data.on("click", at.post(DELETE_TIMER.href(t.id))),
                icon("trash"),
            ),
        ),
    )


def render_deleted(gone: list[Timer]) -> HtmlElement | None:
    """Deleted in the last 7 days: each can come back."""
    if not gone:
        return None
    return h.Details(
        {"class": "deleted-timers"},
        data.preserve_attr("open"),
        h.Summary({"class": "muted small"}, f"Deleted in the last 7 days ({len(gone)})"),
        h.Ul(
            {"class": "rows"},
            *[
                h.Li(
                    {"id": f"tmd{t.id}", "class": "split-row"},
                    h.Span({"class": "muted"}, t.prompt.splitlines()[0][:120] if t.prompt else ""),
                    h.Button(
                        {"type": "button", "class": "btn small ghost"},
                        data.on("click", at.post(RESTORE_TIMER.href(t.id))),
                        *busy(f"_brt{t.id}"),
                        icon("back"),
                        "Restore",
                    ),
                )
                for t in gone
            ],
        ),
    )


def render_list(timers: list[Timer], gone: list[Timer] | None = None) -> HtmlElement:
    return h.Section(
        {"id": "timers"},
        data.init(at.get(SCHEDULE_LIVE.href())),
        h.Ul({"class": "rows"}, *[render_row(t) for t in timers])
        if timers
        else h.Div(
            {"class": "empty"},
            h.P("Nothing scheduled yet. Start from one of these:"),
            h.Div(
                {"class": "starters"},
                *[
                    h.Button(
                        {"type": "button", "class": "chip-btn"},
                        data.on(
                            "click",
                            f"$prompt = {prompt!r}; $choice = {choice!r}; $custom = {custom!r};"
                            " document.querySelector('.page-head details.popover').open = true",
                        ),
                        label,
                    )
                    for label, prompt, choice, custom in STARTERS
                ],
            ),
        ),
        render_deleted(gone or []),
    )


STARTERS = (
    (
        "Morning brief, weekdays 08:30",
        "Prepare my morning brief: today's meetings, questions that wait for me, what failed "
        "overnight, and my action items due today. One short section per project.",
        "cron:30 8 * * 1-5",
        "",
    ),
    (
        "Weekly report per project, Fridays 15:00",
        "Write the weekly partner report for each project from its decisions.md, risks.md and "
        "the tasks finished this week. Save it as projects/<slug>/reports/<year>-W<week>.md and "
        "give me one line per project.",
        "custom",
        "0 15 * * 5",
    ),
)


def render_add(settings: Settings | None) -> HtmlElement | None:
    if settings is None:
        return None
    return h.Details(
        {"class": "popover"},
        data.preserve_attr("open"),  # a live repaint keeps it open
        h.Summary({"class": "btn primary"}, icon("plus"), "New"),
        h.Form(
            {"class": "card-form"},
            data.signals(
                {
                    "agent": settings.lead,
                    "prompt": "",
                    "choice": PRESETS[0][0],
                    "custom": "",
                }
            ),
            data.on("submit", at.post(ADD_TIMER.href()), prevent=True),
            *busy("_badd"),
            h.Textarea(
                {
                    "rows": 3,
                    "placeholder": "What to do, e.g. Prepare my morning brief",
                    "aria-label": "What to do",
                },
                data.bind("prompt"),
            ),
            h.Div(
                {"class": "fields"},
                h.Label(
                    "When",
                    h.Select(
                        data.bind("choice"),
                        *[h.Option({"value": v}, label) for v, label in PRESETS],
                    ),
                ),
                h.Label(
                    data.show("$choice == 'custom'"),
                    "Custom",
                    h.Input(
                        {"placeholder": "in 2h · 2026-12-08 09:00 · 30 8 * * 1-5"},
                        data.bind("custom"),
                    ),
                ),
                h.Label("Agent", h.Select(data.bind("agent"), *agent_options(settings, False))),
            ),
            h.Button({"type": "submit", "class": "btn primary"}, "Add"),
        ),
    )
