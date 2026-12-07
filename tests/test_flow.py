"""Never miss what needs you; find it again; keep your own to-dos."""

from datetime import datetime

from app import data
from app.notify import Notifier
from app.urls import ACTION_DONE, HOME, REMIND, SEARCH, TASK_DISMISS, TASK_HAND
from tests.test_api import auth
from tests.test_pages import check


def _db(home):
    from litewriter import LiteWriter

    return LiteWriter(home / ".bench" / "bench.sqlite3", schema=data.schema)


async def test_a_failed_task_waits_in_needs_you_with_retry_and_hand_over(client, home):
    async with _db(home) as db:
        tid = await db.write(data.add_task, "github", "Fix CI", "brief")
        await db.write(data.set_task_status, tid, "failed", "Not signed in to gh.")
    page = (await client.get(HOME.href())).text
    assert "Fix CI" in page and "Retry" in page and "Hand over" in page and "Not signed in" in page
    await client.post(TASK_HAND.href(tid), json={f"to{tid}": "scribe"})
    async with _db(home) as db:
        assert not data.failed_for_you(db)
        newest = data.list_tasks(db, status="open")[0]
        assert newest.agent == "scribe" and "Not signed in" in newest.brief
        other = await db.write(data.add_task, "github", "Lint", "brief")
        await db.write(data.set_task_status, other, "failed", "x")
    await client.post(TASK_DISMISS.href(other), json={})
    async with _db(home) as db:
        assert not data.failed_for_you(db)


async def test_search_finds_notes_cards_tasks_and_files(client, home):
    async with _db(home) as db:
        await db.write(data.post, "me", "Ana wants the budget by Friday", [])
        await db.write(
            data.add_item, "drop", "meeting", "acme standup", "Ana: budget is 40k", project="acme"
        )
        await db.write(data.add_task, "github", "Budget export", "Export the budget table", "acme")
    (home / "projects" / "acme").mkdir(parents=True, exist_ok=True)
    (home / "projects" / "acme" / "decisions.md").write_text("- Budget capped at 40k (Ana)\n")
    r = await client.get(SEARCH.href(query={"q": "budget"}))
    assert r.status_code == 200
    for want in ("Ana wants the", "acme standup", "Budget export", "decisions.md"):
        assert want in r.text, want
    assert "<mark>" in r.text
    both = (await client.get(SEARCH.href(query={"q": "ana budget"}))).text
    assert "Budget export" not in both  # every word must match
    assert not await check(client, SEARCH.href(query={"q": "budget"}))


async def test_actions_remind_and_tick_off(client, home, engine):
    r = await client.post(
        "/api/actions",
        json={
            "text": "Send Ana the budget",
            "due": "in 1h",
            "agent": "acme",
            "source": "meeting: acme standup",
        },
        headers=auth(home, agent="scribe"),
    )
    assert r.status_code == 201
    page = (await client.get(HOME.href())).text
    assert "My actions" in page and "Send Ana the budget" in page
    await client.post(REMIND.href(), json={"text": "Call the bank", "when": "tomorrow 9:00"})
    async with _db(home) as db:
        acts = data.my_actions(db)
        assert {a.text for a in acts} == {"Send Ana the budget", "Call the bank"}
    await client.post(ACTION_DONE.href(acts[0].id), json={})
    async with _db(home) as db:
        assert len(data.my_actions(db)) == 1


async def test_a_due_action_lands_in_the_log_and_on_the_desktop(engine):
    engine.notifier = Notifier(engine.ws)
    await engine.db.write(data.add_action, "Ship it", "me", "2026-12-05T08:00", "acme")
    await engine.fire_due(datetime(2026, 12, 5, 9, 0))
    rows = data.log_messages(engine.db)
    assert rows[-1].body.startswith("Reminder: Ship it")
    assert engine.notifier.sent[-1] == ("Reminder", "Ship it")


async def test_decisions_and_risks_go_to_the_project_files(client, home):
    r = await client.post(
        "/api/note",
        json={"kind": "decision", "text": "Use DLT", "owner": "Ana", "agent": "acme"},
        headers=auth(home),
    )
    assert r.status_code == 201
    await client.post(
        "/api/note",
        json={"kind": "risk", "text": "Budget", "impact": "high"},
        headers=auth(home, agent="acme"),  # a project agent's own project
    )
    text = (home / "projects" / "acme" / "decisions.md").read_text()
    assert "Use DLT (Ana)" in text
    assert "Budget (high)" in (home / "projects" / "acme" / "risks.md").read_text()


async def test_the_log_filters_by_kind_and_shows_days(client, home):
    async with _db(home) as db:
        await db.write(data.post, "me", "call the plumber", [])
        await db.write(data.add_item, "github", "github", "PR 7 review", "body")
    notes = (await client.get(HOME.href(query={"kind": "notes"}))).text
    assert "call the plumber" in notes and "PR 7 review" not in notes
    gh = (await client.get(HOME.href(query={"kind": "github"}))).text
    assert "PR 7 review" in gh and "call the plumber" not in gh
    assert "Today" in gh
