"""Proof before approval: Bench's own look at a task's branch, its runs, and the gaps."""

import subprocess
from pathlib import Path

from stario.json import dumps

from app import repos
from app.data import Task
from app.proof import CheckRun, Proof, claims, proof_for
from app.runlog import read_run


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout


def make_repo(tmp: Path) -> Path:
    repo = tmp / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    (repo / "a.py").write_text("x = 1\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "start")
    return repo


def task(**kw) -> Task:
    base = dict(
        id=7,
        agent="engineer",
        project="acme",
        title="CSV",
        brief="b",
        status="done",
        parent_id=None,
        requested_by="you",
        result="",
        created="",
        updated="",
    )
    base.update(kw)
    return Task(**base)  # type: ignore[arg-type]


async def test_proof_sees_commits_changes_and_uncommitted(tmp_path):
    repo = make_repo(tmp_path)
    wt = await repos.ensure_worktree(repo, tmp_path / "wts", 7, "CSV export", "HEAD")
    (wt.path / "a.py").write_text("x = 2\ny = 3\n")
    git(wt.path, "commit", "-qam", "Write rows")
    (wt.path / "b.py").write_text("new\n")
    p = await proof_for(
        task(branch=wt.branch, base=wt.base, workdir=str(wt.path), result="Committed. Tests pass."),
        repo,
        [],
    )
    assert [c.subject for c in p.commits] == ["Write rows"]
    assert p.files[0].path == "a.py" and p.added == 2 and p.removed == 1
    assert p.dirty == ("b.py",)
    assert "1 commit" in p.line() and "+2 −1" in p.line()
    gaps = claims("Committed. Tests pass.", p)
    assert gaps == ["The agent says the tests pass, but Bench saw no test command run."]


def test_claims_catch_a_commit_that_is_not_there():
    p = Proof(branch="bench/7-x", base="abc")
    assert "no commits" in claims("I committed the fix.", p)[0]
    failed = Proof(branch="b", base="a", tests=(CheckRun("pytest", False),))
    assert any("last test run failed" in g for g in claims("All tests pass", failed))


def test_a_run_reads_as_steps_with_outputs_and_cost(tmp_path):
    path = tmp_path / "1.jsonl"
    lines = [
        {"type": "system", "session_id": "s"},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "Running tests"}]}},
        {
            "type": "assistant",
            "message": {
                "content": [
                    {
                        "type": "tool_use",
                        "id": "t1",
                        "name": "Bash",
                        "input": {"command": "pytest -q"},
                    }
                ]
            },
        },
        {
            "type": "user",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "t1",
                        "content": "1 failed",
                        "is_error": True,
                    }
                ]
            },
        },
        {
            "type": "assistant",
            "message": {
                "content": [
                    {
                        "type": "tool_use",
                        "id": "t2",
                        "name": "Edit",
                        "input": {
                            "file_path": "/r/a.py",
                            "old_string": "x = 1",
                            "new_string": "x = 2",
                        },
                    }
                ]
            },
        },
        {
            "type": "user",
            "message": {"content": [{"type": "tool_result", "tool_use_id": "t2", "content": "ok"}]},
        },
        {
            "type": "result",
            "result": "Done",
            "total_cost_usd": 0.41,
            "num_turns": 5,
            "usage": {"input_tokens": 100, "output_tokens": 20},
        },
    ]
    path.write_text("\n".join(dumps(x) for x in lines))
    view = read_run(path)
    tools = [s for s in view.steps if s.kind == "tool"]
    assert tools[0].summary == "pytest -q" and tools[0].is_error and tools[0].output == "1 failed"
    assert "-x = 1" in tools[1].detail and "+x = 2" in tools[1].detail
    assert (
        view.cost == 0.41 and view.turns == 5 and view.tokens == 120 and view.files == ["/r/a.py"]
    )


async def test_clean_removes_merged_and_empty_branches_only(tmp_path):
    repo = make_repo(tmp_path)
    empty = await repos.ensure_worktree(repo, tmp_path / "wts", 1, "empty", "HEAD")
    work = await repos.ensure_worktree(repo, tmp_path / "wts", 2, "work", "HEAD")
    (work.path / "c.py").write_text("c\n")
    git(work.path, "add", ".")
    git(work.path, "commit", "-qm", "c")
    found = {b.branch: b for b in await repos.bench_branches(repo)}
    assert found[empty.branch].ahead == 0 and found[work.branch].ahead == 1
    assert found[empty.branch].worktree
    assert "removed" in await repos.remove_branch(repo, empty.branch)
    assert empty.branch not in {b.branch for b in await repos.bench_branches(repo)}
