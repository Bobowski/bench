"""Bench changing itself: the upgrade API, the notes, and the supervisor's swap and rollback."""

import subprocess
from pathlib import Path

import pytest

from app.supervisor import StepFailed, Supervisor
from app.supervisor_files import load_release, read_notes, take_requests, write_note
from app.urls import API_ANSWER, API_HEALTH, API_TASK, API_TASK_NEW, API_UPGRADE, API_UPGRADES
from app.workspace import Workspace
from tests.conftest import make_client
from tests.test_api import auth
from tests.test_delegation import git
from tests.test_engine import until

SELF_TOML = """
[bench]
lead = "lead"

[providers.fake]
kind = "fake"

[agents.lead]
provider = "fake"
description = "The one you talk to."

[agents.bench-dev]
provider = "fake"
description = "Changes Bench."

[agents.bench-dev.project]
name = "Bench"
repos = ["{src}"]
self = true

[agents.scribe]
provider = "fake"
description = "Transcripts."

[self]
source = "{src}"
max_attempts = 2
"""


@pytest.fixture
def src(tmp_path):
    r = tmp_path / "bench-src"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "a.py").write_text("x = 1\n")
    git(r, "add", ".")
    git(r, "commit", "-q", "-m", "first")
    git(r, "switch", "-q", "-c", "feature")
    (r / "a.py").write_text("x = 2\n")
    git(r, "commit", "-q", "-am", "change")
    git(r, "switch", "-q", "main")
    return r


@pytest.fixture
async def supervised(home, src, monkeypatch):
    (home / "bench.toml").write_text(SELF_TOML.replace("{src}", str(src)))
    monkeypatch.setenv("BENCH_HOME", str(home))
    monkeypatch.delenv("PROJECT_DATA_DIR", raising=False)
    monkeypatch.delenv("DATABASE_PATH", raising=False)
    monkeypatch.setenv("BENCH_ENGINE", "1")
    monkeypatch.setenv("BENCH_SUPERVISED", "1")
    monkeypatch.setenv("BENCH_RELEASE", "abc1234")
    async with make_client(home) as c:
        yield c


async def test_health_reports_the_release(supervised, home):
    h = (await supervised.get(API_HEALTH.href(), headers=auth(home))).json()
    assert h == {
        "ok": True,
        "release": "abc1234",
        "supervised": True,
        "running": 0,
        "draining": False,
    }


