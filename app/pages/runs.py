"""Activity: every agent run, with its live log, its error, and its prompt."""

from dataclasses import dataclass
from typing import Any, cast

from litewriter import LiteWriter
from stario import App, Context, Relay, Writer, h
from stario.datastar import SSE, at, data, literal
from stario.json import loads
from stario.markup import HtmlElement

from app import audit
from app import data as db_
from app.audit import Entry
from app.avatars import state_of
from app.data import Run, thread_task_id
from app.engine import Engine
from app.layout import AV, Chrome, back, badge, busy, head, icon, took, when
from app.pages.proofview import money, render_steps
from app.runlog import RunView, read_run
from app.urls import (
    CHAT,
    DM,
    HOME,
    RUN,
    RUN_LIVE,
    RUN_PROMPT,
    RUN_STOP,
    RUNS,
    SETUP,
    TALK_RETRY,
    TASK,
    TASK_RETRY,
)
from app.workspace import Workspace


@dataclass(frozen=True, slots=True)
class RunsPage:
    ws: Workspace
    db: LiteWriter
    engine: Engine
    relay: Relay[str]
    chrome: Chrome

    def register(self, app: App) -> None:
        app.add(RUNS, self.show)
        app.add(RUN, self.detail)
        app.add(RUN_LIVE, self.live)
        app.add(RUN_STOP, self.stop)
        app.add(RUN_PROMPT, self.prompt)

    async def show(self, c: Context, w: Writer) -> None:
        w.html(
            self.chrome.shell(
                "settings",
                "Runs",
                back(SETUP.href(query={"tab": "activity"}), "Activity"),
                head("Runs", "Every agent run, newest first."),
                render_table(db_.list_runs(self.db, limit=150), self.chrome),
            )
        )

    def _run(self, c: Context) -> Run | None:
        raw = c.match.params["id"]
        return db_.get_run(self.db, int(raw)) if raw.isdecimal() else None

    def view(self, run: Run) -> HtmlElement:
        steps = read_run(self.ws.runs_dir / f"{run.id}.jsonl") if run.status != "running" else None
        return render_log(run, self.engine.log_lines(run.id), steps)

    async def detail(self, c: Context, w: Writer) -> None:
        run = self._run(c)
        if run is None:
            w.text("no such run", 404)
            return
        prompt = self.ws.runs_dir / f"{run.id}.prompt.md"
        text = prompt.read_text(errors="replace") if prompt.exists() else ""
        w.html(
            self.chrome.shell(
                "settings",
                f"Run {run.id}",
                back(RUNS.href(), "Runs"),
                h.Div(
                    {"class": "page-head"},
                    h.H1(
                        {"class": "with-av"},
                        self.chrome.av(run.agent, state_of(run.status), AV.lg, True),
                        f"Run {run.id} · {run.agent}",
                    ),
                ),
                self.view(run),
                render_why(run, self.rules(run), audit.entries(self.db, run_id=run.id), text),
                h.Details(
                    {"class": "prompt"},
                    h.Summary("Prompt sent to the agent"),
                    h.Pre({"class": "log"}, text or "—"),
                ),
            )
        )

    def rules(self, run: Run) -> dict[str, Any]:
        path = self.ws.runs_dir / f"{run.id}.rules.json"
        try:
            value = loads(path.read_text())
        except OSError, ValueError:
            return {}
        return cast(dict[str, Any], value) if isinstance(value, dict) else {}

    async def prompt(self, c: Context, w: Writer) -> None:
        """The prompt file of a run, as plain text."""
        run = self._run(c)
        path = self.ws.runs_dir / f"{run.id}.prompt.md" if run else None
        if path is None or not path.is_file():
            w.text("no prompt for this run", 404)
            return
        w.respond(path.read_bytes(), b"text/plain; charset=utf-8")

    async def live(self, c: Context, w: Writer) -> None:
        run = self._run(c)
        if run is None:
            w.empty()
            return
        sse = SSE(w)
        async with self.relay.subscribe(f"run.{run.id}", latest=True) as lines:
            sse.patch_elements(self.view(run))
            if run.status != "running":
                return
            async for _ in c.alive(lines):
                current = db_.get_run(self.db, run.id)
                if current is None:
                    return
                sse.patch_elements(self.view(current))
                if current.status != "running":
                    return

    async def stop(self, c: Context, w: Writer) -> None:
        run = self._run(c)
        ok = run is not None and self.engine.stop_run(run.id)
        SSE(w).patch_signals({"_toast": "Stopped." if ok else "Not running."})


def where(r: Run, cls: str = "") -> HtmlElement:
    task_id = thread_task_id(r.thread)
    if task_id is not None:
        return h.A({"href": TASK.href(task_id), "class": cls}, f"Task #{task_id}")
    if r.thread == "me":
        return h.A({"href": HOME.href(), "class": cls}, "Log")
    if r.thread.startswith("dm:"):
        return h.A({"href": DM.href(r.thread[3:]), "class": cls}, f"Chat with {r.thread[3:]}")
    return h.A({"href": CHAT.href(), "class": cls}, "Chat")


