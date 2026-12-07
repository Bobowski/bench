"""Delegation to many agents, parents that wait, batches, worktrees and repo locks."""

import subprocess

import pytest

from app import repos
from app.urls import API_STATUS, API_TASK, API_TASK_NEW
from tests.conftest import make_client
from tests.test_api import auth
from tests.test_engine import until

TOML = """
[bench]
lead = "lead"
max_parallel = 6
max_fanout = 3

[providers.fake]
kind = "fake"

[agents.lead]
provider = "fake"
description = "The one you talk to."

[agents.acme]
provider = "fake"
description = "Owns ACME and heads its engineering."
parallel = 2

[agents.acme.project]
name = "ACME"
repos = ["{repo}"]

[worker]
parallel = 3

[agents.locker]
provider = "fake"
description = "Works in the checkout."
parallel = 2
repo = "lock"

[agents.scribe]
provider = "fake"
description = "Transcripts."
"""


def git(repo, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "acme-repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "README.md").write_text("acme\n")
    git(r, "add", ".")
    git(r, "commit", "-q", "-m", "first")
    return r


@pytest.fixture
async def live(home, repo, monkeypatch):
    (home / "bench.toml").write_text(TOML.replace("{repo}", str(repo)))
    monkeypatch.setenv("BENCH_HOME", str(home))
    monkeypatch.delenv("PROJECT_DATA_DIR", raising=False)
    monkeypatch.delenv("DATABASE_PATH", raising=False)
    monkeypatch.setenv("BENCH_ENGINE", "1")
    async with make_client(home) as c:
        yield c


async def new_task(client, home, body, agent="", task=None):
    r = await client.post(
        API_TASK_NEW.href(), json=body, headers=auth(home, agent=agent, task=task)
    )
    assert r.status_code == 201, r.text
    return r.json()["task"]


async def get_task(client, home, task_id):
    return (await client.get(API_TASK.href(task_id), headers=auth(home))).json()


async def test_several_workers_run_at_once(live, home):
    for n in range(3):  # no agent named: a new worker for each
        await new_task(live, home, {"brief": f"FAKE_SLEEP: 1.5\nFAKE_REPLY: part {n}"})

    async def three_running():
        status = (await live.get(API_STATUS.href(), headers=auth(home))).json()
        return status["counts"]["running"] == 3

    await until(three_running, 10)


async def test_a_parent_waits_for_its_batch_and_wakes_once(live, home):
    parent = await new_task(
        live,
        home,
        {
            "agent": "acme",
            "brief": "FAKE_SLEEP: 1\nFAKE_REPLY: handed out two parts",
        },
    )

    async def running():
        return (await get_task(live, home, parent))["task"]["status"] == "running"

    await until(running)
    for n in (1, 2):
        await new_task(
            live,
            home,
            {
                "brief": f"FAKE_SLEEP: 2.5\nFAKE_REPLY: part {n} done",
                "batch": "b1",
            },
            agent="acme",
            task=parent,
        )

    async def done():
        t = await get_task(live, home, parent)
        return t if t["task"]["status"] == "done" else None

    t = await until(done, 20)
    bodies = [m["body"] for m in t["messages"]]
    assert "Waiting for 2 open subtask(s)." in bodies
    assert [k["status"] for k in t["children"]] == ["done", "done"]
    assert [k["agent"] for k in t["children"]] == ["worker", "worker"]  # new workers, no engineer
    assert all(k["project"] == "acme" for k in t["children"])  # inherited from the parent
    # each subtask had its own worktree, on a branch that started from the parent's branch
    assert all(k["base"] == t["task"]["base"] for k in t["children"])
    kinds = (await live.get("/api/status", headers=auth(home))).json()  # still alive
    assert kinds["counts"]["open_tasks"] == 0
    # the batch woke the parent once: one batch.done event, and no task.done events for it
    import sqlite3

    db = sqlite3.connect(home / ".bench" / "bench.sqlite3")
    events = db.execute(
        "SELECT kind, body FROM events WHERE agent = 'acme' AND kind != 'task'"
    ).fetchall()
    assert [e[0] for e in events] == ["batch.done"]
    assert "part 1 done" in events[0][1] and "part 2 done" in events[0][1]


async def test_a_task_for_a_project_agent_works_in_its_own_worktree(live, home, repo):
    task_id = await new_task(live, home, {"agent": "acme", "brief": "FAKE_REPLY: looked around"})

    async def done():
        t = await get_task(live, home, task_id)
        return t if t["task"]["status"] == "done" else None

    t = (await until(done))["task"]
    assert t["agent"] == "acme" and t["project"] == "acme"
    # With no commits the worktree and the branch are gone: the task no longer shows
    # them, and the result says so.
    assert t["branch"] == "" and t["workdir"] == "" and t["base"]
    assert "No commits" in t["result"]
    assert git(repo, "branch", "--list", f"bench/{task_id}-*") == ""
    assert "worktrees" not in git(repo, "worktree", "list")


async def test_a_lock_lets_one_task_at_a_time_use_the_checkout(live, home):
    first = await new_task(
        live,
        home,
        {"agent": "locker", "brief": "FAKE_SLEEP: 1.5\nFAKE_REPLY: one"},
        agent="acme",  # the project agent hands it out: it works for ACME
    )
    second = await new_task(
        live, home, {"agent": "locker", "brief": "FAKE_REPLY: two"}, agent="acme"
    )

    async def first_running():
        return (await get_task(live, home, first))["task"]["status"] == "running"

    await until(first_running)
    assert (await get_task(live, home, second))["task"]["status"] == "queued"

    async def both_done():
        a, b = await get_task(live, home, first), await get_task(live, home, second)
        return a["task"]["status"] == b["task"]["status"] == "done"

    await until(both_done)
    a, b = await get_task(live, home, first), await get_task(live, home, second)
    assert a["task"]["updated"] <= b["task"]["updated"]


async def test_fanout_is_capped(live, home):
    parent = await new_task(live, home, {"agent": "acme", "brief": "FAKE_SLEEP: 3\nFAKE_REPLY: x"})
    for n in range(3):
        await new_task(
            live,
            home,
            {"brief": f"FAKE_SLEEP: 3\nFAKE_REPLY: {n}"},
            agent="acme",
            task=parent,
        )
    r = await live.post(
        API_TASK_NEW.href(),
        json={"brief": "one more"},
        headers=auth(home, agent="acme", task=parent),
    )
    assert r.status_code == 409 and "max_fanout" in r.json()["error"]


async def test_a_subtask_branch_starts_from_its_parent_branch(repo, tmp_path):
    root = tmp_path / "wt"
    parent = await repos.ensure_worktree(repo, root, 1, "Build the feature", "HEAD")
    (parent.path / "a.txt").write_text("from the parent\n")
    git(parent.path, "add", ".")
    git(parent.path, "commit", "-q", "-m", "parent work")
    child = await repos.ensure_worktree(repo, root, 2, "One part", parent.branch)
    assert (child.path / "a.txt").read_text() == "from the parent\n"
    (child.path / "b.txt").write_text("child\n")
    git(child.path, "add", ".")
    git(child.path, "commit", "-q", "-m", "child work")
    line = await repos.finish_worktree(repo, child)
    assert "1 commit(s)" in line and not child.path.exists()
    git(parent.path, "merge", "-q", child.branch)
    assert (parent.path / "b.txt").exists()
    assert await repos.prune_merged(repo, parent.branch, [child.branch, "bench/none"]) == [
        child.branch
    ]
    assert git(repo, "branch", "--list", child.branch) == ""
    (parent.path / "dirty.txt").write_text("not committed")
    assert "uncommitted" in await repos.finish_worktree(repo, parent)
    assert parent.path.exists()
