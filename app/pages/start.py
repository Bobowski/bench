"""The Start tab: the first hour as a checklist, each step with its status and its fix."""

from dataclasses import dataclass

from litewriter import LiteWriter
from stario import h
from stario.datastar import at, data
from stario.markup import HtmlElement

from app.connectors import Connections
from app.layout import icon
from app.urls import NOTIFY_TEST, SAY_HELLO, SETUP
from app.workspace import Settings, Workspace

IT_REQUEST = """Subject: App registration for a personal meeting-notes tool (read only)

Hello, I use a local tool (Bench) that turns my own Teams meeting transcripts into notes on
my laptop. Nothing leaves my machine except the Microsoft Graph calls below.

Could you register a public client application in Entra ID for me?
- Platform: Mobile and desktop applications, with "Allow public client flows" on (device code).
- Redirect URI: none needed.
- Delegated permissions (my own data only):
  - OnlineMeetings.Read, OnlineMeetingTranscript.Read.All (needs admin consent)
  - Calendars.Read
  - optional: Chat.Read, Mail.Read
- Please send me the Application (client) ID and the tenant ID.

Thank you!"""


@dataclass(frozen=True, slots=True)
class Step:
    key: str
    title: str
    done: bool
    detail: str
    needed: bool = True
    action: HtmlElement | None = None


def start_steps(
    ws: Workspace, db: LiteWriter, conns: Connections, s: Settings | None
) -> list[Step]:
    if s is None:
        return [Step("toml", "Fix bench.toml", False, "bench.toml has a problem: see Connections.")]
    lead = s.agents[s.lead]
    provider = s.providers[lead.provider]
    conn = conns.items.get(f"provider:{provider.name}")
    works = conn is not None and conn.status == "ok"
    talked = bool(
        db.value(
            "SELECT count(*) FROM messages WHERE role = 'agent'"
            " AND (thread = 'chat' OR thread LIKE 'chat@%')"
        )
    )
    gh = conns.items.get("source:github")
    dictation = conns.items.get("tool:dictation")
    return [
        Step(
            "provider",
            f"Your agent CLI works ({provider.kind})",
            works,
            (conn.detail if conn else "Not checked yet.")
            + ("" if works else " Connect installs it and signs you in."),
            action=h.A(
                {"class": "btn small", "href": SETUP.href(query={"tab": "connections"})},
                "Connect" if not works else "Check",
            ),
        ),
        Step(
            "hello",
            f"Say hello to {s.lead}",
            talked,
            "One message shows that the whole loop works: Bench runs the agent and its answer comes back.",
            action=h.Button(
                {"type": "button", "class": "btn small primary"},
                data.on("click", at.post(SAY_HELLO.href())),
                "Say hello",
            )
            if works and not talked
            else None,
        ),
        Step(
            "project",
            "Add an agent for your first project",
            bool(s.projects),
            "Each client or engagement gets its own agent: you talk to it about the project, and "
            "it keeps the brief, decisions and risks.",
            action=h.A(
                {"class": "btn small", "href": SETUP.href(query={"tab": "agents"})},
                "Add an agent",
            ),
        ),
        Step(
            "github",
            "GitHub",
            gh is not None and gh.status == "ok",
            gh.detail
            if gh
            else "Run `gh auth login` once; then reviews and mentions show in your log.",
            needed=False,
        ),
        Step(
            "meetings",
            "Meetings and mail",
            True,
            f"Save a Teams transcript (.vtt or .docx) or a mail (.eml) into {ws.drop_dir} "
            "(or drop/<agent>/ for one agent): the scribe writes the note and your action items. "
            "Automatic transcripts need an app registration from IT (below).",
            needed=False,
            action=h.Details(
                {"class": "it-request"},
                h.Summary("A request for IT"),
                h.Pre({"class": "log"}, IT_REQUEST),
                h.Button(
                    {"type": "button", "class": "btn small"},
                    data.on("click", f"app.rich.copy(evt.currentTarget, {IT_REQUEST!r})"),
                    icon("copy"),
                    "Copy",
                ),
            ),
        ),
        Step(
            "dictation",
            "Dictation",
            dictation is not None and dictation.status == "ok",
            dictation.detail if dictation else "Not checked yet.",
            needed=False,
        ),
        Step(
            "notify",
            "Notifications",
            s.notify.desktop or bool(s.notify.ntfy),
            "Bench tells you when a question waits, a task fails, or your work is done. "
            "1. Press Send a test. 2. If nothing shows, allow notifications for Bench in your "
            "system settings. 3. Press Allow in this browser to get them from this tab too. "
            'For your phone, set ntfy = "https://ntfy.sh/<your topic>" under [notify].',
            needed=False,
            action=h.Div(
                {"class": "row-actions"},
                h.Button(
                    {"type": "button", "class": "btn small"},
                    data.on("click", at.post(NOTIFY_TEST.href())),
                    icon("bell"),
                    "Send a test",
                ),
                h.Button(
                    {"type": "button", "class": "btn small ghost"},
                    data.on("click", "app.notify.allow(evt.currentTarget)"),
                    "Allow in this browser",
                ),
            ),
        ),
    ]


def render_start(steps: list[Step], s: Settings | None) -> HtmlElement:
    left = [x for x in steps if x.needed and not x.done]
    return h.Section(
        {"class": "start"},
        h.P(
            {"class": "lede"},
            "Three steps and Bench works for you. The rest makes it better."
            if left
            else "You are set up. The rest is optional.",
        ),
        h.Ol(
            {"class": "rows start-steps"},
            *[
                h.Li(
                    {
                        "class": "start-step"
                        + (" done" if x.done else "")
                        + ("" if x.needed else " optional")
                    },
                    h.Span({"class": "start-mark"}, "✓" if x.done else str(i + 1)),
                    h.Div(
                        h.Strong(x.title),
                        h.Span({"class": "tag"}, "optional") if not x.needed else None,
                        h.P({"class": "muted small"}, x.detail),
                        x.action if not (x.done and x.needed) else None,
                    ),
                )
                for i, x in enumerate(steps)
            ],
        ),
    )
