"""Only agents: `acme` owns ACME like a Claude project and hands its work out, task by task,
to new workers, other agents, or people."""

from datetime import datetime

from app import data
from app.data import Event
from app.prompts import RunContext, build
from app.urls import CHAT, DM, HOME, SAY, TASKS
from app.workspace import Workspace
from tests.test_api import auth
from tests.test_pages import check

TWO = """
[agents.globex]
provider = "fake"
description = "Owns the Globex claims project."

[agents.globex.project]
name = "Globex claims"
repos = []
"""


async def test_project_agents_have_their_own_chats(client, home):
    with (home / "bench.toml").open("a") as f:
        f.write(TWO)
    page = (await client.get(CHAT.href())).text
    # one list of agents, no groups; workers are not in it
    assert "ACME analytics" in page and "Globex claims" in page
    assert ">Projects<" not in page and ">Team<" not in page and "/chat/worker" not in page
    acme = (await client.get(DM.href("acme"))).text
    assert "Decisions" in acme and "projects%2Facme%2FPROJECT.md" in acme
    await client.post(SAY.href(), json={"thread": "dm:acme", "text": "status?"})
    await client.post(SAY.href(), json={"thread": "dm:globex", "text": "status?"})
    async with _db(home) as db:
        assert data.pending_threads(db) == [("acme", "dm:acme"), ("globex", "dm:globex")]
    for url in (HOME.href(), TASKS.href(), DM.href("acme"), TASKS.href(query={"agent": "acme"})):
        assert not await check(client, url), url
    assert "bench_project" not in page and "switcher" not in page


async def test_a_project_agent_hands_out_work_for_its_project(client, home):
    r = await client.post(
        "/api/tasks",
        json={"agent": "github", "brief": "Review PR 7"},
        headers={**auth(home, agent="acme"), "X-Bench-Thread": "dm:acme"},
    )
    assert r.status_code == 201
    task = (await client.get(f"/api/tasks/{r.json()['task']}", headers=auth(home))).json()["task"]
    assert task["project"] == "acme" and task["origin"] == "dm:acme"
    listed = (await client.get(TASKS.href(query={"agent": "acme"}))).text
    assert "Review PR 7" in listed  # the project's work, whoever does it


def test_a_project_agent_run_sees_only_its_project(home):
    with (home / "bench.toml").open("a") as f:
        f.write(TWO)
    ws = Workspace(home)
    ws.ensure_project("acme", "ACME analytics")
    ws.ensure_project("globex", "Globex claims")
    (home / "projects" / "globex" / "risks.md").write_text("- Globex secret risk\n")
    settings = ws.settings()
    event = Event(1, "acme", "dm:acme", "message", "you", "status?", "pending", 0, "")
    ctx = RunContext(settings.agents["acme"], "dm:acme", [event], True, project="acme")
    prompt = build(ws, settings, ctx, datetime(2026, 12, 5, 9, 0))
    assert "ACME analytics" in prompt and "project `acme` only" in prompt
    assert "Globex secret risk" not in prompt and "Globex claims" not in prompt
    lead = build(
        ws, settings, RunContext(settings.agents["lead"], "chat", [event], True), datetime.now()
    )
    assert "agent `globex`" in lead and "owns the project Globex claims" in lead


async def test_no_agent_named_means_a_new_worker(client, home):
    r = await client.post(
        "/api/tasks",
        json={"brief": "Add the CSV export", "batch": "b"},
        headers=auth(home, agent="acme"),
    )
    task = (await client.get(f"/api/tasks/{r.json()['task']}", headers=auth(home))).json()["task"]
    assert task["agent"] == "worker" and task["project"] == "acme"
    # a worker may start workers too (depth is still limited)
    r = await client.post(
        "/api/tasks",
        json={"brief": "Write its test"},
        headers=auth(home, agent="worker", task=task["id"]),
    )
    assert r.status_code == 201
    assert (
        await client.post("/api/say", json={"text": "hi", "agent": "worker"}, headers=auth(home))
    ).status_code == 400


async def test_a_task_for_a_person_waits_for_you_then_wakes_the_agent(client, home, engine):
    parent = await engine.db.write(data.add_task, "acme", "Get access", "brief", "acme")
    r = await client.post(
        "/api/tasks",
        json={"person": "Ana Kowalska", "brief": "Please grant read access to the gold schema"},
        headers=auth(home, agent="acme", task=parent),
    )
    tid = r.json()["task"]
    async with _db(home) as db:
        t = data.get_task(db, tid)
        assert t is not None and t.agent == "@Ana Kowalska" and t.status == "waiting"
        assert [x.id for x in data.person_tasks(db)] == [tid]
        assert not db.value("SELECT count(*) FROM events WHERE agent = '@Ana Kowalska'")
    page = (await client.get(HOME.href())).text
    assert "For Ana Kowalska" in page and "What came back?" in page
    assert not await check(client, f"/tasks/{tid}")
    r = await client.post(f"/tasks/{tid}/done", json={"result": "Granted, until March."})
    async with _db(home) as db:
        t = data.get_task(db, tid)
        assert t is not None and t.status == "done" and t.result == "Granted, until March."
        woke = db.value(
            "SELECT body FROM events WHERE agent = 'acme' AND kind = 'task.done' ORDER BY id DESC"
        )
        assert "Granted, until March." in woke  # back to the agent that asked
    again = await client.post(f"/api/tasks/{tid}/done", json={"result": "x"}, headers=auth(home))
    assert again.status_code == 409


async def test_old_project_threads_move_to_the_project_agent(home):
    async with _db(home) as db:
        await db.write(data.add_message, "chat@acme", "you", "old acme question")
        await db.write(data.add_message, "me@acme", "you", "old acme note")
        await db.write(data.add_item, "drop", "mail", "Mail from ana@acme.com")
    async with _db(home) as db:  # opening the database again runs the migration
        assert [m.body for m in data.list_messages(db, "dm:acme")] == ["old acme question"]
        assert "old acme note" in [m.body for m in data.log_messages(db)]
        # a card's title keeps its @: only thread names move
        assert [h.title for h in data.search(db, "ana")] == ["Mail from ana@acme.com"]


async def test_a_file_dropped_for_an_agent_goes_to_that_agent(engine):
    settings = engine.ws.settings()
    folder = engine.ws.drop_dir / "acme"
    folder.mkdir(parents=True)
    (folder / "transcript-standup.vtt").write_text("WEBVTT\n\n00:00.000 --> 00:01.000\n<v Ana>Hi\n")
    (folder / "target-arch.png").write_bytes(b"\x89PNG\r\n\x1a\n\0\0")
    import os

    for p in folder.iterdir():
        os.utime(p, (0, 0))
    assert await engine.take_drops(settings) == 2
    items = engine.db.query("SELECT kind, project, task_id FROM items ORDER BY id", _Row)
    assert [(i.kind, i.project, i.task_id is not None) for i in items] == [
        ("file", "acme", True),
        ("meeting", "acme", True),
    ]
    assert {t.agent for t in data.list_tasks(engine.db, status="open")} == {"acme"}


class _Row:
    def __init__(self, kind: str, project: str, task_id: int | None) -> None:
        self.kind, self.project, self.task_id = kind, project, task_id


def _db(home):
    from litewriter import LiteWriter

    return LiteWriter(home / ".bench" / "bench.sqlite3", schema=data.schema)
