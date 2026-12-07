"""The tables, their rows, and every read and write: a read takes `db`, a write takes `tx`.

Bench keeps five durable lists, after "Building always-on agents":

- `events`: the inbox. Every trigger (your message, a task, a timer, a dropped file,
  a Teams transcript) is one row. A worker claims the pending rows of one agent and thread.
- `tasks`: work handed to a dedicated agent. A task has its own thread `task:<id>`.
- `timers`: follow-ups and schedules. The scheduler turns a due timer into an event.
- `messages`: the outbox and the conversation. A thread is a place you talk in: `chat`
  (your chat with the lead), `dm:<agent>` (your chat with another agent), `me` (your log).
- `approvals`: a question an agent asked you. The answer becomes an event that resumes it.
- `items`: what came in for you (a meeting, a mail, a Teams chat, a GitHub notification, a
  file). Each item is a card in your log; it can become a task.

`runs` and `sessions` record each provider call and the provider session to resume.
"""

import re
from dataclasses import dataclass
from typing import cast

from litewriter import LiteWriter, Tx
from stario.json import dumps

from app import audit, budget

CHAT = "chat"  # your chat with the lead
ME = "me"  # your log


def is_person(agent: str) -> bool:
    """A task for a person, not a bot: its agent is `@Name`. Bench never contacts the person;
    you pass the task on and mark it done, and the result goes back to whoever asked."""
    return agent.startswith("@")


OPEN_TASK_STATES = ("queued", "running", "waiting")


