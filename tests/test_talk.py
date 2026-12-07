"""Your log, your chats with the agents, and the sources that fill the log."""

import os
import sqlite3
from datetime import datetime

from app import data
from app.data import ME, dm_thread
from app.sources import github_items, kind_of, transcript
from app.urls import (
    API_MESSAGES,
    API_TASK_NEW,
    CHAT,
    DM,
    HOME,
    ITEM_DONE,
    ITEM_TASK,
    LOG_ITEM,
    SAY,
)
from tests.test_api import auth
from tests.test_engine import until
from tests.test_pages import check


def rows(home, sql: str, *args) -> list[tuple]:
    with sqlite3.connect(home / ".bench" / "bench.sqlite3") as db:
        return db.execute(sql, args).fetchall()


async def test_the_log_is_home_and_every_agent_has_a_chat(client):
    for url in (HOME.href(), CHAT.href(), DM.href("github")):
        r = await client.get(url)
        assert r.status_code == 200, url
        assert not await check(client, url), url
    home_page = (await client.get(HOME.href())).text
    assert "My log" in home_page and "Needs you" in home_page
    chat = (await client.get(CHAT.href())).text
    for name in ("lead", "github", "scribe"):
        assert f'href="{DM.href(name) if name != "lead" else CHAT.href()}"' in chat
    assert 'href="/chat/general"' not in chat and "channel" not in chat.lower()  # no channels
    assert (await client.get(DM.href("nobody"))).status_code == 404
    r = await client.get(DM.href("lead"))
    assert r.status_code == 303 or str(r.url).endswith(CHAT.href())


async def test_a_message_goes_where_you_point_it(client, home):
    await client.post(SAY.href(), json={"thread": dm_thread("github"), "text": "PR 7?"})
    await client.post(SAY.href(), json={"thread": "chat", "text": "status of acme?"})
    await client.post(SAY.href(), json={"thread": ME, "text": "call the bank"})
    await client.post(SAY.href(), json={"thread": ME, "text": "@scribe sum up, @nobody"})
    await client.post(SAY.href(), json={"thread": ME, "text": "@all standup in 5"})
    events = rows(home, "SELECT agent, thread FROM events ORDER BY id")
    assert events[:3] == [("github", "dm:github"), ("lead", "chat"), ("scribe", "me")]
    assert {a for a, _ in events[3:]} == {"lead", "github", "scribe", "acme"}  # not the worker
    notes = rows(home, "SELECT role, body FROM messages WHERE thread = 'me' ORDER BY id")
    assert notes[0] == ("you", "call the bank")  # a note wakes nobody
    r = await client.post(SAY.href(), json={"thread": "dm:nobody", "text": "hi"})
    assert "gone" in r.text


async def test_a_task_handed_out_in_a_chat_reports_there(client, home):
    headers = {**auth(home, agent="lead"), "X-Bench-Thread": "chat"}
    r = await client.post(
        API_TASK_NEW.href(), json={"agent": "github", "brief": "Review PR 9"}, headers=headers
    )
    task_id = r.json()["task"]
    assert rows(home, "SELECT origin FROM tasks WHERE id = ?", task_id) == [("chat",)]
    card = rows(home, "SELECT role, body FROM messages WHERE thread = 'chat'")
    assert card == [("task", str(task_id))]
    page = (await client.get(CHAT.href())).text
    assert f"#{task_id} Review PR 9" in page and "Queued" in page


async def test_unread_counts_clear_when_you_open_the_chat(engine):
    db = engine.db
    await db.write(data.add_message, dm_thread("github"), "agent", "PR 7 is green", "github")
    await db.write(data.add_message, dm_thread("github"), "you", "thanks")
    assert data.unread(db) == {"dm:github": 1}
    await db.write(data.mark_read, dm_thread("github"))
    assert data.unread(db) == {}


async def test_a_dropped_transcript_lands_in_your_log_and_goes_to_the_scribe(engine, home):
    f = home / "drop" / "transcript-standup.vtt"
    f.write_text("WEBVTT\n\n00:00.000 --> 00:01.000\n<v Ana>We ship on Friday.</v>\n")
    old = datetime.now().timestamp() - 10
    os.utime(f, (old, old))
    assert await engine.take_drops(engine.ws.settings()) == 1
    assert not f.exists() and any((home / "drop" / "processed").rglob(f.name))
    item = data.get_item(engine.db, 1)
    assert item is not None and item.kind == "meeting" and "Ana: We ship on Friday." in item.body
    assert item.path.startswith("drop/processed/") and item.task_id
    task = data.get_task(engine.db, item.task_id)
    assert task is not None and task.agent == "scribe" and task.origin == ME
    assert data.pending_threads(engine.db) == [("scribe", f"task:{task.id}")]
    log = data.list_messages(engine.db, ME)
    assert [(m.role, m.body) for m in log] == [("item", "1")]
    # the result shows on the card, not as a second message
    await engine.db.write(data.set_task_status, task.id, "done", "1 decision: ship Friday.")

    def report(tx):
        current = data.get_task(tx, task.id)
        assert current is not None
        engine._report(tx, current, "done", "1 decision: ship Friday.")

    await engine.db.write(report)
    assert len(data.list_messages(engine.db, ME)) == 1


