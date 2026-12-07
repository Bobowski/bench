"""The engine end to end, with the fake provider (app/fake_agent.py) as the agent CLI."""

import asyncio
from datetime import datetime, timedelta

from app import data
from app.data import CHAT, task_thread
from app.schedule import iso
from app.urls import API_MESSAGES, API_SAY, API_TASK, API_TASK_NEW
from tests.test_api import auth


async def until(fn, seconds: float = 15):
    for _ in range(int(seconds * 10)):
        value = await fn()
        if value:
            return value
        await asyncio.sleep(0.1)
    raise AssertionError("timed out")


async def test_the_lead_answers_in_the_chat(live, home):
    await live.post(
        API_SAY.href(), json={"text": "FAKE_REPLY: Two PRs wait on acme."}, headers=auth(home)
    )

    async def reply():
        rows = (await live.get(API_MESSAGES.href(), headers=auth(home))).json()["messages"]
        return [m for m in rows if m["role"] == "agent"]

    got = await until(reply)
    assert got[0]["agent"] == "lead"
    assert got[0]["body"] == "Two PRs wait on acme."
    # the journal has a line for the run, and the prompt is kept
    journal = next((home / "memory" / "journal").glob("*.md")).read_text()
    assert "lead run #1 on chat: ok" in journal
    prompt = (home / ".bench" / "runs" / "1.prompt.md").read_text()
    assert "## How Bench works" in prompt and "## Standing instructions" in prompt


async def test_a_delegated_task_reports_back_to_the_lead(live, home):
    r = await live.post(
        API_TASK_NEW.href(),
        json={"agent": "github", "brief": "FAKE_REPLY: PR 42 is fine."},
        headers=auth(home, agent="lead"),
    )
    task_id = r.json()["task"]

    async def done():
        task = (await live.get(API_TASK.href(task_id), headers=auth(home))).json()["task"]
        return task if task["status"] == "done" else None

    task = await until(done)
    assert task["result"] == "PR 42 is fine."
    assert (home / "tasks" / f"{task_id}.md").exists()

    async def lead_reply():
        rows = (await live.get(API_MESSAGES.href(), headers=auth(home))).json()["messages"]
        return [m for m in rows if m["agent"] == "lead"]

    # the lead got a task.done event in its chat thread and answered
    msg = (await until(lead_reply))[0]
    assert "fake reply to:" in msg["body"]


async def test_a_failed_run_fails_the_task_and_tells_the_requester(live, home):
    r = await live.post(
        API_TASK_NEW.href(), json={"agent": "github", "brief": "FAKE_FAIL"}, headers=auth(home)
    )
    task_id = r.json()["task"]

    async def failed():
        task = (await live.get(API_TASK.href(task_id), headers=auth(home))).json()["task"]
        return task if task["status"] == "failed" else None

    task = await until(failed)
    assert "fake failure" in task["result"]
    rows = (await live.get(API_MESSAGES.href(), headers=auth(home))).json()["messages"]
    assert any(f"Task #{task_id}" in m["body"] and "failed" in m["body"] for m in rows)


async def test_a_second_message_resumes_the_same_session(live, home):
    async def agent_messages():
        rows = (await live.get(API_MESSAGES.href(), headers=auth(home))).json()["messages"]
        return [m for m in rows if m["role"] == "agent"]

    await live.post(API_SAY.href(), json={"text": "FAKE_REPLY: one"}, headers=auth(home))
    await until(agent_messages)
    await live.post(API_SAY.href(), json={"text": "FAKE_REPLY: two"}, headers=auth(home))

    async def two():
        rows = await agent_messages()
        return rows if len(rows) == 2 else None

    await until(two)
    second = (home / ".bench" / "runs" / "2.prompt.md").read_text()
    assert "## How Bench works" not in second  # a resumed session gets only the new events
    assert "FAKE_REPLY: two" in second


async def test_a_due_schedule_becomes_a_task_and_moves_on(engine):
    now = datetime(2026, 12, 7, 8, 30)  # a Monday
    await engine.db.write(
        data.add_timer, "acme", "Check failed CI on acme", "30 8 * * 1-5", iso(now)
    )
    await engine.db.write(
        data.add_timer, "lead", "Morning brief", "", iso(now - timedelta(minutes=1))
    )
    assert await engine.fire_due(now) == 2
    timers = data.list_timers(engine.db)
    by_agent = {t.agent: t for t in timers}
    assert by_agent["acme"].next_due == "2026-12-08T08:30"
    assert by_agent["lead"].active == 0  # a follow-up fires once
    tasks = data.list_tasks(engine.db, status="open")
    assert (
        tasks[0].agent == "acme"
        and tasks[0].project == "acme"  # a project agent's timer works for its project
        and tasks[0].requested_by == "lead"
    )
    assert data.pending_threads(engine.db) == [("lead", CHAT), ("acme", task_thread(tasks[0].id))]
    assert await engine.fire_due(now) == 0


async def test_recover_puts_claimed_events_back(engine):
    # a queued task whose events all failed would wait forever: at restart it fails
    stuck = await engine.db.write(data.add_task, "github", "Part", "brief")
    await engine.db.write(lambda tx: tx.execute("UPDATE events SET status = 'failed'"))
    await engine.db.write(data.say, "lead", "hello")
    run_id = await engine.db.write(data.start_run, "lead", CHAT, "fake")
    claimed = await engine.db.write(data.claim_events, "lead", CHAT, run_id)
    assert len(claimed) == 1 and data.pending_threads(engine.db) == []
    assert await engine.db.write(data.recover) == 1
    assert data.pending_threads(engine.db) == [("lead", CHAT)]
    run = data.get_run(engine.db, run_id)
    assert run is not None and run.status == "failed"
    task = data.get_task(engine.db, stuck)
    assert task is not None and task.status == "failed"