def schema(tx: Tx) -> None:
    """Create the tables. It runs at each start, so each statement is IF NOT EXISTS."""
    tx.execute(
        "CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY,"
        " agent TEXT NOT NULL, thread TEXT NOT NULL, kind TEXT NOT NULL,"
        " source TEXT NOT NULL DEFAULT 'bench', dedupe TEXT UNIQUE,"
        " body TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending',"
        " attempts INTEGER NOT NULL DEFAULT 0, run_id INTEGER,"
        " created TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    tx.execute("CREATE INDEX IF NOT EXISTS events_pending ON events (status, agent, thread, id)")
    tx.execute(
        "CREATE TABLE IF NOT EXISTS tasks (id INTEGER PRIMARY KEY,"
        " agent TEXT NOT NULL, project TEXT NOT NULL DEFAULT '', title TEXT NOT NULL,"
        " brief TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued',"
        " parent_id INTEGER, requested_by TEXT NOT NULL DEFAULT 'you',"
        " result TEXT NOT NULL DEFAULT '',"
        " created TEXT NOT NULL DEFAULT (datetime('now')),"
        " updated TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    tx.execute(
        "CREATE TABLE IF NOT EXISTS timers (id INTEGER PRIMARY KEY,"
        " agent TEXT NOT NULL, prompt TEXT NOT NULL, project TEXT NOT NULL DEFAULT '',"
        " cron TEXT NOT NULL DEFAULT '', next_due TEXT, active INTEGER NOT NULL DEFAULT 1,"
        " last_fired TEXT, created TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    tx.execute(
        "CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY,"
        " thread TEXT NOT NULL, role TEXT NOT NULL, agent TEXT NOT NULL DEFAULT '',"
        " body TEXT NOT NULL, created TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    tx.execute("CREATE INDEX IF NOT EXISTS messages_thread ON messages (thread, id)")
    tx.execute(
        "CREATE TABLE IF NOT EXISTS approvals (id INTEGER PRIMARY KEY,"
        " task_id INTEGER, agent TEXT NOT NULL, thread TEXT NOT NULL,"
        " question TEXT NOT NULL, options TEXT NOT NULL DEFAULT '[]',"
        " answer TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending',"
        " created TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    tx.execute(
        "CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY,"
        " agent TEXT NOT NULL, thread TEXT NOT NULL, provider TEXT NOT NULL,"
        " session_id TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'running',"
        " exit_code INTEGER, summary TEXT NOT NULL DEFAULT '',"
        " started TEXT NOT NULL DEFAULT (datetime('now')), ended TEXT)"
    )
    tx.execute(
        "CREATE TABLE IF NOT EXISTS sessions (agent TEXT NOT NULL, thread TEXT NOT NULL,"
        " provider TEXT NOT NULL, session_id TEXT NOT NULL, runs INTEGER NOT NULL DEFAULT 0,"
        " updated TEXT NOT NULL DEFAULT (datetime('now')), PRIMARY KEY (agent, thread))"
    )
    tx.execute(
        "CREATE TABLE IF NOT EXISTS seen (source TEXT NOT NULL, key TEXT NOT NULL,"
        " created TEXT NOT NULL DEFAULT (datetime('now')), PRIMARY KEY (source, key))"
    )
    # A task's batch (siblings that report together), its worktree, and its branch.
    for column in ("batch", "workdir", "branch", "base"):
        _add_column(tx, "tasks", column, "TEXT NOT NULL DEFAULT ''")
    tx.execute(
        "CREATE TABLE IF NOT EXISTS locks (repo TEXT PRIMARY KEY, task_id INTEGER NOT NULL,"
        " created TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    # The thread a task started in: its result goes back there.
    _add_column(tx, "tasks", "origin", "TEXT NOT NULL DEFAULT ''")
    tx.execute(
        "CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY, source TEXT NOT NULL,"
        " kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '',"
        " path TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '',"
        " status TEXT NOT NULL DEFAULT 'new', task_id INTEGER,"
        " created TEXT NOT NULL DEFAULT (datetime('now')),"
        " updated TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    tx.execute("CREATE TABLE IF NOT EXISTS reads (thread TEXT PRIMARY KEY, last INTEGER NOT NULL)")
    # What a run cost and how long it worked, from the provider's result line.
    _add_column(tx, "runs", "cost", "REAL")
    _add_column(tx, "runs", "tokens", "INTEGER")
    _add_column(tx, "runs", "turns", "INTEGER")
    _search_schema(tx)
    # Your action items: from meetings (the scribe adds them), from "Remind me", or typed.
    tx.execute(
        "CREATE TABLE IF NOT EXISTS actions (id INTEGER PRIMARY KEY, text TEXT NOT NULL,"
        " owner TEXT NOT NULL DEFAULT 'me', due TEXT, project TEXT NOT NULL DEFAULT '',"
        " source TEXT NOT NULL DEFAULT '', link TEXT NOT NULL DEFAULT '',"
        " status TEXT NOT NULL DEFAULT 'open', reminded INTEGER NOT NULL DEFAULT 0,"
        " created TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    # A failed task you have seen and put away: it leaves "Needs you".
    _add_column(tx, "tasks", "dismissed", "INTEGER NOT NULL DEFAULT 0")
    # The pull request a task opened (found in its output).
    _add_column(tx, "tasks", "pr", "TEXT NOT NULL DEFAULT ''")
    # The project an item belongs to ('' when Bench cannot tell).
    _add_column(tx, "items", "project", "TEXT NOT NULL DEFAULT ''")
    # An event held back until then: your answer waits 10 s, so you can undo it.
    _add_column(tx, "events", "not_before", "TEXT")
    _flatten_threads(tx)
    _add_column(tx, "approvals", "kind", "TEXT NOT NULL DEFAULT 'question'")
    tx.execute(
        "CREATE TABLE IF NOT EXISTS upgrades (id INTEGER PRIMARY KEY, task_id INTEGER,"
        " requested_by TEXT NOT NULL, ref TEXT NOT NULL, sha TEXT NOT NULL DEFAULT '',"
        " status TEXT NOT NULL DEFAULT 'requested', approval_id INTEGER,"
        " detail TEXT NOT NULL DEFAULT '', created TEXT NOT NULL DEFAULT (datetime('now')),"
        " updated TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    # An event whose body came from outside: the run that reads it is in quarantine.
    _add_column(tx, "events", "external", "INTEGER NOT NULL DEFAULT 0")
    # The token of one agent run: it ends with the run. Only its SHA-256 is kept.
    tx.execute(
        "CREATE TABLE IF NOT EXISTS run_tokens (hash TEXT PRIMARY KEY, run_id INTEGER,"
        " agent TEXT NOT NULL, task_id INTEGER, thread TEXT NOT NULL DEFAULT '',"
        " created TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    tx.execute("DELETE FROM run_tokens")  # a new server: no run of the old one is good any more
    # A run in quarantine: what it hands out (tasks, timers, its result) is outside content too.
    _add_column(tx, "run_tokens", "quarantine", "INTEGER NOT NULL DEFAULT 0")
    _add_column(tx, "timers", "external", "INTEGER NOT NULL DEFAULT 0")
    # A browser that `bench open` let in; the cookie holds the id, the table its SHA-256.
    tx.execute(
        "CREATE TABLE IF NOT EXISTS web_sessions (hash TEXT PRIMARY KEY,"
        " expires TEXT NOT NULL, created TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    # A one-time key for /open?key=..., minted by `bench open`, good for two minutes.
    tx.execute(
        "CREATE TABLE IF NOT EXISTS open_keys (hash TEXT PRIMARY KEY, expires TEXT NOT NULL)"
    )
    # Accounts (app/accounts.py): what Bench signed in to. The tokens are in the private
    # store, keyed by the id; this table holds only what the pages show.
    tx.execute(
        "CREATE TABLE IF NOT EXISTS accounts (id TEXT PRIMARY KEY, kind TEXT NOT NULL,"
        " name TEXT NOT NULL, url TEXT NOT NULL DEFAULT '', issuer TEXT NOT NULL DEFAULT '',"
        " resource TEXT NOT NULL DEFAULT '', scopes TEXT NOT NULL DEFAULT '',"
        " agents TEXT NOT NULL DEFAULT '[]', who TEXT NOT NULL DEFAULT '',"
        " expires TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'signed-out',"
        " detail TEXT NOT NULL DEFAULT '', last_used TEXT NOT NULL DEFAULT '',"
        " updated TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    # When a run last got each secret (Settings → Secrets shows it); never the value.
    tx.execute(
        "CREATE TABLE IF NOT EXISTS secret_uses (name TEXT PRIMARY KEY, agent TEXT NOT NULL,"
        " used TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    # Pass 3 (2026-12-07): the audit trail, a question that resolves in place, budgets,
    # soft-deleted timers.
    audit.schema(tx)
    # A message about an approval (role 'ask') points at it: the bubble shows its answer.
    _add_column(tx, "messages", "ref", "INTEGER")
    # When and how a question ended: 'you', 'timeout' (no answer in ask_timeout), 'ended'.
    _add_column(tx, "approvals", "answered", "TEXT NOT NULL DEFAULT ''")
    _add_column(tx, "approvals", "by", "TEXT NOT NULL DEFAULT ''")
    # A deleted timer stays 7 days, so Undo can bring it back.
    _add_column(tx, "timers", "deleted", "TEXT")
    # Search over workspace files: the mtime each file had when it went into the index.
    tx.execute(
        "CREATE TABLE IF NOT EXISTS search_files (path TEXT PRIMARY KEY, mtime REAL NOT NULL)"
    )
    # The newest notifications, for the open browser tab (app/notify.py).
    tx.execute(
        "CREATE TABLE IF NOT EXISTS notices (id INTEGER PRIMARY KEY, kind TEXT NOT NULL,"
        " title TEXT NOT NULL, text TEXT NOT NULL, created TEXT NOT NULL DEFAULT (datetime('now')))"
    )
    # "Raise for today" on a budget: the extra runs and cost you allowed for one day.
    tx.execute(
        "CREATE TABLE IF NOT EXISTS budget_days (day TEXT NOT NULL, agent TEXT NOT NULL,"
        " raises INTEGER NOT NULL DEFAULT 0, paused INTEGER NOT NULL DEFAULT 0,"
        " PRIMARY KEY (day, agent))"
    )


_PROJECT_OF_THREAD = (
    "CASE WHEN new.thread LIKE 'task:%' THEN coalesce((SELECT project FROM tasks"
    " WHERE id = CAST(substr(new.thread, 6) AS INTEGER)), '') ELSE '' END"
)


def _flatten_threads(tx: Tx) -> None:
    """Projects were threads once (`chat@acme`, `me@acme`); now a project is an agent. Your
    chat about acme becomes your chat with the agent `acme`, every log is your one log."""
    if not tx.value("SELECT count(*) FROM messages WHERE thread LIKE '%@%'") and not tx.value(
        "SELECT count(*) FROM events WHERE thread LIKE '%@%'"
    ):
        return
    flat = (
        "CASE WHEN {c} LIKE 'me@%' THEN 'me'"
        " WHEN {c} LIKE 'chat@%' THEN 'dm:' || substr({c}, 6)"
        " ELSE substr({c}, 1, instr({c}, '@') - 1) END"
    )
    for table, column, only in (
        ("messages", "thread", ""),
        ("events", "thread", ""),
        ("approvals", "thread", ""),
        ("runs", "thread", ""),
        ("tasks", "origin", ""),
        ("search", "title", " AND kind = 'message'"),  # a card's or a task's title stays
    ):
        tx.execute(
            f"UPDATE {table} SET {column} = {flat.format(c=column)} WHERE {column} LIKE '%@%'{only}"
        )
    # A provider session belonged to its thread; the new thread starts a fresh one.
    tx.execute("DELETE FROM sessions WHERE thread LIKE '%@%'")
    tx.execute("DELETE FROM reads WHERE thread LIKE '%@%'")


def _search_schema(tx: Tx) -> None:
    """Full-text search over what you and the agents wrote, the log cards, and the tasks."""
    tx.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(kind UNINDEXED, ref UNINDEXED,"
        " project UNINDEXED, title, body, tokenize = 'unicode61 remove_diacritics 2')"
    )
    tx.execute("DROP TRIGGER IF EXISTS search_msg")
    tx.execute(
        "CREATE TRIGGER search_msg AFTER INSERT ON messages"
        " WHEN new.role IN ('you', 'agent', 'ask') BEGIN"
        " INSERT INTO search (kind, ref, project, title, body) VALUES"
        f" ('message', new.id, {_PROJECT_OF_THREAD}, new.thread, new.body); END"
    )
    tx.execute(
        "CREATE TRIGGER IF NOT EXISTS search_msg_gone AFTER DELETE ON messages BEGIN"
        " DELETE FROM search WHERE kind = 'message' AND ref = old.id; END"
    )
    tx.execute(
        "CREATE TRIGGER IF NOT EXISTS search_item AFTER INSERT ON items BEGIN"
        " INSERT INTO search (kind, ref, project, title, body) VALUES"
        " ('item', new.id, new.project, new.title, new.body); END"
    )
    # Where each task, run and file sits in the index: `kind` and `ref` are not indexed in an
    # FTS5 table, so a delete by them would read the whole index. A delete by rowid does not.
    tx.execute(
        "CREATE TABLE IF NOT EXISTS search_rows (kind TEXT NOT NULL, key TEXT NOT NULL,"
        " at INTEGER NOT NULL, PRIMARY KEY (kind, key)) WITHOUT ROWID"
    )
    if not tx.value("SELECT count(*) FROM search_rows"):  # an index from before this table
        tx.execute(
            "INSERT OR REPLACE INTO search_rows (kind, key, at) SELECT kind,"
            " CASE kind WHEN 'file' THEN title ELSE CAST(ref AS TEXT) END, rowid FROM search"
            " WHERE kind IN ('task', 'run', 'file')"
        )
    tx.execute("DROP TRIGGER IF EXISTS search_task")
    tx.execute(
        "CREATE TRIGGER search_task AFTER INSERT ON tasks BEGIN"
        " INSERT INTO search (kind, ref, project, title, body) VALUES"
        " ('task', new.id, new.project, new.title, new.brief);"
        " INSERT OR REPLACE INTO search_rows (kind, key, at)"
        " VALUES ('task', CAST(new.id AS TEXT), last_insert_rowid()); END"
    )
    tx.execute("DROP TRIGGER IF EXISTS search_task_result")
    tx.execute(
        "CREATE TRIGGER search_task_result AFTER UPDATE OF result ON tasks"
        " WHEN new.result != old.result BEGIN"
        " DELETE FROM search WHERE rowid IN (SELECT at FROM search_rows"
        " WHERE kind = 'task' AND key = CAST(new.id AS TEXT));"
        " INSERT INTO search (kind, ref, project, title, body) VALUES"
        " ('task', new.id, new.project, new.title, new.brief || char(10) || new.result);"
        " INSERT OR REPLACE INTO search_rows (kind, key, at)"
        " VALUES ('task', CAST(new.id AS TEXT), last_insert_rowid()); END"
    )
    if not tx.value("SELECT count(*) FROM search") and tx.value("SELECT count(*) FROM messages"):
        tx.execute(
            "INSERT INTO search (kind, ref, project, title, body)"
            " SELECT 'message', id, '', thread, body FROM messages WHERE role IN ('you', 'agent')"
        )
        tx.execute(
            "INSERT INTO search (kind, ref, project, title, body)"
            " SELECT 'item', id, project, title, body FROM items"
        )
        tx.execute(
            "INSERT INTO search (kind, ref, project, title, body)"
            " SELECT 'task', id, project, title, brief || char(10) || result FROM tasks"
        )


def _add_column(tx: Tx, table: str, column: str, ddl: str) -> None:
    """A new column on a table that may hold rows: add it once, keep the rows."""
    names = tx.query(f"SELECT name FROM pragma_table_info('{table}')", str)
    if column not in names:
        tx.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


# Rows ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Event:
    id: int
    agent: str
    thread: str
    kind: str
    source: str
    body: str
    status: str
    attempts: int
    created: str
    external: int = 0  # 1: its body came from outside (a webhook, a file, mail, GitHub)


@dataclass(frozen=True, slots=True)
class Task:
    id: int
    agent: str
    project: str
    title: str
    brief: str
    status: str
    parent_id: int | None
    requested_by: str
    result: str
    created: str
    updated: str
    batch: str = ""
    workdir: str = ""
    branch: str = ""
    base: str = ""
    origin: str = ""
    pr: str = ""


@dataclass(frozen=True, slots=True)
class Timer:
    id: int
    agent: str
    prompt: str
    project: str
    cron: str
    next_due: str | None
    active: int
    last_fired: str | None
    external: int = 0  # 1: a run in quarantine set it, so its runs are in quarantine too


@dataclass(frozen=True, slots=True)
class Message:
    id: int
    thread: str
    role: str  # you | agent | system | task | item | ask (a question; ref = the approval)
    agent: str
    body: str
    created: str
    ref: int | None = None


@dataclass(frozen=True, slots=True)
class Approval:
    id: int
    task_id: int | None
    agent: str
    thread: str
    question: str
    options: str
    answer: str
    status: str
    created: str
    kind: str = "question"  # question (the run ended; the answer wakes it) | permission (live)
    answered: str = ""  # when it ended
    by: str = ""  # who ended it: you | timeout | ended (the run ended first)


@dataclass(frozen=True, slots=True)
class Run:
    id: int
    agent: str
    thread: str
    provider: str
    session_id: str
    status: str
    exit_code: int | None
    summary: str
    started: str
    ended: str | None
    cost: float | None = None
    tokens: int | None = None
    turns: int | None = None


@dataclass(frozen=True, slots=True)
class Session:
    agent: str
    thread: str
    provider: str
    session_id: str
    runs: int


def task_thread(task_id: int) -> str:
    return f"task:{task_id}"


def thread_task_id(thread: str) -> int | None:
    head, _, tail = thread.partition(":")
    return int(tail) if head == "task" and tail.isdecimal() else None


def dm_thread(agent: str) -> str:
    return f"dm:{agent}"


def chat_thread(agent: str, lead: str) -> str:
    """Your chat with an agent: the lead's is `chat`, another agent's `dm:<agent>`. A project
    is an agent, so your chat about ACME is your chat with the agent `acme`."""
    return CHAT if agent == lead else dm_thread(agent)


def is_talk(thread: str) -> bool:
    """A thread you talk in (a chat with an agent, your log), not a task."""
    return thread in (CHAT, ME) or thread.startswith("dm:")


def is_log(thread: str) -> bool:
    return thread == ME


def thread_changes(thread: str) -> tuple[str, dict[str, str]]:
    """The change marker of one conversation, and its parameters."""
    return (
        "SELECT (SELECT max(id) FROM messages WHERE thread = :t),"
        " (SELECT count(*) || max(id) FROM runs WHERE thread = :t AND status = 'running'),"
        " (SELECT max(updated) || count(*) FROM tasks WHERE origin = :t),"
        " (SELECT max(updated) || count(*) FROM items),"
        " (SELECT max(answered) || sum(status = 'pending') FROM approvals)",
        {"t": thread},
    )


SIDEBAR_CHANGES = (
    "SELECT (SELECT max(id) FROM messages), (SELECT sum(last) || count(*) FROM reads),"
    " (SELECT count(*) || max(id) FROM runs WHERE status = 'running'),"
    " (SELECT count(*) FROM items WHERE status = 'new')"
)


# Change markers: a live stream repaints when one of these results changes.
BOARD_CHANGES = (
    "SELECT (SELECT max(updated) || count(*) || sum(dismissed) FROM tasks),"
    " (SELECT count(*) || max(id) FROM approvals WHERE status = 'pending'),"
    " (SELECT count(*) || max(id) FROM runs WHERE status = 'running'),"
    " (SELECT count(*) FROM events WHERE status = 'pending'),"
    " (SELECT max(updated) || count(*) FROM upgrades),"
    " (SELECT count(*) || max(id) || sum(status = 'done') FROM actions),"
    " (SELECT max(id) FROM notices)"
)
TASK_CHANGES = (
    "SELECT (SELECT updated || status FROM tasks WHERE id = :id),"
    " (SELECT max(id) FROM messages WHERE thread = :thread),"
    " (SELECT max(id) || count(*) || max(answered) FROM approvals WHERE thread = :thread),"
    " (SELECT max(id) || max(status) FROM runs WHERE thread = :thread),"
    " (SELECT max(updated) || count(*) FROM tasks WHERE parent_id = :id)"
)
TIMER_CHANGES = (
    "SELECT count(*), max(id), max(last_fired), sum(active), count(deleted), max(deleted)"
    " FROM timers"
)


# Events (the inbox) ---------------------------------------------------------

_EVENT_COLS = "id, agent, thread, kind, source, body, status, attempts, created, external"
_READY = " AND (not_before IS NULL OR not_before <= datetime('now'))"


def add_event(
    tx: Tx,
    agent: str,
    thread: str,
    kind: str,
    body: str,
    source: str = "bench",
    dedupe: str | None = None,
    external: bool = False,
) -> int | None:
    """Add one event. A dedupe key that is already in the inbox adds nothing (returns None).
    `external`: the body came from outside, so the run that reads it is in quarantine."""
    if dedupe:
        return tx.one(
            "INSERT INTO events (agent, thread, kind, body, source, dedupe, external)"
            " VALUES (:a, :t, :k, :b, :s, :d, :x) ON CONFLICT (dedupe) DO NOTHING RETURNING id",
            int,
            a=agent,
            t=thread,
            k=kind,
            b=body,
            s=source,
            d=dedupe,
            x=int(external),
        )
    return tx.value(
        "INSERT INTO events (agent, thread, kind, body, source, external)"
        " VALUES (:a, :t, :k, :b, :s, :x) RETURNING id",
        a=agent,
        t=thread,
        k=kind,
        b=body,
        s=source,
        x=int(external),
    )


def thread_saw_external(db: LiteWriter | Tx, agent: str, thread: str) -> bool:
    """True when an event from outside reached this agent's thread before: its provider
    session holds that content, so the quarantine goes on."""
    return bool(
        db.value(
            "SELECT count(*) FROM events WHERE agent = :a AND thread = :t AND external = 1",
            a=agent,
            t=thread,
        )
    )


def claim_events(tx: Tx, agent: str, thread: str, run_id: int) -> list[Event]:
    """Mark every pending event of one agent and thread as running: one run handles the batch."""
    return tx.query(
        "UPDATE events SET status = 'running', attempts = attempts + 1, run_id = :r"
        " WHERE status = 'pending' AND agent = :a AND thread = :t"
        f"{_READY} RETURNING {_EVENT_COLS}",
        Event,
        a=agent,
        t=thread,
        r=run_id,
    )


def finish_events(tx: Tx, run_id: int, status: str) -> None:
    tx.execute("UPDATE events SET status = :s WHERE run_id = :r", s=status, r=run_id)


def interrupted(tx: Tx, run_id: int, task_id: int | None) -> None:
    """Bench stopped during a run: the run failed, its events go back to the inbox, and the
    task waits to run again (it has no result)."""
    end_run(tx, run_id, "failed", None, "", "bench stopped during the run")
    tx.execute(
        "UPDATE events SET status = 'pending', run_id = NULL WHERE run_id = :r AND status = 'running'",
        r=run_id,
    )
    if task_id is not None:
        tx.execute(
            "UPDATE tasks SET status = 'queued' WHERE id = :i AND status = 'running'", i=task_id
        )


def recover(tx: Tx, max_attempts: int = 3) -> int:
    """After a crash: running events go back to pending, until they failed too often."""
    tx.execute(
        "UPDATE runs SET status = 'failed', ended = datetime('now'),"
        " summary = 'bench stopped during the run' WHERE status = 'running'"
    )
    # A chat whose message failed too often says so, with Retry (render_message).
    for agent, thread in tx.query(
        "SELECT DISTINCT agent, thread FROM events WHERE status = 'running' AND attempts >= :m"
        " AND (thread IN ('chat', 'me') OR thread LIKE 'dm:%')",
        _AgentThread,
        m=max_attempts,
    ):
        add_message(tx, thread, "system", "failed: Bench stopped during the run.", agent=agent)
    tx.execute(
        "UPDATE events SET status = 'failed' WHERE status = 'running' AND attempts >= :m",
        m=max_attempts,
    )
    n: int = tx.value(
        "SELECT count(*) FROM events WHERE status = 'running' AND attempts < :m", m=max_attempts
    )
    tx.execute("UPDATE events SET status = 'pending', run_id = NULL WHERE status = 'running'")
    tx.execute("UPDATE tasks SET status = 'queued' WHERE status = 'running'")
    # A queued task with nothing left in its inbox would wait forever: it failed.
    tx.execute(
        "UPDATE tasks SET status = 'failed', updated = datetime('now'),"
        " result = 'Bench stopped during this task more than once, so it gave up. Press Retry.'"
        f" WHERE status = 'queued' AND {_NO_EVENTS}"
    )
    tx.execute(
        "DELETE FROM locks WHERE task_id NOT IN"
        " (SELECT id FROM tasks WHERE status IN ('queued', 'running', 'waiting'))"
    )
    return n


@dataclass(frozen=True, slots=True)
class _AgentThread:
    agent: str
    thread: str

    def __iter__(self):
        return iter((self.agent, self.thread))


_NO_EVENTS = (
    "NOT EXISTS (SELECT 1 FROM events e WHERE e.thread = 'task:' || tasks.id"
    " AND e.status IN ('pending', 'running'))"
)


def note_task(tx: Tx, task: Task, text: str, extra: str = "") -> None:
    """You add a note to a task: it wakes the agent in the same session (a person's task only
    keeps the note)."""
    add_message(tx, task_thread(task.id), "you", text)
    if is_person(task.agent):
        return
    add_event(tx, task.agent, task_thread(task.id), "message", text + extra, source="you")
    if task.status in ("done", "failed"):
        set_task_status(tx, task.id, "queued")


def person_tasks(db: LiteWriter) -> list[Task]:
    """Open tasks for people: you pass each one on, then mark it done."""
    return db.query(
        f"SELECT {_TASK_COLS} FROM tasks WHERE agent LIKE '@%' AND status = 'waiting'"
        " ORDER BY id LIMIT 30",
        Task,
    )


def stuck_tasks(db: LiteWriter, minutes: int = 10) -> list[int]:
    """Queued tasks that nothing will start: no event waits for them, and they are old."""
    return db.query(
        f"SELECT id FROM tasks WHERE status = 'queued' AND {_NO_EVENTS}"
        " AND updated < datetime('now', :m) ORDER BY id",
        int,
        m=f"-{minutes} minutes",
    )


def retry_task(tx: Tx, task_id: int, by: str = "you") -> bool:
    """Run a failed, cancelled or stuck task again: same brief, a fresh provider session."""
    task = get_task(tx, task_id)
    if task is None or task.status in ("running", "waiting"):
        return False
    if task.status == "queued" and tx.value(
        "SELECT count(*) FROM events WHERE thread = :t AND status IN ('pending', 'running')",
        t=task_thread(task_id),
    ):
        return False
    before = (
        f"\n\nThe last attempt ended {task.status}:\n{task.result[:2000]}" if task.result else ""
    )
    body = f"Retry this task from the start.{before}\n\nThe brief:\n{task.brief}"
    tx.execute(
        "UPDATE tasks SET status = 'queued', result = '', updated = datetime('now') WHERE id = :i",
        i=task_id,
    )
    drop_session(tx, task.agent, task_thread(task_id))
    audit.record(tx, "retry", f"task #{task_id}", f"was {task.status}", actor=by, task_id=task_id)
    add_message(tx, task_thread(task_id), "you", "Retry.")
    add_event(tx, task.agent, task_thread(task_id), "retry", body, source="you")
    return True


def has_pending(db: LiteWriter, agent: str, thread: str) -> bool:
    return (
        db.one(
            "SELECT id FROM events WHERE status = 'pending' AND agent = :a AND thread = :t"
            f"{_READY} LIMIT 1",
            int,
            a=agent,
            t=thread,
        )
        is not None
    )


# Runs and sessions ------------------------------------------------------------

_RUN_COLS = (
    "id, agent, thread, provider, session_id, status, exit_code, summary, started, ended,"
    " cost, tokens, turns"
)


def start_run(tx: Tx, agent: str, thread: str, provider: str) -> int:
    return tx.value(
        "INSERT INTO runs (agent, thread, provider) VALUES (:a, :t, :p) RETURNING id",
        a=agent,
        t=thread,
        p=provider,
    )


def end_run(
    tx: Tx,
    run_id: int,
    status: str,
    exit_code: int | None,
    session_id: str,
    summary: str,
    cost: float | None = None,
    tokens: int | None = None,
    turns: int | None = None,
) -> None:
    tx.execute(
        "UPDATE runs SET status = :s, exit_code = :x, session_id = :sid, summary = :m,"
        " cost = :c, tokens = :tk, turns = :tu, ended = datetime('now') WHERE id = :r",
        s=status,
        x=exit_code,
        sid=session_id,
        m=summary[:500],
        c=cost,
        tk=tokens,
        tu=turns,
        r=run_id,
    )


def task_cost(db: LiteWriter, task_id: int) -> float | None:
    """What a task's runs cost, when the provider reports it."""
    return db.value(
        "SELECT sum(cost) FROM runs WHERE thread = :t AND cost IS NOT NULL", t=task_thread(task_id)
    )


def set_pr(tx: Tx, task_id: int, url: str) -> None:
    tx.execute("UPDATE tasks SET pr = :u WHERE id = :i", u=url, i=task_id)


def get_run(db: LiteWriter, run_id: int) -> Run | None:
    return db.one(f"SELECT {_RUN_COLS} FROM runs WHERE id = :r", Run, r=run_id)


def list_runs(db: LiteWriter, thread: str = "", limit: int = 50) -> list[Run]:
    """The newest runs first: all of them, or one thread's."""
    return db.query(
        f"SELECT {_RUN_COLS} FROM runs WHERE (:t = '' OR thread = :t) ORDER BY id DESC LIMIT :n",
        Run,
        t=thread,
        n=limit,
    )


def running_runs(db: LiteWriter) -> list[Run]:
    return db.query(f"SELECT {_RUN_COLS} FROM runs WHERE status = 'running' ORDER BY id", Run)


def get_session(db: LiteWriter, agent: str, thread: str) -> Session | None:
    return db.one(
        "SELECT agent, thread, provider, session_id, runs FROM sessions"
        " WHERE agent = :a AND thread = :t",
        Session,
        a=agent,
        t=thread,
    )


def save_session(tx: Tx, agent: str, thread: str, provider: str, session_id: str) -> None:
    tx.execute(
        "INSERT INTO sessions (agent, thread, provider, session_id, runs)"
        " VALUES (:a, :t, :p, :s, 1) ON CONFLICT (agent, thread) DO UPDATE SET"
        " runs = CASE WHEN session_id = excluded.session_id THEN runs + 1 ELSE 1 END,"
        " provider = excluded.provider, session_id = excluded.session_id,"
        " updated = datetime('now')",
        a=agent,
        t=thread,
        p=provider,
        s=session_id,
    )


def drop_session(tx: Tx, agent: str, thread: str) -> None:
    tx.execute("DELETE FROM sessions WHERE agent = :a AND thread = :t", a=agent, t=thread)


# Tasks ------------------------------------------------------------------------

_TASK_COLS = (
    "id, agent, project, title, brief, status, parent_id, requested_by, result, created, updated,"
    " batch, workdir, branch, base, origin, pr"
)


def add_task(
    tx: Tx,
    agent: str,
    title: str,
    brief: str,
    project: str = "",
    parent_id: int | None = None,
    requested_by: str = "you",
    batch: str = "",
    origin: str = "",
    card: bool = False,
    external: bool = False,
) -> int:
    """Create a task and the event that wakes its agent. `origin` is the thread it started in;
    with `card`, that thread shows a live card of the task. A task for a person (`@Name`)
    waits for you to mark it done; no agent runs it."""
    task_id: int = tx.value(
        "INSERT INTO tasks (agent, project, title, brief, parent_id, requested_by, batch, origin,"
        " status) VALUES (:a, :p, :t, :b, :parent, :by, :batch, :o, :s) RETURNING id",
        a=agent,
        p=project,
        t=title,
        b=brief,
        parent=parent_id,
        by=requested_by,
        batch=batch,
        o=origin,
        s="waiting" if is_person(agent) else "queued",
    )
    if origin and card:
        add_message(tx, origin, "task", str(task_id), agent=agent)
    if not is_person(agent):
        add_event(
            tx, agent, task_thread(task_id), "task", brief, source=requested_by, external=external
        )
    add_message(
        tx,
        task_thread(task_id),
        "you" if requested_by == "you" else "agent",
        brief,
        agent=requested_by if requested_by != "you" else "",
    )
    return task_id


def get_task(db: LiteWriter | Tx, task_id: int) -> Task | None:
    return db.one(f"SELECT {_TASK_COLS} FROM tasks WHERE id = :i", Task, i=task_id)


def finished_since(db: LiteWriter, since: str) -> list[Task]:
    """Tasks that ended (done or failed) after a SQLite stamp, the oldest first."""
    return db.query(
        f"SELECT {_TASK_COLS} FROM tasks WHERE status IN ('done', 'failed')"
        " AND updated > :s ORDER BY updated LIMIT 50",
        Task,
        s=since,
    )


def task_home(task: Task | None) -> str:
    """The chat a task reports to: where it started, else its project agent's chat, else
    your chat with the lead."""
    if task is None:
        return CHAT
    return task.origin or (dm_thread(task.project) if task.project else CHAT)


def list_tasks(
    db: LiteWriter, status: str = "", agent: str = "", project: str = "", limit: int = 100
) -> list[Task]:
    where = ["1"]
    if status == "open":
        where.append("status IN ('queued', 'running', 'waiting')")
    elif status:
        where.append("status = :s")
    if agent:
        where.append("agent = :a")
    if project:
        where.append("project = :p")
    return db.query(
        f"SELECT {_TASK_COLS} FROM tasks WHERE {' AND '.join(where)}"
        " ORDER BY CASE status WHEN 'waiting' THEN 0 WHEN 'running' THEN 1"
        " WHEN 'queued' THEN 2 ELSE 3 END, id DESC LIMIT :n",
        Task,
        s=status,
        a=agent,
        p=project,
        n=limit,
    )


def set_task_status(tx: Tx, task_id: int, status: str, result: str | None = None) -> None:
    if status in ("done", "failed", "cancelled"):
        release_locks(tx, task_id)
    if result is None:
        tx.execute(
            "UPDATE tasks SET status = :s, updated = datetime('now') WHERE id = :i",
            s=status,
            i=task_id,
        )
    else:
        tx.execute(
            "UPDATE tasks SET status = :s, result = :r, updated = datetime('now') WHERE id = :i",
            s=status,
            r=result,
            i=task_id,
        )


def ancestors(db: LiteWriter, task_id: int) -> list[int]:
    """The ids of a task's parent, its parent's parent, and so on."""
    return db.query(
        "WITH RECURSIVE up(id, parent_id) AS ("
        " SELECT id, parent_id FROM tasks WHERE id = :i"
        " UNION ALL SELECT t.id, t.parent_id FROM tasks t JOIN up ON t.id = up.parent_id)"
        " SELECT id FROM up WHERE id != :i",
        int,
        i=task_id,
    )


def task_depth(db: LiteWriter, task_id: int) -> int:
    """How many parents a task has: the engine refuses delegation past a limit."""
    return (
        db.value(
            "WITH RECURSIVE up(id, parent_id, d) AS ("
            " SELECT id, parent_id, 0 FROM tasks WHERE id = :i"
            " UNION ALL SELECT t.id, t.parent_id, up.d + 1 FROM tasks t JOIN up ON t.id = up.parent_id)"
            " SELECT max(d) FROM up",
            i=task_id,
        )
        or 0
    )


def open_descendants(db: LiteWriter | Tx, task_id: int) -> list[int]:
    """The open subtasks of a task, at any depth."""
    return db.query(
        "WITH RECURSIVE down(id) AS (SELECT id FROM tasks WHERE parent_id = :i"
        " UNION ALL SELECT t.id FROM tasks t JOIN down ON t.parent_id = down.id)"
        " SELECT id FROM tasks WHERE id IN (SELECT id FROM down)"
        " AND status IN ('queued', 'running', 'waiting') ORDER BY id",
        int,
        i=task_id,
    )


def cancel_tree(tx: Tx, task_id: int) -> list[int]:
    """Cancel a task and every open subtask under it. Returns the ids cancelled (none: it was
    not open)."""
    task = get_task(tx, task_id)
    if task is None or task.status not in OPEN_TASK_STATES:
        return []
    ids = [task_id, *open_descendants(tx, task_id)]
    for i in ids:
        cancel_task(tx, i)
    return ids


def restore_task(tx: Tx, task_id: int) -> list[int]:
    """Undo a cancel: the task (and the subtasks cancelled with it) go back to queued, in the
    same thread and provider session, and the agent goes on where it stopped."""
    task = get_task(tx, task_id)
    if task is None or task.status != "cancelled":
        return []
    ids = [task_id] + [
        i
        for i in tx.query(
            "WITH RECURSIVE kids(id) AS (SELECT id FROM tasks WHERE parent_id = :p"
            " UNION ALL SELECT t.id FROM tasks t JOIN kids k ON t.parent_id = k.id)"
            " SELECT tasks.id FROM tasks JOIN kids ON kids.id = tasks.id"
            " WHERE tasks.status = 'cancelled' AND tasks.updated >= :when",
            int,
            p=task_id,
            when=task.updated,
        )
    ]
    for i in ids:
        t = get_task(tx, i)
        if t is None:
            continue
        tx.execute(
            "UPDATE tasks SET status = 'queued', result = '', updated = datetime('now')"
            " WHERE id = :i",
            i=i,
        )
        tx.execute(
            "UPDATE events SET status = 'pending' WHERE thread = :t AND status = 'cancelled'",
            t=task_thread(i),
        )
        if not is_person(t.agent):
            add_event(
                tx,
                t.agent,
                task_thread(i),
                "restore",
                "The user cancelled this task and has now restored it. Go on where you stopped.",
                source="you",
            )
        else:
            tx.execute("UPDATE tasks SET status = 'waiting' WHERE id = :i", i=i)
    add_message(tx, task_thread(task_id), "you", "Restored.")
    audit.record(tx, "undo", f"task #{task_id} restored", " ".join(f"#{i}" for i in ids[1:]))
    return ids


def cancel_task(tx: Tx, task_id: int) -> bool:
    task = get_task(tx, task_id)
    if task is None or task.status not in OPEN_TASK_STATES:
        return False
    set_task_status(tx, task_id, "cancelled")
    tx.execute(
        "UPDATE events SET status = 'cancelled' WHERE thread = :t AND status = 'pending'",
        t=task_thread(task_id),
    )
    tx.execute(
        "UPDATE approvals SET status = 'cancelled' WHERE task_id = :i AND status = 'pending'",
        i=task_id,
    )
    return True


# Messages (outbox + conversation) ----------------------------------------------

_MSG_COLS = "id, thread, role, agent, body, created, ref"


def add_message(
    tx: Tx, thread: str, role: str, body: str, agent: str = "", ref: int | None = None
) -> int:
    return tx.value(
        "INSERT INTO messages (thread, role, agent, body, ref) VALUES (:t, :r, :a, :b, :f)"
        " RETURNING id",
        t=thread,
        r=role,
        a=agent,
        b=body,
        f=ref,
    )


def get_message(db: LiteWriter, message_id: int) -> Message | None:
    return db.one(f"SELECT {_MSG_COLS} FROM messages WHERE id = :i", Message, i=message_id)


def list_messages(db: LiteWriter, thread: str, limit: int = 200, after: int = 0) -> list[Message]:
    rows = db.query(
        f"SELECT {_MSG_COLS} FROM messages WHERE thread = :t AND id > :after"
        " ORDER BY id DESC LIMIT :n",
        Message,
        t=thread,
        after=after,
        n=limit,
    )
    return rows[::-1]


LOG_FILTERS = ("all", "notes", "meeting", "mail", "teams", "github", "file")


def log_messages(
    db: LiteWriter,
    limit: int = 150,
    before: int = 0,
    kind: str = "all",
    open_only: bool = False,
) -> list[Message]:
    """Your log. `kind` keeps your notes and the agents' answers ('notes') or one kind of
    card; `open_only` hides cards you marked done."""
    where = "thread = :t"
    if kind == "notes":
        where += " AND role != 'item'"
    elif kind in ITEM_KINDS:
        where += (
            " AND role = 'item' AND CAST(body AS INTEGER) IN (SELECT id FROM items WHERE kind = :k)"
        )
    if open_only:
        where += (
            " AND NOT (role = 'item' AND CAST(body AS INTEGER) IN"
            " (SELECT id FROM items WHERE status = 'done'))"
        )
    rows = db.query(
        f"SELECT {_MSG_COLS} FROM messages WHERE {where}"
        " AND (:before = 0 OR id < :before) ORDER BY id DESC LIMIT :n",
        Message,
        t=ME,
        k=kind,
        before=before,
        n=limit,
    )
    return rows[::-1]


def say(tx: Tx, agent: str, body: str, lead: str = "", source: str = "you") -> int:
    """You wrote to an agent: the lead's chat is `chat`, another agent's is `dm:<agent>`."""
    thread = chat_thread(agent, lead or agent)
    add_message(tx, thread, "you", body)
    event_id = add_event(tx, agent, thread, "message", body, source=source)
    assert event_id is not None
    return event_id


def post(tx: Tx, thread: str, body: str, agents: list[str], note: str = "") -> None:
    """You wrote in a thread: store the message and wake each agent it goes to. `note` goes
    to the agents only (the real paths of attached files)."""
    add_message(tx, thread, "you", body)
    for agent in agents:
        add_event(tx, agent, thread, "message", body + note, source="you")


def mark_read(tx: Tx, thread: str) -> None:
    tx.execute(
        "INSERT INTO reads (thread, last) VALUES (:t, coalesce((SELECT max(id) FROM messages"
        " WHERE thread = :t), 0)) ON CONFLICT (thread) DO UPDATE SET last = excluded.last",
        t=thread,
    )


def unread(db: LiteWriter) -> dict[str, int]:
    """New messages from agents and sources per thread, since you last looked."""
    rows = db.query(
        "SELECT m.thread, count(*) AS n FROM messages m LEFT JOIN reads r ON r.thread = m.thread"
        " WHERE m.role != 'you' AND m.id > coalesce(r.last, 0)"
        " AND (m.thread IN ('chat', 'me') OR m.thread LIKE 'dm:%')"
        " GROUP BY m.thread",
        _Unread,
    )
    return {r.thread: r.n for r in rows}


@dataclass(frozen=True, slots=True)
class _Unread:
    thread: str
    n: int


def tasks_by_id(db: LiteWriter, ids: list[int]) -> dict[int, Task]:
    if not ids:
        return {}
    marks = ", ".join(str(i) for i in ids)
    return {
        t.id: t for t in db.query(f"SELECT {_TASK_COLS} FROM tasks WHERE id IN ({marks})", Task)
    }


# Items (what came in: your log) ---------------------------------------------------

ITEM_KINDS = ("meeting", "mail", "teams", "github", "file", "note")


@dataclass(frozen=True, slots=True)
class Item:
    id: int
    source: str
    kind: str
    title: str
    body: str
    path: str
    url: str
    status: str
    task_id: int | None
    created: str
    project: str = ""


_ITEM_COLS = "id, source, kind, title, body, path, url, status, task_id, created, project"


def add_item(
    tx: Tx,
    source: str,
    kind: str,
    title: str,
    body: str = "",
    path: str = "",
    url: str = "",
    key: str = "",
    project: str = "",
) -> int | None:
    """Something came in: keep it and put its card in your log. `project` is the project agent
    it is for, when Bench can tell. A key seen before adds nothing."""
    if key and not mark_seen(tx, source, key):
        return None
    item_id: int = tx.value(
        "INSERT INTO items (source, kind, title, body, path, url, project)"
        " VALUES (:s, :k, :t, :b, :p, :u, :proj) RETURNING id",
        s=source,
        k=kind if kind in ITEM_KINDS else "file",
        t=title[:300],
        b=body[:20_000],
        p=path,
        u=url,
        proj=project,
    )
    add_message(tx, ME, "item", str(item_id), agent=source)
    return item_id


def get_item(db: LiteWriter, item_id: int) -> Item | None:
    return db.one(f"SELECT {_ITEM_COLS} FROM items WHERE id = :i", Item, i=item_id)


def items_by_id(db: LiteWriter, ids: list[int]) -> dict[int, Item]:
    if not ids:
        return {}
    marks = ", ".join(str(i) for i in ids)
    return {
        i.id: i for i in db.query(f"SELECT {_ITEM_COLS} FROM items WHERE id IN ({marks})", Item)
    }


def item_for_task(tx: Tx, task_id: int) -> int | None:
    return tx.one("SELECT id FROM items WHERE task_id = :t", int, t=task_id)


def link_item(tx: Tx, item_id: int, task_id: int) -> None:
    tx.execute(
        "UPDATE items SET task_id = :t, updated = datetime('now') WHERE id = :i",
        t=task_id,
        i=item_id,
    )


def set_item_status(tx: Tx, item_id: int, status: str) -> bool:
    return (
        tx.one(
            "UPDATE items SET status = :s, updated = datetime('now') WHERE id = :i RETURNING id",
            int,
            s=status,
            i=item_id,
        )
        is not None
    )


# Approvals ---------------------------------------------------------------------

_APPROVAL_COLS = (
    "id, task_id, agent, thread, question, options, answer, status, created, kind, answered, by"
)


def add_approval(
    tx: Tx, agent: str, thread: str, question: str, options: list[str], kind: str = "question"
) -> int:
    """A question for you. A `permission` comes from a run that is still waiting for it."""
    task_id = thread_task_id(thread)
    approval_id: int = tx.value(
        "INSERT INTO approvals (task_id, agent, thread, question, options, kind)"
        " VALUES (:task, :a, :t, :q, :o, :k) RETURNING id",
        task=task_id,
        a=agent,
        t=thread,
        q=question,
        o=dumps(options),
        k=kind,
    )
    # One bubble per place: it shows the question, then your answer under it.
    add_message(tx, thread, "ask", question, agent=agent, ref=approval_id)
    if kind in ("permission", "budget", "disk"):
        return approval_id  # a budget or disk card lives in Needs you only
    if task_id is not None:
        set_task_status(tx, task_id, "waiting")
    if not is_talk(thread):
        task = get_task(tx, task_id) if task_id is not None else None
        add_message(tx, task_home(task), "ask", question, agent=agent, ref=approval_id)
    return approval_id


def answer_approval(tx: Tx, approval_id: int, answer: str, hold: int = 0) -> Approval | None:
    """Store your answer and wake the agent that asked. None when nothing is pending.

    `hold` seconds keep the answer from the agent, so you can undo it (`undo_answer`). An
    answer that approves an upgrade goes to the supervisor at once and has no undo."""
    approval = tx.one(
        f"UPDATE approvals SET answer = :ans, status = 'answered', by = 'you',"
        f" answered = datetime('now') WHERE id = :i AND status = 'pending'"
        f" RETURNING {_APPROVAL_COLS}",
        Approval,
        ans=answer,
        i=approval_id,
    )
    if approval is None:
        return None
    if approval.kind == "permission":
        return approval  # the run that asked is still waiting: it reads the answer itself
    if approval.kind == "budget":
        budget.answer(tx, budget.who_of(approval.thread), answer)
        return approval  # no agent hears it: the dispatcher starts the waiting runs
    if approval.kind == "disk":
        return approval  # the dispatcher checks the disk again
    audit.record(
        tx,
        "answer",
        f"#{approval.id} {approval.question}"[:300],
        answer[:500],
        agent=approval.agent,
        task_id=approval.task_id,
    )
    upgrade = upgrade_for_approval(tx, approval.id)
    if upgrade is not None and is_yes(answer):
        # The supervisor takes it from here; the agent hears back when the upgrade ends.
        set_upgrade(tx, upgrade.id, "requested")
        return approval
    if upgrade is not None:
        set_upgrade(tx, upgrade.id, "rejected", detail=answer)
    body = f"You asked (#{approval.id}): {approval.question}\nThe user answered: {answer}"
    if approval.task_id is not None:
        set_task_status(tx, approval.task_id, "queued")
    event_id = add_event(tx, approval.agent, approval.thread, "answer", body, source="you")
    if hold > 0:
        tx.execute(
            "UPDATE events SET not_before = datetime('now', :h) WHERE id = :e",
            h=f"+{hold} seconds",
            e=event_id,
        )
    if approval.kind == "retry":
        until = tx.value("SELECT not_before FROM events WHERE id = :e", e=event_id)
        _release_held(tx, approval.thread, until)
    return approval


@dataclass(frozen=True, slots=True)
class Held:
    """An answer you can still take back: the agent has not seen it yet."""

    approval_id: int
    agent: str
    question: str
    answer: str


def held_answers(db: LiteWriter) -> list[Held]:
    return db.query(
        "SELECT a.id, a.agent, a.question, a.answer FROM approvals a JOIN events e"
        " ON e.thread = a.thread AND e.kind = 'answer' AND e.status = 'pending'"
        " AND e.body LIKE 'You asked (#' || a.id || ')%'"
        " WHERE a.status = 'answered' AND e.not_before > datetime('now') ORDER BY a.id",
        Held,
    )


def undo_answer(tx: Tx, approval_id: int) -> bool:
    """Take an answer back while the agent has not seen it: the question waits for you again."""
    approval = tx.one(
        f"SELECT {_APPROVAL_COLS} FROM approvals WHERE id = :i AND status = 'answered'",
        Approval,
        i=approval_id,
    )
    if approval is None:
        return False
    gone = tx.query(
        "DELETE FROM events WHERE thread = :t AND kind = 'answer' AND status = 'pending'"
        " AND not_before > datetime('now') AND body LIKE :b RETURNING id",
        int,
        t=approval.thread,
        b=f"You asked (#{approval.id})%",
    )
    if not gone:
        return False
    if approval.kind == "retry":  # what the answer released waits again
        tx.execute(
            "UPDATE events SET not_before = :h WHERE thread = :t AND status = 'pending'"
            " AND not_before > datetime('now')",
            h=HELD,
            t=approval.thread,
        )
    tx.execute(
        "UPDATE approvals SET status = 'pending', answer = '', by = '', answered = ''"
        " WHERE id = :i",
        i=approval.id,
    )
    audit.record(
        tx, "undo", f"answer to #{approval.id}", approval.answer[:500], agent=approval.agent
    )
    if approval.task_id is not None:
        set_task_status(tx, approval.task_id, "waiting")
    return True


def get_approval(db: LiteWriter, approval_id: int) -> Approval | None:
    return db.one(f"SELECT {_APPROVAL_COLS} FROM approvals WHERE id = :i", Approval, i=approval_id)


HELD = "9999-12-31 00:00:00"  # an event that waits for your answer, not for a time


def hold_event(tx: Tx, event_id: int) -> None:
    tx.execute("UPDATE events SET not_before = :h WHERE id = :e", h=HELD, e=event_id)


def _release_held(tx: Tx, thread: str, until: str | None) -> None:
    """Your answer releases what waited for it, with the answer (and its undo time)."""
    tx.execute(
        "UPDATE events SET not_before = :u WHERE thread = :t AND not_before = :h",
        u=until,
        t=thread,
        h=HELD,
    )


def expire_permissions(tx: Tx, thread: str) -> None:
    """The run ended: its open permission questions need no answer any more."""
    tx.execute(
        "UPDATE approvals SET status = 'expired', by = 'ended', answered = datetime('now')"
        " WHERE thread = :t AND kind = 'permission' AND status = 'pending'",
        t=thread,
    )


def time_out(tx: Tx, approval_id: int) -> None:
    """Nobody answered a permission question in `ask_timeout`: it is a no."""
    tx.execute(
        "UPDATE approvals SET status = 'expired', by = 'timeout', answered = datetime('now')"
        " WHERE id = :i AND status = 'pending'",
        i=approval_id,
    )


def subject(a: Approval) -> str:
    """What a question is about, in a few words: the command of a permission, else the question."""
    if a.kind == "permission" and " wants to " in a.question:
        what = a.question.split(" wants to ", 1)[1].removesuffix("?")
        return what.removeprefix("run: ")
    return a.question


def ask_outcome(a: Approval, ask_minutes: int = 15) -> tuple[str, str]:
    """(tone, line) under a question that ended: what you said, or why it ended without you."""
    if a.status == "answered":
        answer = a.answer.strip()
        low = answer.lower()
        if a.kind != "permission":
            return "ok", f"You answered: {answer}"
        if low.startswith("allow for this task"):
            return "ok", f"You allowed: {subject(a)} (for this task)"
        if low.startswith("allow") or is_yes(low):
            return "ok", f"You allowed: {subject(a)} (once)"
        return "bad", f"You did not allow: {subject(a)}"
    if a.by == "timeout":
        return "bad", f"Not allowed (no answer in {ask_minutes} min)"
    if a.status == "expired":
        return "muted", "Not answered (the run ended first)"
    return "muted", ""


def approvals_by_id(db: LiteWriter, ids: list[int]) -> dict[int, Approval]:
    if not ids:
        return {}
    marks = ",".join(str(int(i)) for i in set(ids))
    rows = db.query(f"SELECT {_APPROVAL_COLS} FROM approvals WHERE id IN ({marks})", Approval)
    return {a.id: a for a in rows}


def is_yes(answer: str) -> bool:
    return answer.strip().lower().split(" ", 1)[0].rstrip(".,!") in (
        "yes",
        "y",
        "ok",
        "approve",
        "approved",
        "go",
    )


def list_approvals(db: LiteWriter, status: str = "pending", thread: str = "") -> list[Approval]:
    return db.query(
        f"SELECT {_APPROVAL_COLS} FROM approvals WHERE status = :s AND (:t = '' OR thread = :t)"
        " ORDER BY id",
        Approval,
        s=status,
        t=thread,
    )


def pending_approval_count(db: LiteWriter | Tx, thread: str) -> int:
    return db.value(
        "SELECT count(*) FROM approvals WHERE thread = :t AND status = 'pending'", t=thread
    )


# Timers ------------------------------------------------------------------------

_TIMER_COLS = "id, agent, prompt, project, cron, next_due, active, last_fired, external"


def add_timer(
    tx: Tx,
    agent: str,
    prompt: str,
    cron: str,
    next_due: str,
    project: str = "",
    by: str = "you",
    external: bool = False,
) -> int:
    timer_id: int = tx.value(
        "INSERT INTO timers (agent, prompt, project, cron, next_due, external)"
        " VALUES (:a, :p, :proj, :c, :d, :x) RETURNING id",
        a=agent,
        p=prompt,
        proj=project,
        c=cron,
        d=next_due,
        x=int(external),
    )
    audit.record(
        tx,
        "timer",
        f"#{timer_id} added",
        f"{cron or next_due}: {prompt[:200]}",
        actor=by,
        agent=agent,
    )
    return timer_id


KEEP_DELETED = "-7 days"  # a deleted timer can come back this long


def list_timers(db: LiteWriter) -> list[Timer]:
    return db.query(
        f"SELECT {_TIMER_COLS} FROM timers WHERE deleted IS NULL ORDER BY active DESC, next_due",
        Timer,
    )


def deleted_timers(db: LiteWriter) -> list[Timer]:
    """Timers deleted in the last 7 days: Undo brings each back."""
    return db.query(
        f"SELECT {_TIMER_COLS} FROM timers WHERE deleted >= datetime('now', :k)"
        " ORDER BY deleted DESC",
        Timer,
        k=KEEP_DELETED,
    )


def due_timers(db: LiteWriter, now: str) -> list[Timer]:
    return db.query(
        f"SELECT {_TIMER_COLS} FROM timers WHERE active = 1 AND deleted IS NULL"
        " AND next_due <= :now ORDER BY next_due",
        Timer,
        now=now,
    )


def fire_timer(tx: Tx, timer_id: int, now: str, next_due: str | None) -> None:
    """A follow-up (no cron) fires once; a schedule moves to its next time."""
    tx.execute(
        "UPDATE timers SET last_fired = :now, next_due = :next,"
        " active = CASE WHEN :next IS NULL THEN 0 ELSE active END WHERE id = :i",
        now=now,
        next=next_due,
        i=timer_id,
    )


def set_timer_active(tx: Tx, timer_id: int, active: bool) -> bool:
    return (
        tx.one(
            "UPDATE timers SET active = :a WHERE id = :i RETURNING id",
            int,
            a=int(active),
            i=timer_id,
        )
        is not None
    )


def delete_timer(tx: Tx, timer_id: int, by: str = "you") -> bool:
    """A soft delete: the timer stops now and stays 7 days, so Undo can bring it back."""
    tx.execute("DELETE FROM timers WHERE deleted < datetime('now', :k)", k=KEEP_DELETED)
    gone = tx.one(
        "UPDATE timers SET deleted = datetime('now') WHERE id = :i AND deleted IS NULL"
        " RETURNING id",
        int,
        i=timer_id,
    )
    if gone is not None:
        audit.record(tx, "timer", f"#{timer_id} deleted", actor=by)
    return gone is not None


def purge_timers(tx: Tx) -> None:
    """Timers deleted more than 7 days ago are gone for good."""
    tx.execute("DELETE FROM timers WHERE deleted < datetime('now', :k)", k=KEEP_DELETED)


def expire_card(tx: Tx, thread: str) -> None:
    """A card that is no longer true (the disk has space again) leaves Needs you."""
    tx.execute(
        "UPDATE approvals SET status = 'expired', by = 'ended', answered = datetime('now')"
        " WHERE thread = :t AND status = 'pending'",
        t=thread,
    )


def restore_timer(tx: Tx, timer_id: int) -> bool:
    """Undo a delete (within 7 days). A schedule whose time passed moves to its next time at
    the scheduler's next turn: it fires once, not once per missed slot."""
    back = tx.one(
        "UPDATE timers SET deleted = NULL WHERE id = :i AND deleted >= datetime('now', :k)"
        " RETURNING id",
        int,
        i=timer_id,
        k=KEEP_DELETED,
    )
    if back is not None:
        audit.record(tx, "undo", f"timer #{timer_id} restored")
    return back is not None


# Sources: keys already turned into events -----------------------------------------


def mark_seen(tx: Tx, source: str, key: str) -> bool:
    """True the first time a source reports a key."""
    return (
        tx.one(
            "INSERT INTO seen (source, key) VALUES (:s, :k) ON CONFLICT DO NOTHING RETURNING key",
            str,
            s=source,
            k=key,
        )
        is not None
    )


# Status ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Counts:
    pending_events: int
    open_tasks: int
    waiting_tasks: int
    pending_approvals: int
    running: int


def counts(db: LiteWriter) -> Counts:
    row = db.one(
        "SELECT (SELECT count(*) FROM events WHERE status = 'pending'),"
        " (SELECT count(*) FROM tasks WHERE status IN ('queued', 'running', 'waiting')),"
        " (SELECT count(*) FROM tasks WHERE status = 'waiting'),"
        " (SELECT count(*) FROM approvals WHERE status = 'pending'),"
        " (SELECT count(*) FROM runs WHERE status = 'running')",
        Counts,
    )
    assert row is not None
    return row


# Delegation: subtasks, batches ---------------------------------------------------


def open_children(db: LiteWriter | Tx, task_id: int) -> int:
    return db.value(
        "SELECT count(*) FROM tasks WHERE parent_id = :i"
        " AND status IN ('queued', 'running', 'waiting')",
        i=task_id,
    )


def batch_tasks(tx: Tx, task: Task) -> list[Task]:
    """The siblings of a task in its batch: same parent, same requester, same batch name."""
    return tx.query(
        f"SELECT {_TASK_COLS} FROM tasks WHERE parent_id IS :p AND requested_by = :by"
        " AND batch = :b ORDER BY id",
        Task,
        p=task.parent_id,
        by=task.requested_by,
        b=task.batch,
    )


def children(db: LiteWriter, task_id: int) -> list[Task]:
    return db.query(
        f"SELECT {_TASK_COLS} FROM tasks WHERE parent_id = :i ORDER BY id", Task, i=task_id
    )


def count_open_tasks(db: LiteWriter) -> int:
    return db.value("SELECT count(*) FROM tasks WHERE status IN ('queued', 'running', 'waiting')")


def count_children(db: LiteWriter, parent_id: int | None, requested_by: str) -> int:
    """Open subtasks of one parent (or of one agent's chat, when parent_id is None)."""
    return db.value(
        "SELECT count(*) FROM tasks WHERE parent_id IS :p AND requested_by = :by"
        " AND status IN ('queued', 'running', 'waiting')",
        p=parent_id,
        by=requested_by,
    )


def pending_threads(db: LiteWriter) -> list[tuple[str, str]]:
    """Every (agent, thread) with pending events, oldest first."""
    rows = db.query(
        f"SELECT agent || char(31) || thread FROM events WHERE status = 'pending'{_READY}"
        " GROUP BY agent, thread ORDER BY min(id)",
        str,
    )
    return [cast(tuple[str, str], tuple(r.split(chr(31), 1))) for r in rows]


def set_workdir(tx: Tx, task_id: int, workdir: str, branch: str, base: str) -> None:
    tx.execute(
        "UPDATE tasks SET workdir = :w, branch = :b, base = :base WHERE id = :i",
        w=workdir,
        b=branch,
        base=base,
        i=task_id,
    )


# Repo locks ------------------------------------------------------------------------


def take_lock(tx: Tx, repo: str, task_id: int) -> bool:
    """True when the task holds the repo now (it may already have held it)."""
    holder = tx.one("SELECT task_id FROM locks WHERE repo = :r", int, r=repo)
    if holder is None:
        tx.execute("INSERT INTO locks (repo, task_id) VALUES (:r, :t)", r=repo, t=task_id)
        return True
    return holder == task_id


def lock_holder(db: LiteWriter, repo: str) -> int | None:
    return db.one("SELECT task_id FROM locks WHERE repo = :r", int, r=repo)


def release_locks(tx: Tx, task_id: int) -> None:
    tx.execute("DELETE FROM locks WHERE task_id = :t", t=task_id)


# Upgrades (Bench changing itself) ----------------------------------------------------


@dataclass(frozen=True, slots=True)
class Upgrade:
    id: int
    task_id: int | None
    requested_by: str
    ref: str
    sha: str
    status: str  # approval | requested | checking | draining | starting | live | failed | rejected
    approval_id: int | None
    detail: str
    created: str
    updated: str


_UPGRADE_COLS = "id, task_id, requested_by, ref, sha, status, approval_id, detail, created, updated"


def add_upgrade(
    tx: Tx, task_id: int | None, requested_by: str, ref: str, status: str, approval_id: int | None
) -> int:
    return tx.value(
        "INSERT INTO upgrades (task_id, requested_by, ref, status, approval_id)"
        " VALUES (:t, :by, :ref, :s, :a) RETURNING id",
        t=task_id,
        by=requested_by,
        ref=ref,
        s=status,
        a=approval_id,
    )


def get_upgrade(tx: Tx, upgrade_id: int) -> Upgrade | None:
    return tx.one(f"SELECT {_UPGRADE_COLS} FROM upgrades WHERE id = :i", Upgrade, i=upgrade_id)


def upgrade_for_approval(tx: Tx, approval_id: int) -> Upgrade | None:
    return tx.one(
        f"SELECT {_UPGRADE_COLS} FROM upgrades WHERE approval_id = :a AND status = 'approval'",
        Upgrade,
        a=approval_id,
    )


def set_upgrade(tx: Tx, upgrade_id: int, status: str, sha: str = "", detail: str = "") -> None:
    tx.execute(
        "UPDATE upgrades SET status = :s, sha = CASE WHEN :sha = '' THEN sha ELSE :sha END,"
        " detail = CASE WHEN :d = '' THEN detail ELSE :d END, updated = datetime('now')"
        " WHERE id = :i",
        s=status,
        sha=sha,
        d=detail,
        i=upgrade_id,
    )


def list_upgrades(db: LiteWriter, limit: int = 20) -> list[Upgrade]:
    return db.query(
        f"SELECT {_UPGRADE_COLS} FROM upgrades ORDER BY id DESC LIMIT :n", Upgrade, n=limit
    )


def failed_upgrades(db: LiteWriter, task_id: int) -> int:
    return db.value(
        "SELECT count(*) FROM upgrades WHERE task_id = :t AND status = 'failed'", t=task_id
    )


def open_upgrades(db: LiteWriter | Tx, task_id: int) -> int:
    return db.value(
        "SELECT count(*) FROM upgrades WHERE task_id = :t"
        " AND status IN ('approval', 'requested', 'checking', 'draining', 'starting')",
        t=task_id,
    )


@dataclass(frozen=True, slots=True)
class Said:
    """The last thing an agent said in a task's thread."""

    thread: str
    body: str


def last_words(db: LiteWriter, ids: list[int]) -> dict[int, str]:
    """For each task: the last message of an agent in its thread (the Tasks list quotes it)."""
    if not ids:
        return {}
    marks = ", ".join(f"'task:{int(i)}'" for i in ids)
    rows = db.query(
        "SELECT m.thread, m.body FROM messages m JOIN (SELECT thread, max(id) AS id FROM messages"
        f" WHERE role = 'agent' AND thread IN ({marks}) GROUP BY thread) last ON m.id = last.id",
        Said,
    )
    return {
        tid: r.body.removeprefix("Asks: ")
        for r in rows
        if (tid := thread_task_id(r.thread)) is not None
    }


@dataclass(frozen=True, slots=True)
class Crew:
    """One subtask's agent and status, for the small stacked avatars of a parent task."""

    parent_id: int
    agent: str
    status: str


def crews(db: LiteWriter, ids: list[int]) -> dict[int, list[Crew]]:
    """For each parent task in `ids`: the agents of its subtasks, in order."""
    if not ids:
        return {}
    marks = ", ".join(str(int(i)) for i in ids)
    out: dict[int, list[Crew]] = {}
    for c in db.query(
        f"SELECT parent_id, agent, status FROM tasks WHERE parent_id IN ({marks}) ORDER BY id",
        Crew,
    ):
        out.setdefault(c.parent_id, []).append(c)
    return out


def child_counts(db: LiteWriter) -> dict[int, tuple[int, int]]:
    """For each parent task: (finished subtasks, all subtasks)."""
    rows = db.query(
        "SELECT parent_id || ':' || sum(status IN ('done', 'failed', 'cancelled')) || ':' || count(*)"
        " FROM tasks WHERE parent_id IS NOT NULL GROUP BY parent_id",
        str,
    )
    out: dict[int, tuple[int, int]] = {}
    for r in rows:
        p, done, total = r.split(":")
        out[int(p)] = (int(done), int(total))
    return out


def failed_for_you(db: LiteWriter, project: str = "", days: int = 3) -> list[Task]:
    """Failed tasks you have not put away (the last few days): they belong in "Needs you"."""
    return db.query(
        f"SELECT {_TASK_COLS} FROM tasks WHERE status = 'failed' AND dismissed = 0"
        " AND updated > datetime('now', :d) AND (:p = '' OR project = :p)"
        " ORDER BY id DESC LIMIT 20",
        Task,
        d=f"-{days} days",
        p=project,
    )


def dismiss_task(tx: Tx, task_id: int) -> None:
    tx.execute("UPDATE tasks SET dismissed = 1 WHERE id = :i", i=task_id)


def hand_over(tx: Tx, task_id: int, agent: str) -> int | None:
    """Give a failed task to another agent: a new task with the same brief, where the old one
    started; the old one leaves "Needs you"."""
    old = get_task(tx, task_id)
    if old is None:
        return None
    brief = (
        f"{old.brief}\n\n(Task #{old.id} for {old.agent} failed: "
        f"{old.result.strip().splitlines()[0][:300] if old.result.strip() else 'no reason given'}.)"
    )
    new_id = add_task(
        tx,
        agent,
        old.title,
        brief,
        old.project,
        old.parent_id,
        old.requested_by,
        old.batch,
        old.origin,
        bool(old.origin),
    )
    dismiss_task(tx, old.id)
    audit.record(tx, "hand", f"task #{old.id} → {agent}", f"new task #{new_id}", task_id=old.id)
    return new_id


# Search ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Hit:
    kind: str  # message | item | task
    ref: int
    project: str
    title: str
    snippet: str


def fts_query(text: str) -> str:
    """What you typed -> an FTS5 query: every word, each as a prefix ('bud' finds 'budget')."""
    words = [w for w in re.findall(r"[\w@.-]+", text.lower()) if w]
    return " ".join(f'"{w}"*' for w in words[:12])


SEARCH_KINDS = ("message", "item", "task", "run", "file")


def search(
    db: LiteWriter, text: str, project: str = "", limit: int = 60, kind: str = ""
) -> list[Hit]:
    q = fts_query(text)
    if not q:
        return []
    return db.query(
        "SELECT kind, CAST(ref AS INTEGER), project, title,"
        " snippet(search, 4, '[[', ']]', ' … ', 18) FROM search"
        " WHERE search MATCH :q AND (:p = '' OR project = :p) AND (:k = '' OR kind = :k)"
        " ORDER BY rank LIMIT :n",
        Hit,
        q=q,
        p=project,
        k=kind,
        n=limit,
    )


def index_run(tx: Tx, run_id: int, agent: str, project: str, text: str) -> None:
    """A run in the search index: what the agent said, the tools it used, the commands."""
    _unindex(tx, "run", str(run_id))
    if text.strip():
        _index(tx, "run", str(run_id), run_id, project, f"Run {run_id} · {agent}", text[:200_000])


def _unindex(tx: Tx, kind: str, key: str) -> None:
    """Take one task, run or file out of the index, by its rowid (no scan of the index)."""
    tx.execute(
        "DELETE FROM search WHERE rowid IN"
        " (SELECT at FROM search_rows WHERE kind = :k AND key = :key)",
        k=kind,
        key=key,
    )
    tx.execute("DELETE FROM search_rows WHERE kind = :k AND key = :key", k=kind, key=key)


def _index(tx: Tx, kind: str, key: str, ref: int, project: str, title: str, body: str) -> None:
    tx.execute(
        "INSERT INTO search (kind, ref, project, title, body) VALUES (:k, :r, :p, :t, :b)",
        k=kind,
        r=ref,
        p=project,
        t=title,
        b=body,
    )
    tx.execute(
        "INSERT OR REPLACE INTO search_rows (kind, key, at) VALUES (:k, :key, last_insert_rowid())",
        k=kind,
        key=key,
    )


def index_files(tx: Tx, changed: list[tuple[str, float, str, str]], gone: list[str]) -> None:
    """Workspace files in the search index: (path, mtime, project, text) for each new or
    changed file; `gone` are paths no longer there."""
    for rel in gone:
        _unindex(tx, "file", rel)
        tx.execute("DELETE FROM search_files WHERE path = :p", p=rel)
    for rel, mtime, project, body in changed:
        _unindex(tx, "file", rel)
        _index(tx, "file", rel, 0, project, rel, body)
        tx.execute(
            "INSERT INTO search_files (path, mtime) VALUES (:p, :m)"
            " ON CONFLICT (path) DO UPDATE SET mtime = excluded.mtime",
            p=rel,
            m=mtime,
        )


def indexed_files(db: LiteWriter) -> dict[str, float]:
    rows = db.query("SELECT path || char(31) || mtime FROM search_files", str)
    return {p: float(m) for p, m in (r.split(chr(31), 1) for r in rows)}


# Your action items -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Action:
    id: int
    text: str
    owner: str
    due: str | None  # local time 'YYYY-MM-DDTHH:MM', or None
    project: str
    source: str  # 'meeting: acme standup', 'task #12'
    link: str  # a page in Bench
    status: str
    reminded: int


_ACTION_COLS = "id, text, owner, due, project, source, link, status, reminded"


def add_action(
    tx: Tx,
    text: str,
    owner: str = "me",
    due: str | None = None,
    project: str = "",
    source: str = "",
    link: str = "",
) -> int:
    return tx.value(
        "INSERT INTO actions (text, owner, due, project, source, link)"
        " VALUES (:t, :o, :d, :p, :s, :l) RETURNING id",
        t=text[:500],
        o=owner.strip() or "me",
        d=due,
        p=project,
        s=source[:200],
        l=link,
    )


def my_actions(db: LiteWriter, project: str = "", everyone: bool = False) -> list[Action]:
    """Open action items (yours unless `everyone`), the soonest due first."""
    mine = "" if everyone else " AND lower(owner) IN ('me', 'you', '')"
    return db.query(
        f"SELECT {_ACTION_COLS} FROM actions WHERE status = 'open'{mine}"
        " AND (:p = '' OR project = :p) ORDER BY due IS NULL, due, id LIMIT 50",
        Action,
        p=project,
    )


def set_action(tx: Tx, action_id: int, status: str) -> bool:
    return (
        tx.one(
            "UPDATE actions SET status = :s WHERE id = :i RETURNING id", int, s=status, i=action_id
        )
        is not None
    )


def due_reminders(db: LiteWriter, now: str) -> list[Action]:
    return db.query(
        f"SELECT {_ACTION_COLS} FROM actions WHERE status = 'open' AND reminded = 0"
        " AND due IS NOT NULL AND due <= :now",
        Action,
        now=now,
    )


def remind(tx: Tx, a: Action) -> None:
    """A due action item: a line in your log, once."""
    tx.execute("UPDATE actions SET reminded = 1 WHERE id = :i", i=a.id)
    where = f" ({a.source})" if a.source else ""
    add_message(tx, ME, "system", f"Reminder: {a.text}{where}", agent="")


# Who calls the API: run tokens, browser sessions, one-time open keys ----------------


@dataclass(frozen=True, slots=True)
class RunToken:
    run_id: int | None
    agent: str
    task_id: int | None
    thread: str
    quarantine: int = 0


def add_run_token(
    tx: Tx,
    digest: str,
    run_id: int | None,
    agent: str,
    task_id: int | None,
    thread: str,
    quarantine: bool = False,
) -> None:
    tx.execute(
        "INSERT INTO run_tokens (hash, run_id, agent, task_id, thread, quarantine)"
        " VALUES (:h, :r, :a, :t, :th, :q)",
        h=digest,
        r=run_id,
        a=agent,
        t=task_id,
        th=thread,
        q=int(quarantine),
    )


def get_run_token(db: LiteWriter | Tx, digest: str) -> RunToken | None:
    return db.one(
        "SELECT run_id, agent, task_id, thread, quarantine FROM run_tokens WHERE hash = :h",
        RunToken,
        h=digest,
    )


def drop_run_token(tx: Tx, digest: str) -> None:
    tx.execute("DELETE FROM run_tokens WHERE hash = :h", h=digest)


def add_web_session(tx: Tx, digest: str, days: int) -> None:
    tx.execute("DELETE FROM web_sessions WHERE expires <= datetime('now')")
    tx.execute(
        "INSERT INTO web_sessions (hash, expires) VALUES (:h, datetime('now', :d))",
        h=digest,
        d=f"+{days} days",
    )


def web_session_left(db: LiteWriter | Tx, digest: str) -> float | None:
    """Days until the session ends; None when there is no such session (or it ended)."""
    return db.one(
        "SELECT julianday(expires) - julianday('now') FROM web_sessions"
        " WHERE hash = :h AND expires > datetime('now')",
        float,
        h=digest,
    )


def renew_web_session(tx: Tx, digest: str, days: int) -> None:
    tx.execute(
        "UPDATE web_sessions SET expires = datetime('now', :d) WHERE hash = :h",
        h=digest,
        d=f"+{days} days",
    )


def add_open_key(tx: Tx, digest: str, seconds: int) -> None:
    tx.execute("DELETE FROM open_keys WHERE expires <= datetime('now')")
    tx.execute(
        "INSERT INTO open_keys (hash, expires) VALUES (:h, datetime('now', :s))",
        h=digest,
        s=f"+{seconds} seconds",
    )


def use_open_key(tx: Tx, digest: str) -> bool:
    """True once for a key that is still good: the key is gone after it."""
    found = tx.one(
        "DELETE FROM open_keys WHERE hash = :h RETURNING expires > datetime('now')",
        int,
        h=digest,
    )
    return bool(found)


# Secrets: when a run last got each one ---------------------------------------------------


def mark_secret_uses(tx: Tx, names: list[str], agent: str) -> None:
    for name in names:
        tx.execute(
            "INSERT INTO secret_uses (name, agent, used) VALUES (:n, :a, datetime('now'))"
            " ON CONFLICT(name) DO UPDATE SET agent = excluded.agent, used = excluded.used",
            n=name,
            a=agent,
        )


def secret_uses(db: LiteWriter) -> dict[str, tuple[str, str]]:
    """name: (the agent of the last run that got it, when)."""
    rows = db.query("SELECT name, agent, used FROM secret_uses", tuple)
    return {r[0]: (r[1], r[2]) for r in rows}
