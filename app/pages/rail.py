"""The rail beside the log and the chats: what needs you (questions, held answers, failed
tasks, tasks for people), your action items, and the tasks in progress. Remind me lives here
too: a log card and the rail both offer it.
"""

from datetime import datetime
from typing import cast

from stario import classes, h
from stario.datastar import at, data, literal
from stario.json import loads
from stario.markup import HtmlElement

from app import data as db_
from app.avatars import state_of
from app.data import (
    Approval,
    Task,
)
from app.layout import (
    AV,
    Chrome,
    badge,
    busy,
    icon,
    meta,
    project_chip,
    speech,
    when,
    you,
)
from app.pages.proofview import proof_line
from app.proof import Proof
from app.schedule import ScheduleError, iso, parse_when
from app.urls import (
    ACTION_DONE,
    ACTION_NEW,
    ANSWER,
    RAIL_LIVE,
    REMIND,
    TASK,
    TASK_DISMISS,
    TASK_DONE,
    TASK_HAND,
    TASK_RETRY,
    TASKS,
    UNDO_ANSWER,
)

# A permission card from before the labels were one set ("Allow") says it the new way.
REPLY_WORDS = {"allow": "Allow once"}
NO_WORDS = {"deny", "no", "reject", "stop", "cancel"}
ENTER_SENDS = (
    "if (evt.key === 'Enter' && !evt.shiftKey && !evt.isComposing) {"
    " evt.preventDefault(); evt.target.form.requestSubmit() }"
)


def _asked(a: Approval) -> list[HtmlElement]:
    """The question in the agent's words. A permission shows its command on a paper slip."""
    if a.kind == "permission" and " wants to run: " in a.question:
        command = a.question.split(" wants to run: ", 1)[1].removesuffix("?")
        return [h.P("May I run this?"), h.Code({"class": "slip"}, command)]
    return [h.P(a.question)]