async def test_a_log_card_can_go_to_an_agent_and_be_done(client, engine, home):
    item_id = await engine.db.write(
        data.add_item,
        "github",
        "github",
        "Fix flaky test",
        "acme/app · PR · review asked",
        url="https://github.com/acme/app/pull/3",
        key="n1:t1",
    )
    again = await engine.db.write(data.add_item, "github", "github", "Fix flaky test", key="n1:t1")
    assert item_id and again is None  # the same notification once
    page = (await client.get(HOME.href())).text
    assert "Fix flaky test" in page and "Hand to…" in page and "review asked" in page
    assert not await check(client, HOME.href())
    r = await client.post(ITEM_TASK.href(item_id), json={"agent": "github"})
    assert "→ github" in r.text
    task = rows(home, "SELECT agent, origin, brief FROM tasks")[0]
    assert task[0] == "github" and task[1] == "me" and "<external-content" in task[2]
    assert rows(home, "SELECT task_id FROM items WHERE id = ?", item_id) == [(1,)]
    await client.post(ITEM_DONE.href(item_id))
    assert rows(home, "SELECT status FROM items WHERE id = ?", item_id) == [("done",)]
    assert (await client.get(LOG_ITEM.href(item_id))).status_code == 200


async def test_an_agent_answers_in_its_direct_chat(live, home):
    await live.post(SAY.href(), json={"thread": dm_thread("github"), "text": "FAKE_REPLY: 2 PRs."})

    async def reply():
        r = await live.get(API_MESSAGES.href(query={"thread": "dm:github"}), headers=auth(home))
        return [m for m in r.json()["messages"] if m["role"] == "agent"]

    got = await until(reply)
    assert got[0]["agent"] == "github" and got[0]["body"] == "2 PRs."
    prompt = (home / ".bench" / "runs" / "1.prompt.md").read_text()
    assert "your chat with the user" in prompt


def test_sources_read_files_and_github():
    assert kind_of("transcript-2026-12-05.vtt") == "meeting"
    assert kind_of("mail-2026.md") == "mail" and kind_of("teams-chats-1.md") == "teams"
    assert kind_of("notes.txt") == "file"
    raw = """[{"id": "77", "updated_at": "2026-12-05T10:00:00Z", "reason": "review_requested",
      "subject": {"title": "Add export", "url": "https://api.github.com/repos/acme/app/pulls/12",
      "type": "PullRequest"}, "repository": {"full_name": "acme/app"}}]"""
    (g,) = github_items(raw)
    assert g.title == "Add export" and g.url == "https://github.com/acme/app/pull/12"
    assert g.body == "acme/app · PR · review asked" and g.key == "77:2026-12-05T10:00:00Z"
    assert github_items("not json") == [] and github_items("{}") == []


def test_a_transcript_reads_as_turns():
    vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:04.000\n<v Ana>We ship</v>\n\n00:00:04.000 --> 00:00:05.000\n<v Ana>on Friday.</v>\n\n00:01:09.000 --> 00:01:10.000\n<v Bo>OK.</v>\n"
    assert transcript(vtt) == [("00:01", "Ana", "We ship on Friday."), ("01:09", "Bo", "OK.")]


async def test_typed_answers_wait_for_undo(client, home):
    from app import data as d
    from app.urls import ANSWER, UNDO_ANSWER
    from tests.test_api import auth

    r = await client.post(
        "/api/ask",
        json={"question": "Merge into main?", "options": ["yes", "no"]},
        headers=auth(home, agent="lead"),
    )
    qid = r.json()["approval"]
    page = (await client.get("/")).text
    assert "Press Send again" in page  # free text needs a second press
    await client.post(ANSWER.href(qid), json={f"reply{qid}": "x", "answer": "yes"})
    rail = (await client.get("/")).text
    assert "You answered" in rail and "Undo" in rail
    await client.post(UNDO_ANSWER.href(qid), json={})
    async with d_db(home) as db:
        assert d.list_approvals(db, "pending")[0].id == qid
        assert not d.pending_threads(db)


def d_db(home):
    from litewriter import LiteWriter

    from app.data import schema

    return LiteWriter(home / ".bench" / "bench.sqlite3", schema=schema)
