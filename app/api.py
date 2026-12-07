"""The JSON API under /api: the `bench` CLI, the agents, and your scripts use it.

Every call sends `Authorization: Bearer <token>`. The token says who calls:

- Your owner token (in the OS keychain, or a 0600 file outside the workspace; `bench` reads
  it): the caller is you. Your scripts may name a task and a chat (`X-Bench-Task`,
  `X-Bench-Thread`).
- A run token: each agent run gets its own in BENCH_TOKEN, and it ends with the run. The
  caller is that run's agent, task and chat, from the token. Headers do not change them.

Some calls are yours only: answering a question, an upgrade without your yes, a rollback,
cancelling or retrying a task the agent did not hand out, an event or a timer for another
agent, a message in your name, testing connections, the `bench open` key. A browser page on
another site cannot read a token, so it cannot call the API.
"""

import hmac
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, cast

from litewriter import LiteWriter, Tx
from stario import App, Context, Handler, Writer
from stario.json import loads

from app import audit, configure, data, repos, urls
from app.accounts import Account, Accounts, resolve
from app.connectors import Connections
from app.data import CHAT, task_thread
from app.engine import Engine, token_digest
from app.guard import mint_open_key
from app.oauth import OAuthError
from app.prompts import external_block
from app.schedule import ScheduleError, iso, next_time, parse_when
from app.text import fence_pastes
from app.workspace import WORKER, Settings, Workspace, WorkspaceError


class BadRequest(Exception):
    """The request is wrong; the text says why. It answers 400 (or the status given)."""

    def __init__(self, text: str, status: int = 400) -> None:
        super().__init__(text)
        self.status = status


def reply(w: Writer, payload: dict[str, Any], status: int = 200) -> None:
    """JSON out: rows are dataclasses turned into dicts, which JsonValue cannot type."""
    w.json(cast(Any, payload), status)


@dataclass(frozen=True, slots=True)
class Caller:
    """Who calls the API: you (the owner token) or one agent run (its run token)."""

    agent: str  # "you" for the owner
    task_id: int | None = None
    thread: str = ""
    run_id: int | None = None
    quarantine: bool = False  # the run reads outside content: what it hands out is outside too

    @property
    def owner(self) -> bool:
        return self.agent == "you"


CALLER: ContextVar[Caller | None] = ContextVar("bench_caller", default=None)


def identify(ws: Workspace, db: LiteWriter, sent: str, headers: Any) -> Caller | None:
    """The caller of a token, or None for a wrong one. Only you may name a task or a chat in
    headers; an agent's come from its run token."""
    if not sent:
        return None
    if hmac.compare_digest(sent, ws.token()):
        raw = str(headers.get("x-bench-task", "")).strip()
        thread = str(headers.get("x-bench-thread", "")).strip()
        return Caller("you", int(raw) if raw.isdecimal() else None, thread)
    row = data.get_run_token(db, token_digest(sent))
    if row is None:
        return None
    return Caller(row.agent, row.task_id, row.thread, row.run_id, bool(row.quarantine))


def require_token(ws: Workspace, db: LiteWriter):
    def middleware(inner: Handler) -> Handler:
        async def handler(c: Context, w: Writer) -> None:
            sent = c.req.headers.get("authorization", "").removeprefix("Bearer ").strip()
            caller = identify(ws, db, sent, c.req.headers)
            if caller is None:
                reply(w, {"error": "missing or wrong token (run `bench open` once)"}, 401)
                return
            CALLER.set(caller)
            await inner(c, w)

        return handler

    return middleware


def _who(c: Context) -> Caller:
    caller = CALLER.get()
    if caller is None:  # the middleware sets it on every /api route
        raise BadRequest("missing or wrong token", 401)
    return caller


def _owner(c: Context, what: str) -> Caller:
    caller = _who(c)
    if not caller.owner:
        raise BadRequest(f"only the user may {what}; an agent asks with `bench ask`", 403)
    return caller


async def _body(c: Context) -> dict[str, Any]:
    raw = await c.req.body()
    if not raw:
        return {}
    try:
        value = loads(raw)
    except ValueError as e:
        raise BadRequest("the body is not JSON") from e
    if not isinstance(value, dict):
        raise BadRequest("the body must be a JSON object")
    return cast(dict[str, Any], value)


def _text(body: dict[str, Any], key: str, required: bool = True, limit: int = 100_000) -> str:
    value = body.get(key, "")
    if not isinstance(value, str):
        raise BadRequest(f"{key} must be a string")
    value = value.strip()
    if required and not value:
        raise BadRequest(f"{key} is required")
    if len(value) > limit:
        raise BadRequest(f"{key} is longer than {limit} characters")
    return value


def _caller(c: Context) -> tuple[str, int | None]:
    """The agent that calls (or 'you') and the task it works on: from the token."""
    caller = _who(c)
    return caller.agent, caller.task_id


def _id(c: Context) -> int:
    raw = c.match.params["id"]
    if not raw.isdecimal():
        raise BadRequest("not an id", 404)
    return int(raw)


