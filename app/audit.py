"""The audit trail: one row for each permission decision and each thing you did.

- A permission decision (`kind = 'tool'`): an agent asked to use a tool. `actor` says who
  answered: `rules` (the agent's lists in bench.toml), `you`, or `timeout` (no answer in
  `ask_timeout`). `verdict` is `allow` or `deny`. The run and the task are kept, so a run page
  can show each tool call with its verdict.
- Your actions (`actor = 'you'`): an answer, a cancel, a retry, an undo, a rollback, an
  upgrade, a secret or an account change, a settings edit, a timer, a budget.

Rows are never changed. Settings → Activity shows them with filters; `bench audit` prints them
(`--json`, `--csv`). Secret values never go in a row, only names.
"""

import csv
import io
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from litewriter import LiteWriter, Tx

KINDS = (
    "tool",
    "answer",
    "cancel",
    "retry",
    "undo",
    "rollback",
    "upgrade",
    "secret",
    "account",
    "settings",
    "timer",
    "budget",
    "backup",
    "restore",
    "hand",
)
ACTORS = ("you", "rules", "timeout")


def schema(tx: Tx) -> None:
    tx.execute(
        "CREATE TABLE IF NOT EXISTS audit (id INTEGER PRIMARY KEY,"
        " at TEXT NOT NULL DEFAULT (datetime('now')), actor TEXT NOT NULL, kind TEXT NOT NULL,"
        " target TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '',"
        " verdict TEXT NOT NULL DEFAULT '', agent TEXT NOT NULL DEFAULT '',"
        " run_id INTEGER, task_id INTEGER)"
    )
    tx.execute("CREATE INDEX IF NOT EXISTS audit_at ON audit (at, id)")
    tx.execute("CREATE INDEX IF NOT EXISTS audit_run ON audit (run_id)")


@dataclass(frozen=True, slots=True)
class Entry:
    id: int
    at: str  # UTC, 'YYYY-MM-DD HH:MM:SS'
    actor: str
    kind: str
    target: str
    detail: str
    verdict: str
    agent: str
    run_id: int | None
    task_id: int | None


_COLS = "id, at, actor, kind, target, detail, verdict, agent, run_id, task_id"


def record(
    tx: Tx,
    kind: str,
    target: str,
    detail: str = "",
    actor: str = "you",
    verdict: str = "",
    agent: str = "",
    run_id: int | None = None,
    task_id: int | None = None,
) -> int:
    """Add one row. A write function: call it inside the write that does the action."""
    return tx.value(
        "INSERT INTO audit (actor, kind, target, detail, verdict, agent, run_id, task_id)"
        " VALUES (:a, :k, :t, :d, :v, :ag, :r, :tk) RETURNING id",
        a=actor,
        k=kind,
        t=target[:500],
        d=detail[:2000],
        v=verdict,
        ag=agent,
        r=run_id,
        tk=task_id,
    )


def entries(
    db: LiteWriter | Tx,
    since: str = "",
    kind: str = "",
    actor: str = "",
    agent: str = "",
    run_id: int | None = None,
    q: str = "",
    limit: int = 500,
) -> list[Entry]:
    """The newest rows first. `since` is a UTC time ('2026-12-07' or '2026-12-07 08:00:00')."""
    return db.query(
        f"SELECT {_COLS} FROM audit WHERE (:s = '' OR at >= :s) AND (:k = '' OR kind = :k)"
        " AND (:a = '' OR actor = :a) AND (:ag = '' OR agent = :ag)"
        " AND (:r IS NULL OR run_id = :r)"
        " AND (:q = '' OR instr(lower(target || ' ' || detail), lower(:q)) > 0)"
        " ORDER BY id DESC LIMIT :n",
        Entry,
        s=since,
        k=kind,
        a=actor,
        ag=agent,
        r=run_id,
        q=q,
        n=limit,
    )


def as_dicts(rows: list[Entry]) -> list[dict[str, Any]]:
    return [asdict(r) for r in rows]


def to_csv(rows: list[Entry]) -> str:
    """The rows as CSV, oldest first, with a header line."""
    out = io.StringIO()
    names = _COLS.split(", ")
    writer = csv.writer(out)
    writer.writerow(names)
    for r in reversed(rows):
        writer.writerow([getattr(r, n) if getattr(r, n) is not None else "" for n in names])
    return out.getvalue()


def line(r: Entry) -> str:
    """One row as a line for the terminal."""
    who = r.actor if r.kind != "tool" else f"{r.agent} → {r.actor}"
    verdict = f" [{r.verdict}]" if r.verdict else ""
    run = f" run #{r.run_id}" if r.run_id else ""
    task = f" task #{r.task_id}" if r.task_id else ""
    detail = f" · {r.detail}" if r.detail else ""
    return f"{r.at}  {r.kind:<8} {who}{verdict}: {r.target}{detail}{run}{task}"


def since_stamp(text: str, now: datetime | None = None) -> str:
    """'7d', '12h', '30m' (that long ago) or a date ('2026-12-01') -> a UTC stamp; '' = all."""
    text = text.strip()
    if not text or text == "all":
        return ""
    m = re.fullmatch(r"(\d+)\s*([mhd])", text)
    if m:
        size = {"m": 60, "h": 3600, "d": 86400}[m[2]] * int(m[1])
        then = (now or datetime.now(UTC)) - timedelta(seconds=size)
        return then.strftime("%Y-%m-%d %H:%M:%S")
    try:
        day = datetime.fromisoformat(text)
    except ValueError as e:
        raise ValueError(f"not a time: {text!r} (use 7d, 12h, or 2026-12-01)") from e
    if day.tzinfo is None:
        day = day.astimezone()  # your local time
    return day.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")


def append(db_path: str, kind: str, target: str, detail: str = "", actor: str = "you") -> None:
    """Add a row from the `bench` CLI when the server may not run (`bench secret`,
    `bench backup`). SQLite's own locking keeps a running server safe."""
    import apsw

    con = apsw.Connection(db_path)
    con.set_busy_timeout(5000)
    try:
        con.execute(
            "CREATE TABLE IF NOT EXISTS audit (id INTEGER PRIMARY KEY,"
            " at TEXT NOT NULL DEFAULT (datetime('now')), actor TEXT NOT NULL, kind TEXT NOT NULL,"
            " target TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '',"
            " verdict TEXT NOT NULL DEFAULT '', agent TEXT NOT NULL DEFAULT '',"
            " run_id INTEGER, task_id INTEGER)"
        )
        con.execute(
            "INSERT INTO audit (actor, kind, target, detail) VALUES (?, ?, ?, ?)",
            (actor, kind, target[:500], detail[:2000]),
        )
    finally:
        con.close()
