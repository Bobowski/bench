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
    Chrome,
    badge,
    icon,
    project_chip,
    when,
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


def render_approval(a: Approval, ui: Chrome, proof: Proof | None = None) -> HtmlElement:
    """A question card. A button answers at once; typed text needs a second press, so a stray
    paste or Enter never answers a question by accident. Both can be undone for 10 s. A
    question about a task with a branch shows what would go out: commits, changes, tests.
    A permission comes from a run that waits for it: only its buttons answer, with no undo."""
    options = [str(o) for o in cast(list[object], loads(a.options or "[]"))]
    key, sure = f"reply{a.id}", f"_sure{a.id}"
    send = at.post(ANSWER.href(a.id), payload=f"{{answer: ${key}}}")
    live = a.kind == "permission"
    return h.Li(
        classes("ask", {"permission": live}),
        data.signals({key: "", sure: False}, if_missing=True),
        h.Div(
            {"class": "row-head"},
            ui.av(a.agent, "waiting", 30),
            h.Strong(a.agent),
            h.A({"href": TASK.href(a.task_id)}, f"#{a.task_id}") if a.task_id else None,
            h.Span({"class": "muted when"}, when(a.created)),
        ),
        h.P({"class": "ask-q"}, a.question),
        proof_line(a.task_id, proof) if a.task_id else None,
        h.Div(
            {"class": "choices"},
            *[
                h.Button(
                    classes("btn", {"primary": i == 0}),
                    data.on("click", at.post(ANSWER.href(a.id), payload=literal({"answer": o}))),
                    o[:1].upper() + o[1:],
                )
                for i, o in enumerate(options)
            ],
        ),
        None
        if live
        else h.Form(
            {"class": "inline other"},
            data.on(
                "submit",
                f"${key}.trim() && (${sure} ? {send} : (${sure} = true))",
                prevent=True,
            ),
            h.Textarea(
                {"rows": 1, "placeholder": "Other answer…", "aria-label": "Other answer"},
                data.bind(key),
                data.on("input", f"${sure} = false"),
                data.on(
                    "keydown",
                    "if (evt.key === 'Enter' && !evt.shiftKey && !evt.isComposing) {"
                    " evt.preventDefault(); evt.target.form.requestSubmit() }",
                ),
            ),
            h.Button(
                {"type": "submit", "class": "btn ghost", "aria-label": "Send answer"},
                data.class_("primary", f"${sure}"),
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
    )


def render_held(held: db_.Held, ui: Chrome) -> HtmlElement:
    return h.Li(
        {"class": "ask held"},
        h.Div(
            {"class": "row-head"},
            ui.av(held.agent, "idle", 30),
            h.Span(h.Strong("You answered "), f"“{held.answer[:80]}”"),
        ),
        h.P({"class": "muted small"}, held.question[:140]),
        h.Button(
            {"type": "button", "class": "btn small"},
            data.on("click", at.post(UNDO_ANSWER.href(held.approval_id))),
            icon("back"),
            "Undo",
        ),
    )


def render_failed(t: Task, ui: Chrome, agents: list[str]) -> HtmlElement:
    """A failed task: why, and one click to Retry, give it to another agent, or read the log."""
    reason = next((x for x in t.result.splitlines() if x.strip()), "No reason given.")
    to = f"to{t.id}"
    return h.Li(
        {"class": "ask failed"},
        data.signals({to: next((a for a in agents if a != t.agent), t.agent)}, if_missing=True),
        h.Div(
            {"class": "row-head"},
            ui.av(t.agent, "failed", 30),
            h.Strong(t.agent),
            h.A({"href": TASK.href(t.id)}, f"#{t.id}"),
            badge("failed"),
            h.Span({"class": "muted when"}, when(t.updated)),
        ),
        h.P(
            {"class": "ask-q"}, h.Strong(t.title), h.Br(), h.Span({"class": "small"}, reason[:220])
        ),
        h.Div(
            {"class": "choices"},
            h.Button(
                {"type": "button", "class": "btn primary"},
                data.on("click", at.post(TASK_RETRY.href(t.id))),
                icon("refresh"),
                "Retry",
            ),
            h.Span(
                {"class": "hand-inline"},
                h.Select(
                    {"aria-label": "Another agent"},
                    data.bind(to),
                    *[h.Option({"value": a}, a) for a in agents if a != t.agent],
                ),
                h.Button(
                    {"type": "button", "class": "btn"},
                    data.on("click", at.post(TASK_HAND.href(t.id))),
                    "Hand over",
                ),
            )
            if len(agents) > 1
            else None,
            h.A({"class": "btn ghost", "href": TASK.href(t.id) + "#history"}, "Log"),
            h.Button(
                {"type": "button", "class": "btn ghost", "title": "Put it away"},
                data.on("click", at.post(TASK_DISMISS.href(t.id))),
                icon("x"),
            ),
        ),
    )


def render_task_row(t: Task, ui: Chrome, stuck: bool = False) -> HtmlElement:
    return h.Li(
        {"class": "mini-row"},
        ui.av(t.agent, state_of(t.status), 32),
        h.Div(
            h.A({"href": TASK.href(t.id)}, f"#{t.id} {t.title}"),
            h.Button(
                {"type": "button", "class": "stuck", "title": "Nothing will start it. Retry?"},
                data.on("click", at.post(TASK_RETRY.href(t.id))),
                "Stuck? Retry",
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
        h.Summary({"class": "btn small"}, icon("bell"), "Remind me"),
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
                    {"class": "action-row"},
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


def render_person(t: Task, ui: Chrome) -> HtmlElement:
    """A task an agent handed to a person: pass it on, then say what came back."""
    key = f"_res{t.id}"
    return h.Li(
        {"class": "ask person-card"},
        h.Div(
            {"class": "row-head"},
            ui.av(t.agent, "waiting", 30),
            h.Strong(f"For {t.agent[1:]}"),
            h.A({"href": TASK.href(t.id)}, f"#{t.id}"),
            h.Span({"class": "muted when"}, f"from {t.requested_by}"),
        ),
        h.P({"class": "ask-q"}, t.title),
        h.Form(
            {"class": "inline other"},
            data.signals({key: ""}, if_missing=True),
            data.on(
                "submit",
                at.post(TASK_DONE.href(t.id), payload=f"{{result: ${key}}}"),
                prevent=True,
            ),
            h.Input({"placeholder": "What came back?", "aria-label": "Result"}, data.bind(key)),
            h.Button({"type": "submit", "class": "btn small"}, icon("check"), "Done"),
        ),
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
            h.Span({"class": "count"}, str(len(approvals) + len(failed) + len(people)))
            if approvals or failed or people
            else None,
        ),
        h.Ul(
            {"class": "rows"},
            *[render_held(x, ui) for x in held],
            *[render_approval(a, ui, (proofs or {}).get(a.task_id or 0)) for a in approvals],
            *[render_failed(t, ui, agents or []) for t in failed],
            *[render_person(t, ui) for t in people],
        )
        if approvals or held or failed or people
        else h.P({"class": "muted"}, "✓ Nothing."),
        render_actions(actions or []),
        h.H2(icon("tasks"), "In progress", h.A({"class": "more", "href": TASKS.href()}, "All →")),
        h.Ul({"class": "rows"}, *[render_task_row(t, ui, t.id in stuck) for t in tasks])
        if tasks
        else h.P({"class": "muted"}, "Nothing running."),
    )