def render_table(runs: list[Run], ui: Chrome) -> HtmlElement:
    if not runs:
        return h.P({"class": "empty"}, "No runs yet.")
    return h.Div(
        {"class": "table-box"},
        h.Table(
            {"class": "table"},
            h.Thead(
                h.Tr(
                    *[
                        h.Th(x)
                        for x in ("", "Run", "Agent", "For", "Took", "Cost", "When", "Result")
                    ]
                )
            ),
            h.Tbody(
                *[
                    h.Tr(
                        h.Td(badge(r.status)),
                        h.Td(h.A({"href": RUN.href(r.id)}, str(r.id))),
                        h.Td(
                            h.Span(
                                {"class": "with-av"},
                                ui.av(r.agent, state_of(r.status), AV.sm),
                                r.agent,
                            )
                        ),
                        h.Td(where(r)),
                        h.Td({"class": "muted"}, took(r.started, r.ended)),
                        h.Td({"class": "muted"}, money(r.cost)),
                        h.Td({"class": "muted", "title": r.started}, when(r.started)),
                        h.Td({"class": "muted clip"}, r.summary[:140]),
                    )
                    for r in runs
                ]
            ),
        ),
    )


def _list(values: object) -> str:
    items = [str(v) for v in cast(list[object], values)] if isinstance(values, list) else []
    return ", ".join(items) if items else "none"


def render_why(run: Run, rules: dict[str, Any], calls: list[Entry], prompt: str) -> HtmlElement:
    """Why it did this: the prompt it got, the rules in force, and each tool call with its
    verdict and who decided."""
    facts = (
        ("Commands it may run", _list(rules.get("shell"))),
        ("May edit files", "yes" if rules.get("write") else "no"),
        ("May push", "yes" if rules.get("push") else "no"),
        ("MCP servers", _list(rules.get("mcp"))),
        ("Web hosts", _list(rules.get("fetch"))),
        (
            "Quarantine",
            "yes: it read outside content, so every fetch and MCP tool asked you"
            if rules.get("quarantine")
            else "no",
        ),
    )
    return h.Section(
        {"class": "why", "id": "why"},
        h.H2(icon("ask"), "Why it did this"),
        h.P(
            {"class": "muted small"},
            h.A({"href": RUN_PROMPT.href(run.id)}, "The prompt file")
            if prompt
            else "No prompt file.",
            f" · {len(prompt):,} characters" if prompt else "",
            f" · rules from bench.toml at the start of the run ({rules.get('provider', run.provider)})"
            if rules
            else " · the rules were not recorded for this run",
        ),
        h.Dl(
            {"class": "rules-list"},
            *[x for k, v in facts for x in (h.Dt(k), h.Dd(v))],
        )
        if rules
        else None,
        h.H2(icon("tasks"), "Tool calls"),
        h.Ul(
            {"class": "rows"},
            *[
                h.Li(
                    {"id": f"why{e.id}", "class": "status-row"},
                    badge(e.verdict or "done"),
                    h.Div(
                        h.Code({"class": "slip"}, e.target),
                        h.P(
                            {"class": "muted small"},
                            "decided by ",
                            {"you": "you", "rules": "the rules", "timeout": "no answer"}.get(
                                e.actor, e.actor
                            ),
                            f" · {e.detail}" if e.detail else "",
                        ),
                    ),
                    h.Span({"class": "when", "title": e.at}, when(e.at)),
                )
                for e in reversed(calls)
                if e.kind == "tool"
            ],
        )
        if any(e.kind == "tool" for e in calls)
        else h.P({"class": "empty"}, "No tool call asked for a decision in this run."),
    )


def retry_button(run: Run) -> HtmlElement:
    """Bench stopped during this run: run its work again (a task, or the chat's last message)."""
    task_id = thread_task_id(run.thread)
    action = (
        at.post(TASK_RETRY.href(task_id))
        if task_id is not None
        else at.post(TALK_RETRY.href(), payload=literal({"thread": run.thread, "agent": run.agent}))
    )
    return h.Button(
        {"type": "button", "class": "btn small primary"},
        data.on("click", action),
        *busy(f"_bretryrun{run.id}"),
        icon("refresh"),
        "Retry",
    )


def render_log(run: Run, lines: list[str], steps: RunView | None = None) -> HtmlElement:
    running = run.status == "running"
    detailed = steps is not None and any(s.kind == "tool" for s in steps.steps)
    return h.Section(
        {"id": "log"},
        data.init(at.get(RUN_LIVE.href(run.id))),
        h.Div(
            {"class": "chips"},
            badge(run.status),
            h.Span({"class": "chip"}, run.provider),
            where(run, "chip"),
            h.Span({"class": "chip muted"}, took(run.started, run.ended)),
            h.Span({"class": "chip muted", "title": run.started}, when(run.started)),
            h.Button(
                {"class": "btn small danger"},
                data.on("click", at.post(RUN_STOP.href(run.id))),
                *busy("_bstop"),
                icon("stop"),
                "Stop",
            )
            if running
            else None,
        ),
        h.Div(
            {"class": "callout bad"},
            icon("alert"),
            h.Span(run.summary),
            retry_button(run) if "bench stopped" in run.summary.lower() else None,
        )
        if run.status == "failed" and run.summary
        else None,
        render_steps(steps) if detailed and steps is not None else None,
        h.Details(
            {"class": "raw-log"},
            h.Summary("The log as lines"),
            h.Pre({"class": "log"}, "\n".join(lines) or "No output."),
        )
        if detailed
        else h.Pre(
            {"class": "log"},
            "\n".join(lines) or ("Waiting for output…" if running else "No output."),
        ),
    )
