"""Step 0 of the 2026-12-05 audit: safety and honest status."""

from app import data
from app.config import agent_env
from app.connectors import explain
from app.data import Task
from app.text import fence_pastes, is_binary


def status(db, task_id: int) -> str:
    task = data.get_task(db, task_id)
    assert isinstance(task, Task)
    return task.status


def test_agents_do_not_get_secrets(monkeypatch):
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "x")
    monkeypatch.setenv("DB_PASSWORD", "x")
    monkeypatch.setenv("ACME_API_KEY", "x")
    monkeypatch.setenv("GH_TOKEN", "keep")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/s")
    env = agent_env()
    assert "AWS_SECRET_ACCESS_KEY" not in env and "DB_PASSWORD" not in env
    assert "ACME_API_KEY" not in env
    assert env["GH_TOKEN"] == "keep" and env["SSH_AUTH_SOCK"] == "/tmp/s" and "PATH" in env
    assert "GH_TOKEN" not in agent_env(())


def test_a_pasted_traceback_keeps_its_shape():
    text = (
        'It fails:\nTraceback (most recent call last):\n  File "a.py", line 1\nKeyError: x\nHelp?'
    )
    assert fence_pastes(text) == (
        'It fails:\n```\nTraceback (most recent call last):\n  File "a.py", line 1\n'
        "KeyError: x\n```\nHelp?"
    )
    assert fence_pastes("one\ntwo\nthree") == "one\ntwo\nthree"
    assert fence_pastes("```\nalready\n```") == "```\nalready\n```"


def test_binary_is_not_text():
    assert is_binary(b"\x89PNG\r\n\x1a\n\0\0\0")
    assert not is_binary("zażółć gęślą jaźń".encode())


def test_known_failures_get_a_fix():
    assert "AWS Copilot" in explain("unknown shorthand flag: 'p' in -p")
    assert "signed in" in explain("No authentication information found", "copilot")
    assert explain("something odd") == ""


async def test_cancel_stops_the_whole_tree_and_retry_runs_again(engine):
    db = engine.db
    parent = await db.write(data.add_task, "head", "Feature", "brief")
    kid = await db.write(data.add_task, "engineer", "Part", "brief", "", parent, "head")
    grandkid = await db.write(data.add_task, "engineer", "Sub", "brief", "", kid, "engineer")
    assert data.open_descendants(db, parent) == [kid, grandkid]
    assert await engine.cancel(parent) == [parent, kid, grandkid]
    assert {status(db, i) for i in (parent, kid, grandkid)} == {"cancelled"}
    assert await db.write(data.retry_task, kid)
    assert status(db, kid) == "queued"
    assert data.has_pending(db, "engineer", data.task_thread(kid))