def remind_ask_minutes(settings: object) -> int:
    """`ask_timeout` in whole minutes, for "no answer in 15 min"."""
    seconds = getattr(settings, "ask_timeout", 900.0)
    return max(1, int(float(seconds) // 60))


def outcome(a: Approval, ask_minutes: int = 15) -> tuple[str, str]:
    return db_.ask_outcome(a, ask_minutes)


def render_ask(
    a: Approval,
    ui: Chrome,
    proof: Proof | None = None,
    key: str = "",
    ask_minutes: int = 15,
) -> HtmlElement:
    """A question in a conversation, in place: while it waits, the yellow card with its
    replies; after, one paper bubble with the question and your answer under it."""
    if a.status == "pending":
        return render_approval(a, ui, proof, key=key)
    tone, said = outcome(a, ask_minutes)
    return speech(
        ui.av(a.agent, "idle", AV.lg),
        meta(
            h.Strong(a.agent),
            h.A({"href": TASK.href(a.task_id)}, f"task #{a.task_id}") if a.task_id else None,
            h.Span({"class": "when"}, when(a.created)),
        ),
        *_asked(a),
        h.P(classes("answered", f"t-{tone}"), icon("check" if tone == "ok" else "x"), said)
        if said
        else None,
        key=key or f"q{a.id}",
    )


def render_approval(
    a: Approval, ui: Chrome, proof: Proof | None = None, size: int = AV.lg, key: str = ""
) -> HtmlElement:
    """A question as a yellow bubble from the agent, with reply chips on your side. A chip
    answers at once; typed text needs a second press, so a stray paste or Enter never answers
    a question by accident. Both can be undone for 10 s. A question about a task with a branch
    shows what would go out. A permission comes from a run that waits for it: only its chips
    answer, with no undo."""
    options = [str(o) for o in cast(list[object], loads(a.options or "[]"))]
    dom = key or f"q{a.id}"
    key, sure, write = f"reply{a.id}", f"_sure{a.id}", f"_write{a.id}"
    send = at.post(ANSWER.href(a.id), payload=f"{{answer: ${key}}}")
    live = a.kind == "permission"
    chips = [
        h.Button(
            {"type": "button"},
            classes("reply", {"main": i == 0, "no": o.lower() in NO_WORDS and i > 0}),
            data.on("click", at.post(ANSWER.href(a.id), payload=literal({"answer": o}))),
            *busy(f"_bq{a.id}_{i}"),
            REPLY_WORDS.get(o.lower(), o[:1].upper() + o[1:]),
        )
        for i, o in enumerate(options)
    ]
    return speech(
        ui.av(a.agent, "waiting", size),
        meta(
            h.Strong(a.agent),
            h.A({"href": TASK.href(a.task_id)}, f"task #{a.task_id}") if a.task_id else None,
            "waiting for you" if live else h.Span({"class": "when"}, when(a.created)),
        ),
        *_asked(a),
        proof_line(a.task_id, proof) if a.task_id else None,
        after=[
            h.Div(
                {"class": "replies"},
                *chips,
                None
                if live
                else h.Button(
                    {"type": "button", "class": "reply write"},
                    data.on("click", f"${write} = !${write}"),
                    data.show(f"!${write}"),
                    "Write an answer…",
                ),
            ),
            None
            if live
            else h.Form(
                {"class": "reply-form"},
                data.show(f"${write}"),
                data.on(
                    "submit",
                    f"${key}.trim() && (${sure} ? {send} : (${sure} = true))",
                    prevent=True,
                ),
                h.Textarea(
                    {"rows": 1, "placeholder": "Other answer…", "aria-label": "Other answer"},
                    data.bind(key),
                    data.on("input", f"${sure} = false"),
                    data.on("keydown", ENTER_SENDS),
                ),
                h.Button(
                    {"type": "submit", "class": "reply", "aria-label": "Send answer"},
                    data.class_("main", f"${sure}"),
                    h.Span(data.show(f"!${sure}"), icon("send")),
                    h.Span(data.show(f"${sure}"), "Send"),
                ),
            ),
            None
            if live
            else h.P(
                {"class": "muted small sure"},
                data.show(f"${sure}"),
                "Press Send again to answer with this text.",
            ),
        ],
        kind="ask",
        key=dom,
        signals={key: "", sure: False, write: False},
    )


def render_held(held: db_.Held, ui: Chrome, size: int = AV.lg) -> HtmlElement:
    """Your answer, still on your side: the agent has not seen it yet, so you can take it back."""
    return speech(
        you(min(size, AV.md)),
        meta(h.Strong("You answered"), held.agent, "not seen yet"),
        h.P(held.answer[:280]),
        after=[
            h.Div(
                {"class": "replies"},
                h.Span({"class": "muted small"}, held.question[:100]),
                h.Button(
                    {"type": "button", "class": "reply quiet"},
                    data.on("click", at.post(UNDO_ANSWER.href(held.approval_id))),
                    icon("back"),
                    "Undo",
                ),
            )
        ],
        kind="held",
        you_side=True,
        key=f"h{held.approval_id}",
    )


def render_failed(t: Task, ui: Chrome, agents: list[str], size: int = AV.lg) -> HtmlElement:
    """A failed task in the agent's own words: the worried face, a red word in the meta line,
    and the replies: Retry, give it to another agent, read the log, put it away."""
    reason = next((x for x in t.result.splitlines() if x.strip()), "No reason given.")
    to = f"to{t.id}"
    others = [a for a in agents if a != t.agent]
    return speech(
        ui.av(t.agent, "failed", size),
        meta(
            h.Strong(t.agent),
            h.A({"href": TASK.href(t.id)}, f"task #{t.id}"),
            h.Span({"class": "failed"}, "failed"),
            h.Span({"class": "when"}, when(t.updated)),
        ),
        h.P("I could not finish ", h.Strong(t.title), "."),
        h.P({"class": "muted"}, reason[:220]),
        after=[
            h.Div(
                {"class": "replies"},
                h.Button(
                    {"type": "button", "class": "reply"},
                    data.on("click", at.post(TASK_RETRY.href(t.id))),
                    *busy(f"_bf{t.id}"),
                    icon("refresh"),
                    "Retry",
                ),
                h.Span(
                    {"class": "hand-inline"},
                    h.Select(
                        {"aria-label": "Another agent"},
                        data.bind(to),
                        *[h.Option({"value": a}, a) for a in others],
                    ),
                    h.Button(
                        {"type": "button", "class": "reply"},
                        data.on("click", at.post(TASK_HAND.href(t.id))),
                        "Hand over",
                    ),
                )
                if others
                else None,
                h.A({"class": "reply quiet", "href": TASK.href(t.id) + "#history"}, "Log"),
                h.Button(
                    {"type": "button", "class": "reply quiet"},
                    data.on("click", at.post(TASK_DISMISS.href(t.id))),
                    "Put away",
                ),
            )
        ],
        key=f"f{t.id}",
        signals={to: others[0] if others else t.agent},
    )


def render_task_row(t: Task, ui: Chrome, stuck: bool = False) -> HtmlElement:
    return h.Li(
        {"id": f"r{t.id}", "class": "mini-row"},
        ui.av(t.agent, state_of(t.status), AV.md),
        h.Div(
            h.A({"href": TASK.href(t.id)}, f"#{t.id} {t.title}"),
            h.P(
                h.Button(
                    {
                        "type": "button",
                        "class": "btn small",
                        "title": "Nothing will start it. Retry?",
                    },
                    data.on("click", at.post(TASK_RETRY.href(t.id))),
                    icon("refresh"),
                    "Stuck? Retry",
                )
            )
            if stuck
            else None,
            h.P(
                {"class": "muted small"},
                badge(t.status),
                " ",
                t.agent,
                " ",
                project_chip(t.project),
            ),
        ),
    )


REMIND_CHOICES = (
    ("in 1h", "In an hour"),
    ("today 17:00", "This afternoon"),
    ("tomorrow 9:00", "Tomorrow morning"),
    ("monday 9:00", "Monday morning"),
)


def due_time(choice: str) -> str | None:
    """'tomorrow 9:00' -> '2026-12-06T09:00' (local), or None."""
    if not choice:
        return None
    try:
        return iso(parse_when(choice, datetime.now()))
    except ScheduleError:
        return None


def remind_menu(text: str, project: str, source: str, link: str) -> HtmlElement:
    """Remind me…: a time, then a line in your log and on your desktop."""
    return h.Details(
        {"class": "popover"},
        data.preserve_attr("open"),
        h.Summary({"class": "btn small ghost"}, icon("bell"), "Remind me"),
        h.Div(
            {"class": "menu"},
            data.preserve_attr("style"),
            *[
                h.Button(
                    {"type": "button", "class": "menu-item"},
                    data.on(
                        "click",
                        at.post(
                            REMIND.href(),
                            payload=literal(
                                {
                                    "text": text,
                                    "project": project,
                                    "source": source,
                                    "link": link,
                                    "when": key,
                                }
                            ),
                        ),
                        "evt.target.closest('details').open = false",
                    ),
                    label,
                )
                for key, label in REMIND_CHOICES
            ],
        ),
    )


def render_actions(actions: list[db_.Action]) -> HtmlElement:
    """Your action items, the soonest due first; add one; tick one off."""
    now = datetime.now().strftime("%Y-%m-%dT%H:%M")
    today = now[:10]
    return h.Section(
        {"class": "my-actions"},
        data.signals({"_act": "", "_actdue": ""}, if_missing=True),
        h.H2(
            icon("check"),
            "My actions",
            h.Span({"class": "count"}, str(len(actions))) if actions else None,
        ),
        h.Ul(
            {"class": "rows"},
            *[
                h.Li(
                    {"id": f"a{a.id}", "class": "mini-row"},
                    h.Button(
                        {
                            "type": "button",
                            "class": "tick",
                            "aria-label": f"Done: {a.text}",
                            "title": "Done",
                        },
                        data.on("click", at.post(ACTION_DONE.href(a.id))),
                    ),
                    h.Div(
                        h.Span(a.text),
                        h.P(
                            {"class": "muted small"},
                            h.Span(
                                {
                                    "class": "due "
                                    + (
                                        "late"
                                        if a.due < now
                                        else "today"
                                        if a.due[:10] == today
                                        else ""
                                    )
                                },
                                when(a.due, local=True),
                            )
                            if a.due
                            else None,
                            " ",
                            project_chip(a.project),
                            " ",
                            h.A({"href": a.link}, a.source) if a.link and a.source else a.source,
                        ),
                    ),
                )
                for a in actions[:12]
            ],
        )
        if actions
        else None,
        h.Form(
            {"class": "inline add-action"},
            data.on("submit", at.post(ACTION_NEW.href()), prevent=True),
            h.Input(
                {"placeholder": "Add an action…", "aria-label": "New action"}, data.bind("_act")
            ),
            h.Select(
                {"aria-label": "Due"},
                data.bind("_actdue"),
                h.Option({"value": ""}, "No date"),
                *[h.Option({"value": k}, label) for k, label in REMIND_CHOICES[1:]],
            ),
        ),
    )


def render_person(t: Task, ui: Chrome, size: int = AV.lg) -> HtmlElement:
    """A task an agent handed to a person: the agent asks you to pass it on, then you say what
    came back."""
    key = f"_res{t.id}"
    return speech(
        ui.av(t.requested_by, "waiting", size),
        meta(
            h.Strong(t.requested_by),
            h.A({"href": TASK.href(t.id)}, f"task #{t.id}"),
            "waiting for you",
        ),
        h.P(h.Strong(f"For {t.agent[1:]}"), ": ", t.title),
        after=[
            h.Form(
                {"class": "reply-form"},
                data.on(
                    "submit",
                    at.post(TASK_DONE.href(t.id), payload=f"{{result: ${key}}}"),
                    prevent=True,
                ),
                *busy(f"_bdone{t.id}"),
                h.Input(
                    {"placeholder": "What came back?", "aria-label": "Result"},
                    data.bind(key),
                ),
                h.Button({"type": "submit", "class": "reply main"}, icon("check"), "Done"),
            )
        ],
        kind="ask",
        key=f"p{t.id}",
        signals={key: ""},
    )


def render_rail(
    approvals: list[Approval],
    held: list[db_.Held],
    tasks: list[Task],
    ui: Chrome,
    proofs: dict[int, Proof] | None = None,
    stuck: list[int] | None = None,
    failed: list[Task] | None = None,
    agents: list[str] | None = None,
    actions: list[db_.Action] | None = None,
    people: list[Task] | None = None,
) -> HtmlElement:
    failed = failed or []
    stuck = stuck or []
    people = people or []
    return h.Aside(
        {"id": "rail", "class": "rail"},
        data.init(at.get(RAIL_LIVE.href())),
        h.H2(
            icon("ask"),
            "Needs you",
            h.Span({"class": "count act"}, str(len(approvals) + len(failed) + len(people)))
            if approvals or failed or people
            else None,
        ),
        h.Div(
            {"class": "thread-sm"},
            *[render_held(x, ui, AV.md) for x in held],
            *[render_approval(a, ui, (proofs or {}).get(a.task_id or 0), AV.md) for a in approvals],
            *[render_failed(t, ui, agents or [], AV.md) for t in failed],
            *[render_person(t, ui, AV.md) for t in people],
        )
        if approvals or held or failed or people
        else h.P({"class": "empty"}, "✓ Nothing waits for you."),
        render_actions(actions or []),
        h.H2(icon("tasks"), "In progress", h.A({"class": "more", "href": TASKS.href()}, "All →")),
        h.Ul({"class": "rows"}, *[render_task_row(t, ui, t.id in stuck) for t in tasks])
        if tasks
        else h.P({"class": "empty"}, "Nothing running."),
    )
