"""The design system, live: every token and component, drawn by the real helpers.

Check new work against this page. It is linked from Settings → Bench and Settings → CLI, not
from the main nav. The samples are not real data: their buttons answer with a toast at most.
DESIGN-SYSTEM.md says when to use each part.
"""

from dataclasses import dataclass, fields, replace
from datetime import UTC, datetime

from stario import App, Context, Writer, h
from stario.datastar import data
from stario.markup import HtmlElement

from app.data import Approval, Crew, Held, Item, Message, Task
from app.layout import (
    AV,
    STATUS,
    Chrome,
    back,
    badge,
    busy,
    head,
    icon,
    markdown,
    meta,
    project_chip,
    you,
)
from app.pages.chat import render_item, render_message, render_task_card
from app.pages.rail import (
    remind_menu,
    render_approval,
    render_ask,
    render_failed,
    render_held,
    render_task_row,
)
from app.pages.tasks import render_row
from app.urls import DESIGN, SETUP
from app.workspace import Settings, WorkspaceError

# (token, what it is for)
COLOURS = (
    ("paper", "The page"),
    ("paper-2", "Sunken: hover, code, side panels"),
    ("paper-3", "Selected: the active item"),
    ("ink", "Text and the outline of what you press"),
    ("muted", "Secondary text"),
    ("line", "Hairline rows"),
    ("line-strong", "Passive outlines and fields"),
    ("edge", "The ink outline of a pressable"),
    ("accent", "Act now: Needs you, the primary action"),
    ("accent-soft", "A question card"),
    ("ok-soft", "Done, OK"),
    ("info-soft", "Running, checking"),
    ("warn-soft", "Waiting, check"),
    ("bad-soft", "Failed, broken"),
    ("violet-soft", "Meetings"),
    ("ok", "Text: added, passed"),
    ("info", "Text: information"),
    ("warn", "Text: a warning"),
    ("bad", "Text: removed, failed, danger"),
    ("focus", "The focus ring"),
)
TYPE = (
    ("t-3xl", "Page title", "serif"),
    ("t-2xl", "Conversation title", "serif"),
    ("t-xl", "List title", "serif"),
    ("t-lg", "Card title, lede", "serif"),
    ("t-base", "Body text", "sans"),
    ("t-md", "Secondary text, buttons", "sans"),
    ("t-sm", "Meta, chips, small buttons", "sans"),
    ("t-xs", "Badges, eyebrows, hints", "sans"),
)
SPACE = ("s0", "s1", "s2", "s3", "s4", "s5", "s6", "s7", "s8")
RADII = (("r1", "Small"), ("r2", "Controls"), ("r3", "Containers"), ("pill", "Badges, chips"))
SHADOWS = (("pop-sm", "At rest"), ("pop", "Hover"), ("pop-lg", "Floating"))
MOTION = (
    ("dur-1", "80 ms", "A press"),
    ("dur-2", "160 ms", "Hover, colour, a popover opens"),
    ("dur-3", "320 ms", "Something arrives: a toast, a new row"),
)
SAMPLE_CODE = """```python
def greet(name: str) -> str:
    return f"Hello, {name}"
```"""


def section(title: str, lede: str, *body: HtmlElement | None) -> HtmlElement:
    return h.Section(
        {"class": "ds-section", "id": title.lower().replace(" ", "-")},
        h.H2(title),
        h.P({"class": "muted"}, lede),
        *body,
    )


def row(label: str, *items: HtmlElement | str | None) -> HtmlElement:
    return h.Div({"class": "ds-row"}, h.Span({"class": "ds-label"}, label), *items)


def sample_task(status: str, task_id: int = 42, title: str = "Fix the flaky login test") -> Task:
    now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    return Task(task_id, "github", "", title, "", status, None, "you", "Exit 1.", now, now)