async def test_an_agent_upgrade_waits_for_a_yes_then_reaches_the_supervisor(supervised, home, src):
    task_id = (
        await supervised.post(
            API_TASK_NEW.href(),
            json={"agent": "bench-dev", "brief": "FAKE_SLEEP: 30"},
            headers=auth(home),
        )
    ).json()["task"]
    r = await supervised.post(
        API_UPGRADE.href(), json={"ref": "feature"}, headers=auth(home, "bench-dev", task_id)
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["sha"] == git(src, "rev-parse", "feature") and body["approval"]
    supdir = Workspace(home).supervisor_dir
    assert take_requests(supdir) == []  # nothing goes to the supervisor before the yes
    await supervised.post(
        API_ANSWER.href(body["approval"]), json={"answer": "yes"}, headers=auth(home)
    )
    reqs = take_requests(supdir)
    assert reqs == [
        {"kind": "upgrade", "upgrade": body["upgrade"], "ref": "feature", "sha": body["sha"]}
    ]


async def test_a_failed_upgrade_wakes_the_agent_with_the_log_and_counts_attempts(supervised, home):
    task_id = (
        await supervised.post(
            API_TASK_NEW.href(),
            json={"agent": "bench-dev", "brief": "FAKE_SLEEP: 30"},
            headers=auth(home),
        )
    ).json()["task"]
    ws = Workspace(home)
    for _attempt in (1, 2):
        r = await supervised.post(
            API_UPGRADE.href(), json={"ref": "feature"}, headers=auth(home)
        )  # by you: no yes
        upgrade = r.json()["upgrade"]
        # link it to the task as an agent's upgrade would be
        import sqlite3

        db = sqlite3.connect(home / ".bench" / "bench.sqlite3")
        db.execute("UPDATE upgrades SET task_id = ? WHERE id = ?", (task_id, upgrade))
        db.commit()
        write_note(
            ws.supervisor_dir,
            {
                "upgrade": upgrade,
                "status": "failed",
                "sha": "",
                "detail": "`uv run pytest` failed:\nE assert 1 == 2",
            },
        )

        async def failed(upgrade=upgrade):
            rows = (await supervised.get(API_UPGRADES.href(), headers=auth(home))).json()[
                "upgrades"
            ]
            return next(u for u in rows if u["id"] == upgrade)["status"] == "failed"

        await until(failed)
    events = (
        sqlite3.connect(home / ".bench" / "bench.sqlite3")
        .execute("SELECT body FROM events WHERE kind = 'upgrade.failed' ORDER BY id")
        .fetchall()
    )
    assert "Attempt 1 of 2" in events[0][0] and "E assert 1 == 2" in events[0][0]
    assert "No attempts left" in events[1][0]
    r = await supervised.post(
        API_UPGRADE.href(), json={"ref": "feature"}, headers=auth(home, "bench-dev", task_id)
    )
    assert r.status_code == 409


async def test_a_self_task_starts_from_the_running_release_commit(supervised, home, src):
    first = git(src, "rev-parse", "main")
    # the running release is "abc1234" in the env, which is not a commit; use a real one
    supervised_task = (
        await supervised.post(
            API_TASK_NEW.href(),
            json={"agent": "bench-dev", "brief": "FAKE_REPLY: ok"},
            headers=auth(home),
        )
    ).json()["task"]

    async def done():
        t = (await supervised.get(API_TASK.href(supervised_task), headers=auth(home))).json()[
            "task"
        ]
        return t if t["status"] in ("done", "failed") else None

    t = await until(done)
    assert t["agent"] == "bench-dev"
    assert (
        t["status"] == "failed" and "abc1234" in t["result"]
    )  # the release must be a commit of the source
    assert git(src, "rev-parse", "main") == first


# The supervisor, with its process steps replaced by fakes --------------------------------


class FakeSupervisor(Supervisor):
    def __init__(self, ws: Workspace, start_ok: dict[str, str], checks_fail: bool = False) -> None:
        super().__init__(ws, "0", {}, say=lambda line: None)
        self.started: list[str] = []
        self.start_ok = start_ok  # release -> '' (healthy) or why it fails
        self.checks_fail = checks_fail

    def build(self, source: Path, sha: str) -> Path:
        return self.releases / sha

    def run_step(self, argv, cwd, name, timeout) -> None:
        if self.checks_fail:
            raise StepFailed(f"`{name}` failed (exit 1):\n\nE boom")

    def start(self, release: str) -> None:
        self.started.append(release)
        self.child_release = release

    def stop_child(self, grace: float = 15.0) -> None:
        pass

    def wait_healthy(self, timeout: float, probation: float) -> str:
        return self.start_ok.get(self.child_release, "")

    def drain(self, timeout: float) -> None:
        (self.root / "drain").parent.mkdir(parents=True, exist_ok=True)
        (self.root / "drain").write_text("x")


def sup_ws(home, src) -> Workspace:
    (home / "bench.toml").write_text(SELF_TOML.replace("{src}", str(src)))
    return Workspace(home)


def test_a_good_upgrade_goes_live_and_keeps_the_previous_release(home, src):
    s = FakeSupervisor(sup_ws(home, src), {})
    s.child_release = "installed"
    s.handle_upgrade({"kind": "upgrade", "upgrade": 7, "ref": "feature", "sha": "f00d"})
    assert s.started == ["f00d"]
    assert (
        load_release(s.root)["current"] == "f00d"
        and load_release(s.root)["previous"] == "installed"
    )
    assert [n["status"] for n in read_notes(s.root)] == ["checking", "draining", "starting", "live"]
    assert not (s.root / "drain").exists()


def test_a_release_that_does_not_start_is_rolled_back(home, src):
    s = FakeSupervisor(sup_ws(home, src), {"bad1": "the server exited with code 1"})
    s.child_release = "good0"
    s.handle_upgrade({"kind": "upgrade", "upgrade": 8, "ref": "feature", "sha": "bad1"})
    assert s.started == ["bad1", "good0"]
    notes = read_notes(s.root)
    assert notes[-1]["status"] == "failed" and "exited with code 1" in notes[-1]["detail"]
    assert load_release(s.root)["current"] == "installed"  # unchanged
    assert not (s.root / "drain").exists()


def test_failed_checks_touch_nothing(home, src):
    s = FakeSupervisor(sup_ws(home, src), {}, checks_fail=True)
    s.child_release = "good0"
    s.handle_upgrade({"kind": "upgrade", "upgrade": 9, "ref": "feature", "sha": "c0de"})
    assert s.started == []
    notes = read_notes(s.root)
    assert [n["status"] for n in notes] == ["checking", "failed"] and "E boom" in notes[-1][
        "detail"
    ]


def test_rollback_swaps_to_the_previous_release(home, src):
    s = FakeSupervisor(sup_ws(home, src), {})
    from app.supervisor_files import save_release

    save_release(s.root, {"current": "new2", "previous": "old1", "history": []})
    s.child_release = "new2"
    s.handle_rollback()
    assert s.started == ["old1"]
    assert load_release(s.root)["current"] == "old1" and load_release(s.root)["previous"] == "new2"


def test_the_release_is_built_from_a_commit(home, src, tmp_path):
    """The real build step: git archive and uv sync on a tiny uv project."""
    proj = tmp_path / "tiny"
    proj.mkdir()
    (proj / "pyproject.toml").write_text(
        '[project]\nname = "tiny"\nversion = "0"\nrequires-python = ">=3.12"\n'
    )
    subprocess.run(["uv", "lock", "-q"], cwd=proj, check=True)
    git(proj, "init", "-q")
    git(proj, "add", ".")
    git(proj, "commit", "-q", "-m", "tiny")
    sha = git(proj, "rev-parse", "HEAD")
    s = Supervisor(
        Workspace(home), "0", {"PATH": __import__("os").environ["PATH"]}, say=lambda line: None
    )
    folder = s.build(proj, sha)
    assert (folder / ".venv" / "bin" / "python").exists() and (folder / ".built").read_text() == sha
