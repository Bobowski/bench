"""Pass 3: the audit trail, a question that resolves in place, one set of permission labels,
and Retry after Bench stopped during a run."""

import io
import sys
from contextlib import redirect_stdout

from app import audit, cli, data
from app.urls import (
    ANSWER,
    API_AUDIT,
    API_TASK,
    API_TASK_NEW,
    AUDIT_CSV,
    RUN,
    SETUP,
    TASK,
    TASK_CANCEL,
)
from tests.conftest import sql
from tests.test_acp import pending, task_done
from tests.test_api import auth
from tests.test_engine import until
from tests.test_pages import check


def _db(home):
    from litewriter import LiteWriter

    return LiteWriter(home / ".bench" / "bench.sqlite3", schema=data.schema)


async def test_every_permission_decision_is_kept_with_who_decided(live, home):
    # a denied push (the rules), then npm test that you allow for this task
    r = await live.post(
        API_TASK_NEW.href(),
        json={"agent": "github", "brief": "FAKE_RUN: git push origin main"},
        headers=auth(home, agent="lead"),
    )
    await task_done(live, home, r.json()["task"])
    r = await live.post(
        API_TASK_NEW.href(),
        json={"agent": "github", "brief": "FAKE_RUN: npm test"},
        headers=auth(home, agent="lead"),
    )
    task_id = r.json()["task"]

    async def asked():
        return await pending(live, home, "permission")

    card = (await until(asked))[0]
    assert card["options"] == '["Allow once","Allow for this task","Deny"]'
    # the task page shows the question once, in place, as the yellow card
    page = (await live.get(TASK.href(task_id))).text
    assert page.count("May I run this?") == 1 and "Allow once" in page
    await live.post(ANSWER.href(card["id"]), json={"answer": "Allow for this task"})
    await task_done(live, home, task_id)
    rows = (await live.get(API_AUDIT.href(query={"kind": "tool"}), headers=auth(home))).json()
    by = {(e["target"], e["actor"], e["verdict"]) for e in rows["entries"]}
    assert ("run: git push origin main", "rules", "deny") in by
    assert ("run: npm test", "you", "allow") in by
    npm = next(e for e in rows["entries"] if e["target"] == "run: npm test")
    assert npm["agent"] == "github" and npm["task_id"] == task_id and npm["run_id"]
    # the bubble now says what you answered; no grey "asks:" line, no "Answer to #" bubble
    page = (await live.get(TASK.href(task_id))).text
    assert "You allowed: npm test (for this task)" in page
    assert "Answer to #" not in page and "asks: " not in page
    # the run page links each tool call with its verdict, and the rules in force
    run = (await live.get(RUN.href(npm["run_id"]))).text
    assert "Why it did this" in run and "npm test" in run and "Allowed" in run
    assert not await check(live, RUN.href(npm["run_id"]))


async def test_no_answer_in_time_says_so_under_the_question(live, home):
    (home / "bench.toml").write_text(
        (home / "bench.toml")
        .read_text()
        .replace("max_depth = 2", 'max_depth = 2\nask_timeout = "1s"')
    )
    r = await live.post(
        API_TASK_NEW.href(),
        json={"agent": "github", "brief": "FAKE_RUN: npm test"},
        headers=auth(home, agent="lead"),
    )
    task_id = r.json()["task"]
    await task_done(live, home, task_id)
    page = (await live.get(TASK.href(task_id))).text
    assert "Not allowed (no answer in 1 min)" in page
    rows = (await live.get(API_AUDIT.href(), headers=auth(home))).json()["entries"]
    assert any(e["actor"] == "timeout" and e["verdict"] == "deny" for e in rows)
    body = (await live.get(API_TASK.href(task_id), headers=auth(home))).json()
    asks = [m for m in body["messages"] if m["role"] == "ask"]
    assert asks and asks[0]["answer"].startswith("Not allowed")


async def test_owner_actions_land_in_the_audit_and_the_activity_tab(client, home):
    async with _db(home) as db:
        tid = await db.write(data.add_task, "github", "Fix CI", "brief")
        qid = await db.write(data.add_approval, "github", data.task_thread(tid), "Merge?", ["yes"])
    await client.post(ANSWER.href(qid), json={"answer": "yes"})
    await client.post(TASK_CANCEL.href(tid), json={})
    page = (await client.get(SETUP.href(query={"tab": "activity"}))).text
    assert "Merge?" in page and "Cancels" in page and "task #" in page
    assert not await check(client, SETUP.href(query={"tab": "activity"}))
    only = (await client.get(SETUP.href(query={"tab": "activity", "kind": "cancel"}))).text
    assert "Merge?" not in only and f"task #{tid}" in only
    csv = await client.get(AUDIT_CSV.href(query={"since": "all"}))
    assert csv.status_code == 200 and csv.text.splitlines()[0].startswith("id,at,actor,kind")
    assert "cancel" in csv.text and "answer" in csv.text
    # an agent may not read the audit trail
    r = await client.get(API_AUDIT.href(), headers=auth(home, agent="lead"))
    assert r.status_code == 403


async def test_bench_audit_prints_lines_json_and_csv(client, home, monkeypatch):
    async with _db(home) as db:
        await db.write(audit.record, "settings", "add agent", "acme2")
    rows = audit.as_dicts(
        [
            audit.Entry(
                1,
                "2026-12-07 10:00:00",
                "you",
                "settings",
                "add agent",
                "acme2",
                "",
                "",
                None,
                None,
            )
        ]
    )

    def fake_call(method, path, body=None, base=""):
        assert path.startswith("/api/audit?since=7d")
        return {"entries": rows}

    monkeypatch.setattr(cli, "call", fake_call)
    for flags, want in (([], "settings"), (["--json"], '"kind":"settings"'), (["--csv"], "id,at")):
        out = io.StringIO()
        with redirect_stdout(out):
            assert cli.main(["audit", *flags]) == 0
        assert want in out.getvalue().replace(" ", ""), (flags, out.getvalue())


def test_since_reads_durations_and_dates():
    assert audit.since_stamp("") == "" and audit.since_stamp("all") == ""
    assert len(audit.since_stamp("7d")) == 19
    assert audit.since_stamp("2026-12-01").startswith("2026-1")


async def test_a_chat_that_bench_stopped_too_often_offers_retry(home):
    async with _db(home) as db:
        run = await db.write(data.start_run, "lead", "chat", "fake")
        await db.write(data.add_event, "lead", "chat", "message", "hello")
        await db.write(data.claim_events, "lead", "chat", run)
    sql(home, "UPDATE events SET attempts = 3")
    async with _db(home) as db:
        await db.write(data.recover)
        msgs = data.list_messages(db, "chat")
    assert msgs[-1].role == "system" and "Bench stopped during the run" in msgs[-1].body


def test_cli_secret_changes_are_audited(home, monkeypatch):
    monkeypatch.setattr(cli, "ENV", cli.CliConfig(bench_home=str(home)))
    monkeypatch.setattr(sys, "stdin", io.StringIO("s3cret"))
    assert cli.main(["secret", "set", "DATABRICKS_TOKEN"]) == 0
    rows = sql(home, "SELECT kind, target, detail FROM audit")
    assert rows == [("secret", "put DATABRICKS_TOKEN", "")]
    assert "s3cret" not in str(rows)
