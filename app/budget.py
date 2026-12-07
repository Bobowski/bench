"""Budgets: daily limits on runs, and on cost and tokens where the CLI reports them.

`[bench] daily_runs`, `daily_cost`, `daily_tokens` limit all agents together; the same keys on
`[agents.<name>]` (or `[worker]`) limit one agent. 0 (the default) is no limit. A day is your
local day.

When a limit is hit, new runs of that agent wait (their events stay in the inbox; a running run
finishes). A card in "Needs you" says why, with "Raise for today" (one more limit's worth for
today) and "Keep paused" (no new card until tomorrow). Settings → Agents shows today's usage.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from litewriter import LiteWriter, Tx

from app import audit

RAISE = "Raise for today"
KEEP = "Keep paused"
ALL = "*"  # the row for the limit of all agents together


@dataclass(frozen=True, slots=True)
class Limit:
    runs: int = 0
    cost: float = 0.0
    tokens: int = 0

    @property
    def any(self) -> bool:
        return bool(self.runs or self.cost or self.tokens)

    def words(self) -> str:
        parts = [
            f"{self.runs} runs" if self.runs else "",
            f"${self.cost:.2f}" if self.cost else "",
            f"{self.tokens:,} tokens" if self.tokens else "",
        ]
        return ", ".join(p for p in parts if p) or "no limit"


@dataclass(frozen=True, slots=True)
class Usage:
    runs: int = 0
    cost: float = 0.0
    tokens: int = 0

    def words(self) -> str:
        parts = [f"{self.runs} run{'s' if self.runs != 1 else ''}"]
        if self.cost:
            parts.append(f"${self.cost:.2f}")
        if self.tokens:
            parts.append(f"{self.tokens:,} tokens")
        return " · ".join(parts)


def today(now: datetime | None = None) -> str:
    """Your local day, 'YYYY-MM-DD'."""
    return (now or datetime.now()).strftime("%Y-%m-%d")


def day_start_utc(now: datetime | None = None) -> str:
    """Local midnight as a UTC stamp: runs.started is UTC."""
    local = (now or datetime.now()).astimezone()
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")


def usage(db: LiteWriter | Tx, since: str, agent: str = ALL) -> Usage:
    row = db.one(
        "SELECT count(*), coalesce(sum(cost), 0), coalesce(sum(tokens), 0) FROM runs"
        " WHERE started >= :s AND status != 'empty' AND (:a = '*' OR agent = :a)",
        Usage,
        s=since,
        a=agent,
    )
    return row or Usage()


def usage_by_agent(db: LiteWriter, since: str) -> dict[str, Usage]:
    rows = db.query(
        "SELECT agent || char(31) || count(*) || char(31) || coalesce(sum(cost), 0)"
        " || char(31) || coalesce(sum(tokens), 0) FROM runs"
        " WHERE started >= :s AND status != 'empty' GROUP BY agent",
        str,
        s=since,
    )
    out: dict[str, Usage] = {}
    for r in rows:
        name, runs, cost, tokens = r.split(chr(31))
        out[name] = Usage(int(runs), float(cost), int(float(tokens)))
    return out


def raises(db: LiteWriter | Tx, day: str, who: str) -> int:
    return db.value(
        "SELECT coalesce(max(raises), 0) FROM budget_days WHERE day = :d AND agent = :a",
        d=day,
        a=who,
    )


def paused(db: LiteWriter | Tx, day: str, who: str) -> bool:
    """You pressed "Keep paused" today: no new card until tomorrow."""
    return bool(
        db.value(
            "SELECT coalesce(max(paused), 0) FROM budget_days WHERE day = :d AND agent = :a",
            d=day,
            a=who,
        )
    )


def over(used: Usage, limit: Limit, extra: int = 0) -> str:
    """Why this usage is at its limit (each raise adds one limit's worth), or ''."""
    times = 1 + extra
    if limit.runs and used.runs >= limit.runs * times:
        return f"{used.runs} runs today (limit {limit.runs * times})"
    if limit.cost and used.cost >= limit.cost * times:
        return f"${used.cost:.2f} today (limit ${limit.cost * times:.2f})"
    if limit.tokens and used.tokens >= limit.tokens * times:
        return f"{used.tokens:,} tokens today (limit {limit.tokens * times:,})"
    return ""


def blocked(db: LiteWriter, agent: str, own: Limit, every: Limit) -> tuple[str, str]:
    """(who, why) when a new run of `agent` must wait: `who` is the agent, or ALL for the
    limit of all agents together. ('', '') when it may run."""
    if not own.any and not every.any:
        return "", ""
    day, since = today(), day_start_utc()
    if every.any:
        why = over(usage(db, since), every, raises(db, day, ALL))
        if why:
            return ALL, why
    if own.any:
        why = over(usage(db, since, agent), own, raises(db, day, agent))
        if why:
            return agent, why
    return "", ""


def answer(tx: Tx, who: str, text: str, day: str = "") -> None:
    """Your answer on a budget card: raise for today, or keep it paused until tomorrow."""
    day = day or today()
    raise_it = text.strip().lower().startswith("raise")
    tx.execute(
        "INSERT INTO budget_days (day, agent, raises, paused) VALUES (:d, :a, :r, :p)"
        " ON CONFLICT (day, agent) DO UPDATE SET raises = raises + :r, paused = :p",
        d=day,
        a=who,
        r=int(raise_it),
        p=int(not raise_it),
    )
    whom = "all agents" if who == ALL else who
    audit.record(tx, "budget", f"{whom}: {'raised for today' if raise_it else 'kept paused'}", day)


def thread_of(who: str) -> str:
    """The place a budget card lives: no chat, no task (only Needs you shows it)."""
    return f"budget:{'all' if who == ALL else who}"


def who_of(thread: str) -> str:
    name = thread.removeprefix("budget:")
    return ALL if name == "all" else name