@dataclass(frozen=True, slots=True)
class Api:
    ws: Workspace
    db: LiteWriter
    engine: Engine
    supervised: bool = False
    connections: Connections | None = None
    accounts: Accounts | None = None

    def register(self, app: App) -> None:
        guard = [require_token(self.ws, self.db)]
        for route, fn in (
            (urls.API_STATUS, self.status),
            (urls.API_SAY, self.say),
            (urls.API_NOTIFY, self.notify),
            (urls.API_MESSAGES, self.messages),
            (urls.API_TASKS, self.tasks),
            (urls.API_TASK_NEW, self.task_new),
            (urls.API_TASK, self.task),
            (urls.API_TASK_CANCEL, self.task_cancel),
            (urls.API_TASK_RETRY, self.task_retry),
            (urls.API_TASK_RESTORE, self.task_restore),
            (urls.API_CLEAN, self.clean),
            (urls.API_WATCH, self.watch),
            (urls.API_TASK_DIFF, self.task_diff),
            (urls.API_ACTIONS, self.actions),
            (urls.API_ACTION_NEW, self.action_new),
            (urls.API_ACTION_DONE, self.action_done),
            (urls.API_PROJECT_NOTE, self.project_note),
            (urls.API_TASK_MESSAGE, self.task_message),
            (urls.API_TASK_DONE, self.task_done),
            (urls.API_ASK, self.ask),
            (urls.API_APPROVALS, self.approvals),
            (urls.API_ANSWER, self.answer),
            (urls.API_TIMERS, self.timers),
            (urls.API_TIMER_NEW, self.timer_new),
            (urls.API_TIMER_DELETE, self.timer_delete),
            (urls.API_TIMER_RESTORE, self.timer_restore),
            (urls.API_EVENT_NEW, self.event_new),
            (urls.API_RUN_LOG, self.run_log),
            (urls.API_HEALTH, self.health),
            (urls.API_UPGRADE, self.upgrade),
            (urls.API_ROLLBACK, self.rollback),
            (urls.API_UPGRADES, self.upgrades),
            (urls.API_CONNECTIONS, self.connections_list),
            (urls.API_CONNECTIONS_REFRESH, self.connections_refresh),
            (urls.API_CONNECTION_TEST, self.connection_test),
            (urls.API_OPEN_KEY, self.open_key),
            (urls.API_ACCOUNTS, self.accounts_list),
            (urls.API_ACCOUNT_LOGIN, self.account_login),
            (urls.API_ACCOUNT_LOGOUT, self.account_logout),
            (urls.API_MCP_ADD, self.mcp_add),
            (urls.API_MCP_TOKEN, self.mcp_token),
            (urls.API_AUDIT, self.audit),
        ):
            app.add(route, self._wrap(fn), middleware=guard)

    def _wrap(self, fn: Any) -> Handler:
        async def handler(c: Context, w: Writer) -> None:
            try:
                await fn(c, w)
            except BadRequest as e:
                reply(w, {"error": str(e)}, e.status)
            except WorkspaceError as e:
                reply(w, {"error": str(e)}, 503)
            except OAuthError as e:
                reply(w, {"error": str(e)}, 502)

        return handler

    # Status -----------------------------------------------------------------

    async def status(self, c: Context, w: Writer) -> None:
        settings = self.ws.settings()
        running = data.running_runs(self.db)
        reply(
            w,
            {
                "home": str(self.ws.home),
                "lead": settings.lead,
                "counts": asdict(data.counts(self.db)),
                "running": [asdict(r) for r in running],
                "agents": {
                    a.name: {
                        "provider": a.provider,
                        "description": a.description,
                        "busy": any(r.agent == a.name for r in running),
                        "running": sum(1 for r in running if r.agent == a.name),
                    }
                    for a in settings.agents.values()
                },
                "projects": sorted(settings.projects),
            },
        )

    # Chat -------------------------------------------------------------------

    async def say(self, c: Context, w: Writer) -> None:
        _owner(c, "write in a chat in the user's name")
        body = await _body(c)
        text = _text(body, "text")
        settings = self.ws.settings()
        agent = _text(body, "agent", required=False) or settings.lead
        if agent not in settings.agents or settings.agents[agent].worker:
            raise BadRequest(f"no agent {agent!r} to talk to")
        event_id = await self.db.write(data.say, agent, fence_pastes(text), settings.lead, "you")
        self.engine.wake()
        thread = data.chat_thread(agent, settings.lead)
        reply(w, {"event": event_id, "agent": agent, "thread": thread}, 201)

    async def notify(self, c: Context, w: Writer) -> None:
        """An agent posts a short update to the chat while it keeps working."""
        body = await _body(c)
        text = _text(body, "text", limit=4000)
        agent, task_id = _caller(c)
        prefix = f"#{task_id} " if task_id else ""
        thread = _who(c).thread
        if not data.is_talk(thread):  # a task: the update shows where the task started too
            thread = data.task_home(data.get_task(self.db, task_id) if task_id else None)
        await self.db.write(data.add_message, thread, "agent", f"{prefix}{text}", agent)
        if task_id:
            await self.db.write(data.add_message, task_thread(task_id), "agent", text, agent)
        self.engine.wake()
        reply(w, {"ok": True}, 201)

    # What an agent may read: its own chat and run, the tasks it works on or handed out, their
    # trees, and its project. You read everything. The lead reads every task (it plans them),
    # not the other agents' chats.

    def _reads_task(self, caller: Caller, task: data.Task | None) -> bool:
        if caller.owner:
            return True
        if task is None:
            return False
        try:
            settings = self.ws.settings()
        except WorkspaceError:
            return False
        if caller.agent == settings.lead or caller.agent in (task.agent, task.requested_by):
            return True
        mine = data.get_task(self.db, caller.task_id) if caller.task_id else None
        project = (mine.project if mine else "") or settings.project_of(caller.agent)
        if project and task.project == project:
            return True
        if mine is None:
            return False
        return (
            task.id == mine.id
            or mine.id in data.ancestors(self.db, task.id)
            or task.id in data.ancestors(self.db, mine.id)
        )

    def _reads_thread(self, caller: Caller, thread: str) -> bool:
        if caller.owner or thread == caller.thread:
            return True
        if (task_id := data.thread_task_id(thread)) is not None:
            return self._reads_task(caller, data.get_task(self.db, task_id))
        try:
            return thread == data.chat_thread(caller.agent, self.ws.settings().lead)
        except WorkspaceError:
            return False

    def _must_read_task(self, c: Context, task: data.Task | None) -> data.Task:
        if task is None:
            raise BadRequest("no such task", 404)
        if not self._reads_task(_who(c), task):
            raise BadRequest(f"{_who(c).agent} may not read task #{task.id}", 403)
        return task

    async def messages(self, c: Context, w: Writer) -> None:
        thread = c.req.query.get("thread", CHAT)
        if not self._reads_thread(_who(c), thread):
            raise BadRequest(f"{_who(c).agent} may not read {thread}", 403)
        after_raw = c.req.query.get("after", "0")
        after = int(after_raw) if after_raw.isdecimal() else 0
        rows = data.list_messages(self.db, thread, limit=100, after=after)
        reply(w, {"messages": self._with_answers(rows)})

    def _with_answers(self, rows: list[data.Message]) -> list[dict[str, Any]]:
        """Messages as dicts; a question also says how it ended ("You allowed: npm test")."""
        asks = data.approvals_by_id(self.db, [m.ref for m in rows if m.role == "ask" and m.ref])
        try:
            minutes = max(1, int(self.ws.settings().ask_timeout // 60))
        except WorkspaceError:
            minutes = 15
        out: list[dict[str, Any]] = []
        for m in rows:
            d: dict[str, Any] = asdict(m)
            if (a := asks.get(m.ref or 0)) is not None:
                d["answer"] = data.ask_outcome(a, minutes)[1]
            out.append(d)
        return out

    # Tasks ------------------------------------------------------------------

    async def tasks(self, c: Context, w: Writer) -> None:
        q = c.req.query
        rows = data.list_tasks(self.db, q.get("status", "open"), q.get("agent", ""))
        caller = _who(c)
        reply(w, {"tasks": [asdict(t) for t in rows if self._reads_task(caller, t)]})

    async def task_new(self, c: Context, w: Writer) -> None:
        body = await _body(c)
        settings = self.ws.settings()
        # Three kinds of help: an agent by name, a new worker (no name: a fresh coding agent
        # for this one task), or a person (`person`: Bench never contacts them; you pass it on).
        person = " ".join(_text(body, "person", required=False, limit=80).split())
        agent = f"@{person}" if person else _text(body, "agent", required=False) or WORKER
        brief = _text(body, "brief")
        title = _text(body, "title", required=False, limit=200) or brief.splitlines()[0][:80]
        batch = _text(body, "batch", required=False, limit=80)
        if not person and agent not in settings.agents:
            raise BadRequest(f"no agent {agent!r}; agents: {', '.join(settings.agents)}")
        caller, parent_id = _caller(c)
        if caller == "you":
            brief = fence_pastes(brief)
        if caller == agent and agent != WORKER:
            raise BadRequest("an agent cannot hand a task to itself")
        if caller != "you" and caller not in settings.agents:
            raise BadRequest(f"unknown caller {caller!r}")
        if parent_id is not None:
            parent = data.get_task(self.db, parent_id)
            if parent is None:
                raise BadRequest(f"no task #{parent_id}")
            if data.task_depth(self.db, parent_id) + 2 > settings.max_depth:
                raise BadRequest(f"delegation is limited to {settings.max_depth} levels", 409)
        else:
            parent = None
        # A project is an agent: a task for a project agent works for its project; a task
        # a project agent (or one of its subtasks) hands out works for that project too.
        project = (
            settings.project_of(agent)
            or (parent.project if parent is not None else "")
            or settings.project_of(caller)
        )
        if data.count_children(self.db, parent_id, caller) >= settings.max_fanout:
            raise BadRequest(
                f"{caller} already has {settings.max_fanout} open subtasks (max_fanout): "
                "wait for results before you hand out more",
                409,
            )
        if data.count_open_tasks(self.db) >= settings.max_open_tasks:
            raise BadRequest(f"{settings.max_open_tasks} tasks are open (max_open_tasks)", 409)
        # A task handed out in a chat or in your log reports back there.
        origin = _who(c).thread
        origin = origin if parent_id is None and data.is_talk(origin) else ""
        task_id = await self.db.write(
            data.add_task,
            agent,
            title,
            brief,
            project,
            parent_id,
            caller,
            batch,
            origin,
            bool(origin),
            _who(c).quarantine,  # handed out by a run in quarantine: it stays in quarantine
        )
        if person:
            note = (
                f"hands #{task_id} to {person}: {title}. Pass it on, then write what came "
                "back on its card."
                if caller != "you"
                else f"#{task_id} is for {person}: {title}. Pass it on, then write what came "
                "back on its card."
            )
            await self.db.write(
                data.add_message,
                data.task_home(data.get_task(self.db, task_id)),
                "system",
                note,
                caller if caller != "you" else "",
            )
            if self.engine.notifier is not None:
                await self.engine.notifier.send("question", f"For {person}", title)
        self.engine.wake()
        reply(w, {"task": task_id, "thread": task_thread(task_id)}, 201)

    async def task(self, c: Context, w: Writer) -> None:
        task = self._must_read_task(c, data.get_task(self.db, _id(c)))
        thread = task_thread(task.id)
        reply(
            w,
            {
                "task": asdict(task),
                "messages": self._with_answers(data.list_messages(self.db, thread)),
                "approvals": [asdict(a) for a in data.list_approvals(self.db, "pending", thread)],
                "runs": [asdict(r) for r in data.list_runs(self.db, thread, limit=10)],
                "progress": self.ws.read(f"tasks/{task.id}.md"),
                "children": [asdict(k) for k in data.children(self.db, task.id)],
            },
        )

    def _may_steer(self, c: Context, task_id: int, what: str) -> None:
        """You may steer any task; an agent only one it handed out, or a subtask of its own
        task."""
        caller = _who(c)
        if caller.owner:
            return
        task = data.get_task(self.db, task_id)
        if task is None:
            raise BadRequest("no such task", 404)
        own = task.requested_by == caller.agent or (
            caller.task_id is not None and caller.task_id in data.ancestors(self.db, task.id)
        )
        if not own:
            raise BadRequest(
                f"only the user may {what} a task that {caller.agent} did not hand out", 403
            )

    async def task_cancel(self, c: Context, w: Writer) -> None:
        self._may_steer(c, _id(c), "cancel")
        ids = await self.engine.cancel(_id(c), _who(c).agent)
        if not ids:
            raise BadRequest("no open task with that id", 404)
        reply(w, {"ok": True, "cancelled": ids})

    async def audit(self, c: Context, w: Writer) -> None:
        _owner(c, "read the audit trail")
        q = c.req.query
        try:
            since = audit.since_stamp(q.get("since", "7d"))
        except ValueError as e:
            raise BadRequest(str(e)) from e
        kind = q.get("kind", "")
        if kind and kind not in audit.KINDS:
            raise BadRequest(f"kind is one of: {', '.join(audit.KINDS)}")
        rows = audit.entries(self.db, since=since, kind=kind, agent=q.get("agent", ""), limit=5000)
        reply(w, {"entries": audit.as_dicts(rows)})

    async def task_restore(self, c: Context, w: Writer) -> None:
        _owner(c, "restore a cancelled task")
        ids = await self.db.write(data.restore_task, _id(c))
        if not ids:
            raise BadRequest("no cancelled task with that id", 404)
        self.engine.wake()
        reply(w, {"ok": True, "restored": ids})

    async def timer_restore(self, c: Context, w: Writer) -> None:
        _owner(c, "restore a deleted timer")
        if not await self.db.write(data.restore_timer, _id(c)):
            raise BadRequest("no timer deleted in the last 7 days with that id", 404)
        self.engine.wake()
        reply(w, {"ok": True})

    async def task_retry(self, c: Context, w: Writer) -> None:
        task_id = _id(c)
        self._may_steer(c, task_id, "retry")
        if not await self.db.write(data.retry_task, task_id, _who(c).agent):
            raise BadRequest("that task is running or waiting, or does not exist", 409)
        self.engine.wake()
        reply(w, {"ok": True, "task": task_id})

    async def clean(self, c: Context, w: Writer) -> None:
        _owner(c, "remove branches and worktrees")
        body = await _body(c)
        done = await self.engine.clean(bool(body.get("dry_run")), _text(body, "agent", False))
        reply(w, {"done": done, "dry_run": bool(body.get("dry_run"))})

    async def watch(self, c: Context, w: Writer) -> None:
        """For `bench watch`: questions that wait (with what they would change) and tasks that
        finished after `since` (a task's updated stamp)."""
        _owner(c, "watch every question and result")
        since = c.req.query.get("since", "")
        approvals = data.list_approvals(self.db, "pending")
        tasks = data.tasks_by_id(self.db, [a.task_id for a in approvals if a.task_id])
        proofs = {tid: await self.engine.proof(t) for tid, t in tasks.items()}
        finished = data.finished_since(self.db, since or "9999")
        done_proofs = {t.id: await self.engine.proof(t) for t in finished}
        now = self.db.value("SELECT datetime('now')")
        reply(
            w,
            {
                "now": now,
                "approvals": [
                    {
                        **asdict(a),
                        "proof": proofs[a.task_id].line()
                        if a.task_id in proofs and not proofs[a.task_id].empty
                        else "",
                    }
                    for a in approvals
                ],
                "finished": [
                    {
                        "id": t.id,
                        "title": t.title,
                        "agent": t.agent,
                        "project": t.project,
                        "status": t.status,
                        "first": next((x for x in t.result.splitlines() if x.strip()), "")[:200],
                        "proof": "" if done_proofs[t.id].empty else done_proofs[t.id].line(),
                        "cost": data.task_cost(self.db, t.id),
                    }
                    for t in finished
                ],
            },
        )

    async def task_diff(self, c: Context, w: Writer) -> None:
        task = self._must_read_task(c, data.get_task(self.db, _id(c)))
        reply(w, {"diff": await self.engine.diff(task)})

    # Action items, decisions, risks ---------------------------------------------------

    async def actions(self, c: Context, w: Writer) -> None:
        rows = data.my_actions(self.db, everyone=c.req.query.get("all", "") == "1")
        reply(w, {"actions": [asdict(a) for a in rows]})

    async def action_new(self, c: Context, w: Writer) -> None:
        """An action item: the scribe adds yours from a meeting; you add one from the CLI."""
        body = await _body(c)
        settings = self.ws.settings()
        text = _text(body, "text", limit=500)
        caller, task_id = _caller(c)
        project = self._project_for(settings, c, _text(body, "agent", required=False))
        due_raw = _text(body, "due", required=False)
        due = None
        if due_raw:
            try:
                due = iso(parse_when(due_raw, datetime.now()))
            except ScheduleError as e:
                raise BadRequest(str(e)) from e
        source = _text(body, "source", required=False, limit=200) or (
            f"task #{task_id}" if task_id else ("" if caller == "you" else caller)
        )
        link = urls.TASK.href(task_id) if task_id else ""
        owner = _text(body, "owner", required=False, limit=80) or "me"
        action_id = await self.db.write(data.add_action, text, owner, due, project, source, link)
        reply(w, {"action": action_id, "due": due}, 201)

    async def action_done(self, c: Context, w: Writer) -> None:
        if not await self.db.write(data.set_action, _id(c), "done"):
            raise BadRequest("no such action", 404)
        reply(w, {"ok": True})

    def _project_for(self, settings: Settings, c: Context, agent: str = "") -> str:
        """The project a call is about: the project agent it names, else the caller's task's
        project, else the caller's own (a project agent)."""
        if agent:
            if agent not in settings.projects:
                owners = ", ".join(settings.projects) or "none yet"
                raise BadRequest(f"{agent!r} is not a project agent; project agents: {owners}")
            return agent
        caller, task_id = _caller(c)
        task = data.get_task(self.db, task_id) if task_id else None
        return (task.project if task else "") or settings.project_of(caller)

    async def project_note(self, c: Context, w: Writer) -> None:
        """Append a decision or a risk to a project's decisions.md or risks.md (newest first)."""
        settings = self.ws.settings()
        body = await _body(c)
        slug = self._project_for(settings, c, _text(body, "agent", required=False))
        if not slug:
            raise BadRequest("name the project agent (--agent acme)")
        kind = _text(body, "kind")
        if kind not in ("decision", "risk"):
            raise BadRequest("kind is decision or risk")
        text = _text(body, "text", limit=1000).replace("\n", " ")
        caller, _ = _caller(c)
        extra = " · ".join(
            x
            for x in (
                _text(body, "impact", required=False, limit=20),
                _text(body, "owner", required=False, limit=80),
            )
            if x
        )
        line = f"- {datetime.now():%Y-%m-%d} {text}" + (f" ({extra})" if extra else "")
        line += f" — {caller}" if caller != "you" else ""
        self.ws.ensure_project(slug, settings.projects[slug].name)
        path = (
            self.ws.home
            / "projects"
            / slug
            / ("decisions.md" if kind == "decision" else "risks.md")
        )
        self.ws.prepend_line(path, line)
        reply(w, {"ok": True, "file": str(path)}, 201)

    async def task_message(self, c: Context, w: Writer) -> None:
        """You add a note to a task: it wakes the agent in the same session."""
        _owner(c, "add a note in the user's name")
        task_id = _id(c)
        text = fence_pastes(_text(await _body(c), "text"))
        task = data.get_task(self.db, task_id)
        if task is None:
            raise BadRequest(f"no task #{task_id}", 404)
        if task.status == "cancelled":
            raise BadRequest(f"task #{task_id} is cancelled: `bench task retry {task_id}`", 409)

        await self.db.write(data.note_task, task, text)
        self.engine.wake()
        reply(w, {"ok": True}, 201)

    async def task_done(self, c: Context, w: Writer) -> None:
        """A person's task is finished (or could not be done): its result goes back to whoever
        asked, as if an agent had finished it."""
        task = data.get_task(self.db, _id(c))
        if task is None or not data.is_person(task.agent):
            raise BadRequest("only a task for a person is marked done by hand", 404)
        self._may_steer(c, task.id, "close")
        body = await _body(c)
        caller, _ = _caller(c)
        ok = not body.get("failed")
        if not await self.engine.finish_by_hand(
            task.id, ok, _text(body, "result", required=False), caller
        ):
            raise BadRequest(f"task #{task.id} is not open", 409)
        reply(w, {"ok": True})

    # Approvals --------------------------------------------------------------

    async def ask(self, c: Context, w: Writer) -> None:
        body = await _body(c)
        question = _text(body, "question", limit=4000)
        raw_options = body.get("options", [])
        if not isinstance(raw_options, list) or not all(isinstance(o, str) for o in raw_options):
            raise BadRequest("options must be a list of strings")
        options = [o.strip() for o in cast(list[str], raw_options) if o.strip()][:6]
        agent, task_id = _caller(c)
        if agent == "you":
            raise BadRequest("only an agent run asks questions (with its run token)")
        thread = task_thread(task_id) if task_id else _who(c).thread or CHAT
        thread = thread if data.is_talk(thread) or task_id else CHAT
        approval_id = await self.db.write(data.add_approval, agent, thread, question, options)
        self.engine.wake()
        if self.engine.notifier is not None:
            await self.engine.notifier.send("question", f"{agent} asks", question, key=thread)
        reply(
            w,
            {
                "approval": approval_id,
                "note": "End your run now. The answer comes back as an event.",
            },
            201,
        )

    async def approvals(self, c: Context, w: Writer) -> None:
        rows = data.list_approvals(self.db, c.req.query.get("status", "pending"))
        caller = _who(c)
        mine = [a for a in rows if caller.owner or self._reads_thread(caller, a.thread)]
        reply(w, {"approvals": [asdict(a) for a in mine]})

    async def answer(self, c: Context, w: Writer) -> None:
        _owner(c, "answer a question")
        text = _text(await _body(c), "answer", limit=4000)
        approval = await self.db.write(data.answer_approval, _id(c), text)
        if approval is None:
            raise BadRequest("no pending question with that id", 404)
        self.engine.after_answer(approval.id)
        self.engine.wake()
        reply(w, {"ok": True})

    # Timers -----------------------------------------------------------------

    async def timers(self, c: Context, w: Writer) -> None:
        caller = _who(c)
        rows = [t for t in data.list_timers(self.db) if caller.owner or t.agent == caller.agent]
        reply(w, {"timers": [asdict(t) for t in rows]})

    async def timer_new(self, c: Context, w: Writer) -> None:
        body = await _body(c)
        settings = self.ws.settings()
        prompt = _text(body, "prompt")
        caller, _ = _caller(c)
        agent = _text(body, "agent", required=False) or (
            caller if caller != "you" else settings.lead
        )
        if agent not in settings.agents:
            raise BadRequest(f"no agent {agent!r}")
        if caller != "you" and agent != caller:
            raise BadRequest("only the user may set a timer for another agent", 403)
        project = settings.project_of(agent)
        cron = _text(body, "cron", required=False)
        when = _text(body, "when", required=False)
        if bool(cron) == bool(when):
            raise BadRequest("give either cron (a schedule) or when (a follow-up)")
        now = datetime.now()
        try:
            due = next_time(cron, now) if cron else parse_when(when, now)
        except ScheduleError as e:
            raise BadRequest(str(e)) from e
        timer_id = await self.db.write(
            data.add_timer, agent, prompt, cron, iso(due), project, caller, _who(c).quarantine
        )
        self.engine.wake()
        reply(w, {"timer": timer_id, "next_due": iso(due)}, 201)

    async def timer_delete(self, c: Context, w: Writer) -> None:
        caller = _who(c)
        if not caller.owner:
            timer = next((t for t in data.list_timers(self.db) if t.id == _id(c)), None)
            if timer is not None and timer.agent != caller.agent:
                raise BadRequest("only the user may delete another agent's timer", 403)
        if not await self.db.write(data.delete_timer, _id(c), caller.agent):
            raise BadRequest("no such timer", 404)
        self.engine.wake()
        reply(w, {"ok": True})

    # Events from outside ------------------------------------------------------

    async def event_new(self, c: Context, w: Writer) -> None:
        """A script, Power Automate, or a webhook adds an event to an agent's inbox."""
        body = await _body(c)
        settings = self.ws.settings()
        caller = _who(c)
        agent = _text(body, "agent", required=False) or (
            settings.lead if caller.owner else caller.agent
        )
        if agent not in settings.agents or settings.agents[agent].worker:
            raise BadRequest(f"no agent {agent!r}")
        if not caller.owner and agent != caller.agent:
            raise BadRequest("only the user may add an event for another agent", 403)
        kind = _text(body, "kind", required=False, limit=40) or "note"
        source = _text(body, "source", required=False, limit=40) or "webhook"
        dedupe = _text(body, "dedupe", required=False, limit=200) or None
        # What a script or a webhook sends is outside content: the run reads it in quarantine.
        text = external_block(source, _text(body, "body"))
        thread = data.chat_thread(agent, settings.lead)  # the agent answers in its own chat
        event_id = await self.db.write(
            data.add_event, agent, thread, kind, text, source, dedupe, True
        )
        self.engine.wake()
        reply(w, {"event": event_id, "duplicate": event_id is None}, 201 if event_id else 200)

    async def run_log(self, c: Context, w: Writer) -> None:
        run_id = _id(c)
        run = data.get_run(self.db, run_id)
        if run is None:
            raise BadRequest("no such run", 404)
        caller = _who(c)
        if not (caller.run_id == run_id or self._reads_thread(caller, run.thread)):
            raise BadRequest(f"{caller.agent} may not read run #{run_id}", 403)
        reply(w, {"run": asdict(run), "log": self.engine.log_lines(run_id)})

    # Bench itself: health, upgrades, rollback ------------------------------------------

    async def health(self, c: Context, w: Writer) -> None:
        reply(
            w,
            {
                "ok": True,
                "release": self.engine.release,
                "supervised": self.supervised,
                "running": len(data.running_runs(self.db)),
                "draining": self.engine.draining(),
            },
        )

    async def upgrade(self, c: Context, w: Writer) -> None:
        """Ask the supervisor to run another commit of Bench's own source."""
        ref = _text(await _body(c), "ref", limit=200)
        settings = self.ws.settings()
        source = settings.self_.source
        if source is None:
            raise BadRequest("self-upgrade is off: set [self] source in bench.toml")
        if not self.supervised:
            raise BadRequest("Bench runs without the supervisor: start it with `bench serve`", 409)
        try:
            sha = await repos.resolve(source, ref)
            base = self.engine.release if self.engine.release != "installed" else "HEAD"
            stat = await repos.git(source, "diff", "--shortstat", f"{base}..{sha}", check=False)
            log = await repos.git(source, "log", "--oneline", "-8", f"{base}..{sha}", check=False)
        except repos.GitError as e:
            raise BadRequest(f"unknown ref {ref!r} in {source}: {e}") from e
        caller, task_id = _caller(c)
        if (
            task_id is not None
            and data.failed_upgrades(self.db, task_id) >= settings.self_.max_attempts
        ):
            raise BadRequest(
                f"this task failed {settings.self_.max_attempts} upgrades: ask the user with `bench ask`",
                409,
            )
        # An agent's upgrade always waits for your yes; only you may upgrade without one.
        needs_yes = caller != "you"

        def write(tx: Tx) -> tuple[int, int | None]:
            approval_id = None
            if needs_yes:
                thread = task_thread(task_id) if task_id else CHAT
                question = f"Upgrade Bench to {sha[:8]} ({ref})? {stat or 'no file changes'}\n\n{log}".strip()
                approval_id = data.add_approval(tx, caller, thread, question, ["yes", "no"])
            upgrade_id = data.add_upgrade(
                tx, task_id, caller, ref, "approval" if needs_yes else "requested", approval_id
            )
            data.set_upgrade(tx, upgrade_id, "approval" if needs_yes else "requested", sha)
            audit.record(
                tx,
                "upgrade",
                f"{ref} ({sha[:8]})",
                "waits for your yes" if needs_yes else "requested",
                actor=caller,
                task_id=task_id,
            )
            return upgrade_id, approval_id

        upgrade_id, approval_id = await self.db.write(write)
        if not needs_yes:
            self.engine.request_upgrade(upgrade_id, ref, sha)
        self.engine.wake()
        note = (
            "The user must approve it first."
            if needs_yes
            else "The supervisor builds and checks it now."
        )
        reply(
            w,
            {
                "upgrade": upgrade_id,
                "sha": sha,
                "approval": approval_id,
                "note": f"{note} End your run; the result comes back as an event.",
            },
            201,
        )

    async def rollback(self, c: Context, w: Writer) -> None:
        _owner(c, "roll Bench back")
        if not self.supervised:
            raise BadRequest("Bench runs without the supervisor: start it with `bench serve`", 409)
        await self.engine.request_rollback()
        reply(w, {"ok": True, "note": "The supervisor starts the previous release."}, 202)

    async def upgrades(self, c: Context, w: Writer) -> None:
        reply(
            w,
            {
                "release": self.engine.release,
                "upgrades": [asdict(u) for u in data.list_upgrades(self.db)],
            },
        )

    # Connections ---------------------------------------------------------------------

    async def connections_list(self, c: Context, w: Writer) -> None:
        conns = self.connections
        if conns is None:
            raise BadRequest("connections are off", 503)
        reply(
            w,
            {
                "checked": conns.last,
                "refreshing": conns.refreshing,
                "counts": conns.counts(),
                "connections": [
                    {k: v for k, v in asdict(x).items() if k != "spec"} for x in conns.ordered()
                ],
            },
        )

    async def connections_refresh(self, c: Context, w: Writer) -> None:
        _owner(c, "check the connections")
        if self.connections is None:
            raise BadRequest("connections are off", 503)
        await self.connections.refresh()
        await self.connections_list(c, w)

    async def connection_test(self, c: Context, w: Writer) -> None:
        _owner(c, "test a connection")
        if self.connections is None:
            raise BadRequest("connections are off", 503)
        key = _text(await _body(c), "key", limit=300)
        found = await self.connections.test(key)
        if found is None:
            raise BadRequest("no such connection", 404)
        reply(w, {k: v for k, v in asdict(found).items() if k != "spec"})

    # The browser ----------------------------------------------------------------------

    async def open_key(self, c: Context, w: Writer) -> None:
        """`bench open`: a one-time key for /open, good for two minutes."""
        _owner(c, "open Bench in a browser")
        reply(w, {"key": await mint_open_key(self.db)}, 201)

    # Accounts --------------------------------------------------------------------------

    def _accounts(self) -> Accounts:
        if self.accounts is None:
            raise BadRequest("accounts are off", 503)
        return self.accounts

    def _account_json(self, a: Account, settings: Settings | None) -> dict[str, Any]:
        out: dict[str, Any] = {k: v for k, v in asdict(a).items()}
        out["used_by"] = list(a.users(settings)) if settings is not None else []
        return out

    async def accounts_list(self, c: Context, w: Writer) -> None:
        _owner(c, "list the accounts")
        accounts = self._accounts()
        await accounts.check_gh()
        try:
            settings: Settings | None = self.ws.settings()
        except WorkspaceError:
            settings = None
        rows = [self._account_json(a, settings) for a in accounts.all()]
        reply(
            w,
            {
                "accounts": rows,
                "devices": {
                    k: {"url": v["url"], "code": v["code"]} for k, v in accounts.devices.items()
                },
            },
        )

    async def account_login(self, c: Context, w: Writer) -> None:
        """Start a sign-in: the answer holds the URL to open (and GitHub's code)."""
        _owner(c, "sign in to an account")
        name = resolve(_text(await _body(c), "name", limit=100))
        reply(w, {"account": name, **await self._accounts().sign_in(name)})

    async def account_logout(self, c: Context, w: Writer) -> None:
        _owner(c, "sign out of an account")
        name = resolve(_text(await _body(c), "name", limit=100))
        if self._accounts().get(name) is None:
            raise BadRequest("no such account", 404)
        revoked = await self._accounts().sign_out(name)
        reply(w, {"account": name, "revoked": revoked})

    async def mcp_add(self, c: Context, w: Writer) -> None:
        """Add a remote MCP server: discover its sign-in, keep it as an account, put it on the
        agents' `mcp` lists. The answer holds the URL to open when it wants a sign-in."""
        _owner(c, "add an MCP server")
        body = await _body(c)
        name = _text(body, "name", limit=64)
        url = _text(body, "url", limit=2000)
        agents = [str(a) for a in cast(list[object], body.get("agents") or [])]
        scopes = tuple(_text(body, "scopes", required=False, limit=2000).split())
        client_id = _text(body, "client_id", required=False, limit=500)
        settings = self.ws.settings()
        if bad := [a for a in agents if a not in settings.agents]:
            raise BadRequest(f"no agent {', '.join(bad)}")
        acct, auth_url = await self._accounts().add_mcp(name, url, client_id, scopes)
        added = configure.add_mcp_server(self.ws, name, agents) if agents else []
        reply(
            w, {"account": acct.id, "status": acct.status, "url": auth_url, "added_to": added}, 201
        )

    async def mcp_token(self, c: Context, w: Writer) -> None:
        """`bench mcp-token <server>`: Claude Code's headersHelper, in a run. A run token only:
        the agent of the run must have the server on its `mcp` list and the account must allow
        it. Each call refreshes the token when it expires within five minutes."""
        caller = _who(c)
        if caller.owner:
            raise BadRequest("only an agent run asks for an MCP token", 403)
        if caller.quarantine:
            raise BadRequest("a run in quarantine gets no MCP token", 403)
        server = c.match.params["server"]
        agent = self.ws.settings().agents.get(caller.agent)
        if agent is None:
            raise BadRequest("no such agent", 403)
        grant = await self._accounts().grant(agent, server)
        if grant is None:
            raise BadRequest(f"{agent.name} may not use the MCP server {server}", 403)
        self.engine.learn_token(caller.run_id, grant.token)  # no log line may carry it
        reply(w, {"headers": grant.headers()})
