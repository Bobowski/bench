"""The ACP driver end to end with the test agent: what an agent may run, your Allow / Deny
during a run, the backup provider, the retry limit, and the checkpoint before a fresh session."""

import asyncio

from app.data import task_thread
from app.urls import (
    ANSWER,
    API_ANSWER,
    API_APPROVALS,
    API_MESSAGES,
    API_SAY,
    API_TASK,
    API_TASK_NEW,
)
from tests.conftest import FAKE_TOML
from tests.test_api import auth
from tests.test_engine import until


async def task_done(live, home, task_id: int) -> dict:
    async def done():
        t = (await live.get(API_TASK.href(task_id), headers=auth(home))).json()["task"]
        return t if t["status"] in ("done", "failed") else None

    return await until(done, 20)


async def new_task(live, home, body: dict, agent: str = "lead", task: int | None = None) -> int:
    r = await live.post(API_TASK_NEW.href(), json=body, headers=auth(home, agent=agent, task=task))
    return r.json()["task"]


async def pending(live, home, kind: str) -> list[dict]:
    """Open questions, read through the API: a second SQLite connection may see an old state."""
    rows = (await live.get(API_APPROVALS.href(), headers=auth(home))).json()["approvals"]
    return [a for a in rows if a["kind"] == kind]


async def test_rules_answer_and_you_answer_the_rest(live, home):
    # github may run git: a push is denied at once, without a question
    t = await new_task(live, home, {"agent": "github", "brief": "FAKE_RUN: git push origin main"})
    assert (await task_done(live, home, t))["result"] == "denied: git push origin main"
    # npm is not on its list: the run waits for you in Needs you
    t = await new_task(live, home, {"agent": "github", "brief": "FAKE_RUN: npm test"})

    async def asked():
        return await pending(live, home, "permission")

    card = (await until(asked))[0]
    assert card["question"] == "github wants to run: npm test"
    assert card["thread"] == task_thread(t)
    r = await live.post(ANSWER.href(card["id"]), json={"answer": "Allow for this task"})
    assert r.status_code == 200
    assert (await task_done(live, home, t))["result"] == "allowed: npm test"
    # the run file shows the steps
    text = "".join(p.read_text() for p in (home / ".bench" / "runs").glob("*.jsonl"))
    assert '"bench":"permission"' in text.replace(" ", "")


async def test_a_provider_at_its_limit_hands_over_to_the_backup(live, home):
    toml = FAKE_TOML.replace(
        "[agents.lead]", '[providers.tired]\nkind = "fake"\nargs = ["--at-limit"]\n\n[agents.lead]'
    ).replace(
        '[agents.github]\nprovider = "fake"',
        '[agents.github]\nprovider = "tired"\nfallback = "fake"',
    )
    (home / "bench.toml").write_text(toml)
    t = await new_task(live, home, {"agent": "github", "brief": "FAKE_REPLY: PR 7 is fine."})
    task = await task_done(live, home, t)
    assert task["status"] == "done"
    assert task["result"].startswith("PR 7 is fine.") and "so fake ran this" in task["result"]


async def test_three_failed_subtasks_wait_for_you(live, home):
    parent = await new_task(live, home, {"agent": "acme", "brief": "FAKE_SLEEP: 1\nFAKE_REPLY: x"})
    for _ in range(4):
        await new_task(live, home, {"brief": "FAKE_FAIL"}, agent="acme", task=parent)

    async def asked():
        return await pending(live, home, "retry")

    async def parent_runs() -> int:
        body = (await live.get(API_TASK.href(parent), headers=auth(home))).json()
        return len(body["runs"])

    async def all_failed():
        tasks = [
            (await live.get(API_TASK.href(parent + n), headers=auth(home))).json()["task"]
            for n in range(1, 5)
        ]
        return all(t["status"] == "failed" for t in tasks)

    card = (await until(asked, 25))[0]
    assert card["question"] == f"3 subtasks of #{parent} failed. Let acme try again?"
    # acme hears the first two failures; the third and the fourth wait for your answer
    await until(all_failed, 25)
    before = -1
    while before != (before := await parent_runs()):
        await asyncio.sleep(1.5)  # until acme has no more to run
    assert len(await asked()) == 1
    # "Try again" releases both failures to acme (the API answers with no 10 s undo wait)
    r = await live.post(
        API_ANSWER.href(card["id"]), json={"answer": "Try again"}, headers=auth(home)
    )
    assert r.status_code == 200

    async def ran_again():
        return await parent_runs() > before

    await until(ran_again, 20)


async def test_the_last_run_of_a_session_writes_where_it_is(live, home):
    (home / "bench.toml").write_text(
        FAKE_TOML.replace("max_depth = 2", "max_depth = 2\nsession_runs = 2")
    )
    for n in range(3):
        await live.post(API_SAY.href(), json={"text": f"FAKE_REPLY: {n}"}, headers=auth(home))

        async def answered(n=n):
            rows = (await live.get(API_MESSAGES.href(), headers=auth(home))).json()["messages"]
            return [m for m in rows if m["role"] == "agent" and m["body"] == str(n)]

        await until(answered)
        if n == 1:
            (home / "memory" / "now").mkdir(parents=True, exist_ok=True)
            (home / "memory" / "now" / "lead.md").write_text("## Goal\n\nShip #12.\n")
    prompts = [(home / ".bench" / "runs" / f"{i}.prompt.md").read_text() for i in (1, 2, 3)]
    assert "Before you finish" not in prompts[0]
    assert "Before you finish" in prompts[1] and "memory/now/lead.md" in prompts[1]
    assert "## Where you left off (memory/now/lead.md)" in prompts[2] and "Ship #12." in prompts[2]