def render_design(ui: Chrome, agents: list[str], settings: Settings | None = None) -> HtmlElement:
    lead = agents[0] if agents else "lead"
    other = agents[1] if len(agents) > 1 else lead
    now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    question = Approval(
        9001, 42, other, "task:42", "Send the summary to the whole team?",
        '["whole team", "only Ana"]', "", "pending", now,
    )  # fmt: skip
    permission = Approval(
        9002, 42, other, "task:42", f"{other} wants to run: npm test",
        '["Allow once", "Allow for this task", "Deny"]', "", "pending", now, kind="permission",
    )  # fmt: skip
    return h.Div(
        back(SETUP.href(query={"tab": "bench"}), "Settings"),
        head(
            "Design system",
            "Bench is a conversation with your agents. Ink and paper, a little whimsy, calm "
            "enough for a whole day. Yellow means it waits for you.",
        ),
        section(
            "Conversation",
            "The agents talk in bubbles from their avatars; the face shows the state. The fill "
            "says who must act: yellow waits for you, paper is information, blue is you. You "
            "answer with reply chips on your side. No stripes, no coloured edges.",
            h.Div(
                {"class": "ds-demo messages-demo"},
                render_message(Message(1, "chat", "you", "", "What is open on **acme**?", now), ui),
                render_message(
                    Message(2, "chat", "agent", lead, "Two pull requests.\n\n" + SAMPLE_CODE, now),
                    ui,
                ),
                render_message(Message(3, "chat", "system", other, "started task #42.", now), ui),
                render_approval(question, ui),
                render_approval(permission, ui),
                render_ask(
                    replace(permission, id=9005, status="answered", answer="Allow for this task"),
                    ui,
                ),
                render_ask(replace(permission, id=9006, status="expired", by="timeout"), ui),
                render_failed(sample_task("failed", 39, "Deploy the docs"), ui, agents),
                render_held(Held(9003, other, "Which branch?", "main"), ui),
                render_task_card(sample_task("running"), {42: (1, 3)}, ui),
            ),
        ),
        section(
            "Reply chips",
            "Under a bubble, on your side. Filled ink: the likely answer. Outline: another "
            "answer. Red ink: a refusal. Dashed: write your own. Quiet: a way out.",
            h.Div(
                {"class": "replies", "style": "justify-content: flex-start"},
                h.Button({"type": "button", "class": "reply main"}, "Allow once"),
                h.Button({"type": "button", "class": "reply"}, "Allow for this task"),
                h.Button({"type": "button", "class": "reply no"}, "Deny"),
                h.Button({"type": "button", "class": "reply write"}, "Write an answer…"),
                h.Button({"type": "button", "class": "reply quiet"}, "Put away"),
                h.Button({"type": "button", "class": "reply is-busy"}, "Sending"),
            ),
        ),
        section(
            "The rail",
            "Needs you shows the same bubbles, compact.",
            h.Div(
                {"class": "thread-sm", "style": "max-width: var(--rail)"},
                render_approval(replace(permission, id=9004), ui, size=AV.md),
                render_failed(sample_task("failed", 38, "Send the brief"), ui, agents, AV.md),
            ),
        ),
        section(
            "Tasks",
            "A task is a conversation about one piece of work. Its head starts the "
            "conversation; a row shows the face, the title, the last thing said, the workers.",
            h.Div(
                {"class": "ds-demo"},
                h.Header(
                    {"class": "task-head"},
                    ui.av(other, "running", AV.xl),
                    h.Div(
                        meta(h.Strong(other), "asked by you", badge("running"), "13:15"),
                        h.H1("#42 Fix the flaky login test"),
                        h.Div(
                            {"class": "chips"},
                            h.Span({"class": "chip"}, icon("branch"), h.Code("bench/42-login")),
                            h.Span({"class": "chip"}, icon("tasks"), "1/3 subtasks"),
                        ),
                    ),
                ),
                h.Ul(
                    {"class": "rows"},
                    render_row(
                        sample_task("running"),
                        {42: (1, 3)},
                        ui,
                        "I found the race: the session cookie is set after the redirect.",
                        [
                            Crew(42, a, st)
                            for a, st in ((lead, "done"), (other, "running"), (lead, "queued"))
                        ],
                    ),
                    render_row(sample_task("done", 41, "Write the weekly report"), {}, ui),
                ),
            ),
        ),
        section(
            "Log rows",
            "What came in: an icon tile, a title, one line, quiet actions. Not a bubble: "
            "nobody said it, it arrived.",
            render_item(
                Item(
                    9,
                    "drop",
                    "meeting",
                    "standup",
                    "Ana: the budget is fine.",
                    "",
                    "",
                    "new",
                    None,
                    now,
                ),
                None,
                settings,
                ui,
            )  # fmt: skip
            if settings
            else None,
        ),
        section(
            "Colour",
            "Roles, not paint. Each token has a light and a dark value; text passes AA on "
            "paper and paper-2. Yellow is only for what needs you now.",
            h.Div(
                {"class": "ds-grid"},
                *[
                    h.Div(
                        {"class": "ds-swatch"},
                        h.Span({"style": f"background: var(--{name})"}),
                        h.Strong(role),
                        h.Code(f"--{name}"),
                    )
                    for name, role in COLOURS
                ],
            ),
        ),
        section(
            "Type",
            "IBM Plex Sans for the UI, IBM Plex Mono for code, Newsreader for titles. Weights: "
            "400 text, 500 medium, 600 strong.",
            *[
                row(
                    f"--{name}",
                    h.Span(
                        {"style": f"font: 500 var(--{name})/1.3 var(--{family})"},
                        f"{use}: the agents keep working",
                    ),
                )
                for name, use, family in TYPE
            ],
            row("--mono", h.Code("bench task new --agent github")),
        ),
        section(
            "Space and shape",
            "Space comes in 4 px steps. Three radii and a pill. A 1 px hairline for passive "
            "things, a 2 px ink outline for what you press.",
            *[
                row(f"--{s}", h.Span({"class": "ds-bar", "style": f"width: var(--{s})"}))
                for s in SPACE
            ],
            row(
                "Radii",
                *[
                    h.Span(
                        {"class": "ds-box", "style": f"border-radius: var(--{r})", "title": use},
                    )
                    for r, use in RADII
                ],
            ),
            row(
                "Shadows",
                *[
                    h.Span({"class": "ds-box", "style": f"box-shadow: var(--{s})", "title": use})
                    for s, use in SHADOWS
                ],
            ),
            row(
                "Motion",
                *[h.Span({"class": "chip"}, f"--{n} {ms} · {use}") for n, ms, use in MOTION],
            ),
        ),
        section(
            "Buttons",
            "Hover lifts a button; a press flattens its shadow. One primary (yellow) per view. "
            "Card actions are ghost buttons. A request in flight shows a spinner (busy()).",
            row(
                "Default",
                h.Button({"class": "btn"}, "Button"),
                h.Button({"class": "btn primary"}, icon("plus"), "New task"),
                h.Button({"class": "btn ghost"}, icon("refresh"), "Check now"),
                h.Button({"class": "btn danger"}, icon("stop"), "Cancel"),
                h.Button({"class": "btn", "disabled": True}, "Disabled"),
            ),
            row(
                "Small",
                h.Button({"class": "btn small"}, "Small"),
                h.Button({"class": "btn small primary"}, icon("refresh"), "Retry"),
                h.Button({"class": "btn small ghost"}, icon("hand"), "Hand to…"),
                h.Button({"class": "btn small danger"}, icon("trash"), "Remove"),
            ),
            row(
                "Icon only",
                h.Button({"class": "btn icon-btn", "aria-label": "Add"}, icon("plus")),
                h.Button({"class": "btn ghost icon-btn", "aria-label": "Attach"}, icon("clip")),
                h.Button({"class": "btn small ghost icon-btn", "aria-label": "Close"}, icon("x")),
                ui.mic(),
            ),
            row(
                "Busy",
                h.Button({"class": "btn primary is-busy"}, "Sending"),
                h.Button(
                    {"class": "btn"},
                    data.signals({"_demo": False}),
                    data.on("click", "$_demo = true; setTimeout(() => $_demo = false, 1600)"),
                    data.class_("is-busy", "$_demo"),
                    "Press me",
                ),
            ),
        ),
        section(
            "Status, chips, counts",
            "A status is badge(status): a symbol and one word, the same on every page. A chip "
            "is a fact; a link chip has the ink edge. A count is yellow only for Needs you.",
            h.Div({"class": "chips"}, *[badge(k) for k in STATUS]),
            row(
                "Chips",
                h.Span({"class": "chip"}, "fake · model"),
                h.A({"class": "chip", "href": "#"}, "↑ #12"),
                h.Span({"class": "chip chip-av"}, ui.av(lead, "idle", AV.xs), lead),
                h.Span({"class": "chip muted"}, "12:40"),
            ),
            row(
                "Projects",
                project_chip("acme"),
                *[h.Span({"class": f"chip project p{i}"}, f"p{i}") for i in range(6)],
            ),
            row(
                "Tags, counts",
                h.Strong(lead),
                h.Span({"class": "tag"}, "lead"),
                h.Span({"class": "tag"}, icon("pin"), "read every run"),
                h.Span({"class": "count"}, "4"),
                h.Span({"class": "count act"}, "2"),
            ),
            row(
                "Choice chips",
                h.Button({"class": "chip-btn active"}, "All"),
                h.Button({"class": "chip-btn"}, "Meetings"),
                h.Button({"class": "chip-btn"}, ui.av(other, "idle", AV.xs), f"@{other}"),
            ),
        ),
        section(
            "Avatars",
            "One body; the job is the hat; the eyes show the state. Six sizes (AV). Under 48 px "
            "an avatar only blinks.",
            row(
                "Sizes",
                *[ui.av(lead, "idle", getattr(AV, f.name)) for f in fields(AV)],
                you(AV.md),
            ),
            row(
                "States",
                *[
                    ui.av(other, st, AV.lg)
                    for st in ("idle", "running", "waiting", "done", "failed")
                ],
            ),
        ),
        section(
            "Cards and callouts",
            "A card is a passive panel with a hairline. A card you open has the ink edge and "
            "lifts. A callout tells a result or a problem.",
            h.Div(
                {"class": "ds-wide"},
                h.Div(
                    {"class": "card"},
                    h.Strong("A card"),
                    h.P({"class": "muted small"}, "Passive: agents, forms, a job that runs."),
                ),
                render_task_card(sample_task("running"), {42: (1, 3)}, ui),
                h.Div({"class": "callout ok"}, icon("check"), "Done: 12 tests pass."),
                h.Div({"class": "callout bad"}, icon("alert"), "The run failed: exit 1."),
                h.Div({"class": "callout warn"}, icon("alert"), "2 files are not committed."),
                h.Div({"class": "callout info"}, icon("activity"), "Checking the connections."),
            ),
        ),
        section(
            "Fields and tabs",
            "A field is a label above its input. Focus draws a blue ring, never yellow.",
            h.Div(
                {"class": "card card-form", "style": "max-width: var(--col)"},
                h.Div(
                    {"class": "fields"},
                    h.Label("Name", h.Input({"placeholder": "acme-bi"})),
                    h.Label("Agent", h.Select(h.Option("lead"), h.Option("github"))),
                ),
                h.Label("Brief", h.Textarea({"rows": 2, "placeholder": "What done looks like"})),
                h.Label({"class": "check"}, h.Input({"type": "checkbox"}), "It may edit files"),
                h.Button({"type": "button", "class": "btn primary"}, "Save"),
            ),
            h.Nav(
                {"class": "tabs", "aria-label": "Sample tabs", "style": "margin-top: var(--s5)"},
                h.A({"class": "active", "href": "#fields-and-tabs"}, "Open"),
                h.A({"href": "#fields-and-tabs"}, "Waiting"),
                h.A({"href": "#fields-and-tabs"}, "Done"),
            ),
        ),
        section(
            "Rows and tables",
            "Outside the conversation: ul.rows. status-row puts the status word first; "
            "mini-row a mark first; split-row text left and actions right.",
            h.Div(
                {"class": "ds-demo"},
                h.Ul(
                    {"class": "rows"},
                    render_task_row(sample_task("waiting", 40, "Review PR #88"), ui),
                    h.Li(
                        {"class": "split-row"},
                        h.Div(h.Strong("databricks"), h.P({"class": "muted small"}, "An add-on.")),
                        h.Button({"type": "button", "class": "btn small"}, icon("plus"), "Add"),
                    ),
                ),
                h.Div(
                    {"class": "table-box"},
                    h.Table(
                        {"class": "table"},
                        h.Thead(h.Tr(h.Th(""), h.Th("Run"), h.Th("Agent"), h.Th("Took"))),
                        h.Tbody(
                            h.Tr(h.Td(badge("ok")), h.Td("7"), h.Td(other), h.Td("42 s")),
                            h.Tr(h.Td(badge("failed")), h.Td("6"), h.Td(lead), h.Td("3 min")),
                        ),
                    ),
                ),
            ),
        ),
        section(
            "Empty, popover, toast",
            "An empty list says so in one muted line. A popover opens from a button. A toast "
            "says what happened, top right, for 4 s.",
            h.Div(
                {"class": "ds-wide"},
                h.Div({"class": "ds-demo"}, h.P({"class": "empty"}, "No tasks here.")),
                h.Div(
                    {"class": "ds-demo"},
                    h.Div(
                        {"class": "empty hero"},
                        ui.av(lead, "idle", AV.xl),
                        h.P(f"Talk to {lead}."),
                        h.P({"class": "muted"}, "The one you talk to."),
                    ),
                ),
                h.Div(
                    {"class": "ds-demo"},
                    h.Div(
                        {"class": "ds-row"},
                        remind_menu("Sample", "", "Design page", DESIGN.href()),
                        h.Button(
                            {"type": "button", "class": "btn small"},
                            data.on("click", "$_toast = 'Saved. The next runs get it.'"),
                            *busy("_bdemo_toast"),
                            "Show a toast",
                        ),
                    ),
                ),
            ),
        ),
        section(
            "Prose",
            "Agent Markdown: headings in Newsreader, lists, tables, code, diagrams.",
            h.Div(
                {"class": "prose", "style": "max-width: var(--col)"},
                markdown(
                    "## A heading\n\nA paragraph with `inline code` and a [link](https://example.com).\n\n"
                    "- one\n- two\n\n| Agent | Tasks |\n|---|---|\n| github | 3 |\n"
                ),
            ),
        ),
    )


@dataclass(frozen=True, slots=True)
class DesignPage:
    chrome: Chrome

    def register(self, app: App) -> None:
        app.add(DESIGN, self.show)

    async def show(self, c: Context, w: Writer) -> None:
        agents: list[str] = []
        settings: Settings | None = None
        if self.chrome.ws is not None:
            try:
                s = settings = self.chrome.ws.settings()
                agents = sorted(
                    (a.name for a in s.agents.values() if not a.worker),
                    key=lambda n: (n != s.lead, n),
                )
            except WorkspaceError:
                agents = []
        w.html(
            self.chrome.shell(
                "settings", "Design system", render_design(self.chrome, agents, settings)
            )
        )
