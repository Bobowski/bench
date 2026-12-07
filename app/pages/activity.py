"""Settings → Activity: the audit trail (each permission decision and each thing you did),
with filters and a CSV export. The list of runs is one click away (Runs)."""

from dataclasses import dataclass

from litewriter import LiteWriter
from stario import App, Context, Writer, classes, h
from stario.datastar import data
from stario.markup import HtmlElement

from app import audit
from app.audit import Entry
from app.layout import AV, Chrome, badge, icon, when
from app.urls import AUDIT_CSV, RUN, RUNS, SETUP, TASK

SINCE = (("1d", "Today"), ("7d", "7 days"), ("30d", "30 days"), ("all", "All"))
WHO = (("", "Anyone"), ("you", "You"), ("rules", "Rules"), ("timeout", "No answer"))
KIND_WORDS = {
    "tool": "Tool calls",
    "answer": "Answers",
    "cancel": "Cancels",
    "retry": "Retries",
    "undo": "Undo",
    "rollback": "Rollbacks",
    "upgrade": "Upgrades",
    "secret": "Secrets",
    "account": "Accounts",
    "settings": "Settings",
    "timer": "Timers",
    "budget": "Budgets",
    "backup": "Backups",
    "restore": "Restores",
    "hand": "Hand-overs",
}
ACTOR_WORDS = {"you": "you", "rules": "the rules", "timeout": "no answer"}


@dataclass(frozen=True, slots=True)
class Filter:
    since: str = "7d"
    kind: str = ""
    actor: str = ""
    agent: str = ""
    q: str = ""

    @classmethod
    def of(cls, c: Context) -> Filter:
        q = c.req.query
        since = q.get("since", "7d")
        kind = q.get("kind", "")
        actor = q.get("who", "")
        return cls(
            since if since in dict(SINCE) else "7d",
            kind if kind in audit.KINDS else "",
            actor if actor in dict(WHO) else "",
            q.get("agent", "").strip()[:40],
            q.get("q", "").strip()[:200],
        )

    def query(self, **more: str) -> dict[str, object]:
        values: dict[str, object] = {
            "tab": "activity",
            "since": self.since,
            "kind": self.kind or None,
            "who": self.actor or None,
            "agent": self.agent or None,
            "q": self.q or None,
        }
        values.update({k: v or None for k, v in more.items()})
        return values

    def rows(self, db: LiteWriter, limit: int = 300) -> list[Entry]:
        return audit.entries(
            db,
            since=audit.since_stamp(self.since),
            kind=self.kind,
            actor=self.actor,
            agent=self.agent,
            q=self.q,
            limit=limit,
        )


@dataclass(frozen=True, slots=True)
class ActivityPage:
    """The CSV export; the tab itself is drawn by Settings (app/pages/setup.py)."""

    db: LiteWriter

    def register(self, app: App) -> None:
        app.add(AUDIT_CSV, self.csv)

    async def csv(self, c: Context, w: Writer) -> None:
        rows = Filter.of(c).rows(self.db, limit=100_000)
        w.respond(audit.to_csv(rows).encode(), b"text/csv; charset=utf-8")


def render_entry(e: Entry, ui: Chrome) -> HtmlElement:
    """One row: the verdict (a tool call) or the kind, what, who decided, when, links."""
    mark = badge(e.verdict) if e.verdict else h.Span({"class": "badge s-muted"}, e.kind)
    who = ACTOR_WORDS.get(e.actor, e.actor)
    return h.Li(
        {"id": f"au{e.id}", "class": "status-row"},
        mark,
        h.Div(
            h.P(
                {"class": "audit-what"},
                h.Span({"class": "with-av"}, ui.av(e.agent, "idle", AV.xs), e.agent)
                if e.agent
                else None,
                " ",
                h.Code({"class": "slip"}, e.target) if e.kind == "tool" else h.Span(e.target),
            ),
            h.P(
                {"class": "muted small"},
                f"{KIND_WORDS.get(e.kind, e.kind)} · decided by {who}"
                if e.kind == "tool"
                else f"{KIND_WORDS.get(e.kind, e.kind)} · by {who}",
                f" · {e.detail}" if e.detail else "",
            ),
        ),
        h.Div(
            {"class": "row-actions"},
            h.A({"class": "chip", "href": RUN.href(e.run_id)}, f"Run {e.run_id}")
            if e.run_id
            else None,
            h.A({"class": "chip", "href": TASK.href(e.task_id)}, f"#{e.task_id}")
            if e.task_id
            else None,
            h.Span({"class": "when", "title": e.at}, when(e.at)),
        ),
    )


def render_activity(rows: list[Entry], f: Filter, agents: list[str], ui: Chrome) -> HtmlElement:
    return h.Section(
        {"class": "activity"},
        h.Div(
            {"class": "section-head"},
            h.P(
                {"class": "muted small"},
                "Each permission decision (by the rules, by you, or no answer) and each thing "
                "you did. Nothing here changes.",
            ),
            h.Div(
                {"class": "row-actions"},
                h.A({"class": "btn ghost", "href": RUNS.href()}, icon("activity"), "Runs"),
                h.A(
                    {"class": "btn ghost", "href": AUDIT_CSV.href(query=f.query(tab=""))},
                    icon("save"),
                    "CSV",
                ),
            ),
        ),
        h.Nav(
            {"class": "tabs", "aria-label": "Since"},
            *[
                h.A(
                    classes({"active": k == f.since}),
                    {"href": SETUP.href(query=f.query(since=k))},
                    label,
                )
                for k, label in SINCE
            ],
        ),
        h.Form(
            {"class": "fields audit-filters", "method": "get", "action": SETUP.href()},
            h.Input({"type": "hidden", "name": "tab", "value": "activity"}),
            h.Input({"type": "hidden", "name": "since", "value": f.since}),
            h.Label(
                "What",
                h.Select(
                    {"name": "kind"},
                    data.on("change", "evt.target.form.requestSubmit()"),
                    h.Option({"value": ""}, "Everything"),
                    *[
                        h.Option({"value": k, "selected": k == f.kind}, KIND_WORDS.get(k, k))
                        for k in audit.KINDS
                    ],
                ),
            ),
            h.Label(
                "Decided by",
                h.Select(
                    {"name": "who"},
                    data.on("change", "evt.target.form.requestSubmit()"),
                    *[h.Option({"value": k, "selected": k == f.actor}, w) for k, w in WHO],
                ),
            ),
            h.Label(
                "Agent",
                h.Select(
                    {"name": "agent"},
                    data.on("change", "evt.target.form.requestSubmit()"),
                    h.Option({"value": ""}, "All"),
                    *[h.Option({"value": a, "selected": a == f.agent}, a) for a in agents],
                ),
            ),
            h.Label(
                "Words",
                h.Input({"type": "search", "name": "q", "value": f.q, "placeholder": "npm test"}),
            ),
        ),
        h.Ul({"class": "rows"}, *[render_entry(e, ui) for e in rows])
        if rows
        else h.P({"class": "empty"}, "Nothing in this time. Pick a longer time or fewer filters."),
    )
