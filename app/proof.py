"""What Bench itself sees in git, next to what the agent says: the proof before you approve.

For a task with a branch: the commits on it since its base, the files changed (+ and −), the
files left uncommitted in its worktree, a pull request if the agent opened one, and the test
commands its runs ran with their exit codes. `claims` compares that with the agent's own words
and flags the gaps ("says it committed; Bench sees no commits").
"""

import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from app import repos
from app.data import Task
from app.runlog import RunView

PR_URL = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+")
TEST_CMD = re.compile(
    r"\b(pytest|just (?:check|test)|npm (?:run )?test|make test|go test|cargo test|uv run pytest|dotnet test|mvn test|gradle test)\b"
)


@dataclass(frozen=True, slots=True)
class FileChange:
    path: str
    added: int
    removed: int


@dataclass(frozen=True, slots=True)
class Commit:
    sha: str
    subject: str
    when: str


@dataclass(frozen=True, slots=True)
class CheckRun:
    command: str
    ok: bool


@dataclass(frozen=True, slots=True)
class Proof:
    repo: str = ""
    branch: str = ""
    base: str = ""
    workdir: str = ""
    commits: tuple[Commit, ...] = ()
    files: tuple[FileChange, ...] = ()
    dirty: tuple[str, ...] = ()
    pr: str = ""
    tests: tuple[CheckRun, ...] = ()
    error: str = ""

    @property
    def added(self) -> int:
        return sum(f.added for f in self.files)

    @property
    def removed(self) -> int:
        return sum(f.removed for f in self.files)

    @property
    def empty(self) -> bool:
        return not (self.commits or self.files or self.dirty or self.pr or self.tests)

    def line(self) -> str:
        """'3 commits · +42 −0 in 2 files · tests passed' for a card."""
        bits = []
        if self.commits:
            bits.append(f"{len(self.commits)} commit{'s' if len(self.commits) != 1 else ''}")
        if self.files:
            bits.append(f"+{self.added} −{self.removed} in {len(self.files)} files")
        if self.dirty:
            bits.append(f"{len(self.dirty)} uncommitted")
        if self.tests:
            bits.append("tests passed" if self.tests[-1].ok else "tests FAILED")
        return " · ".join(bits) or "no changes"


def claims(result: str, proof: Proof) -> list[str]:
    """Where the agent's words and Bench's own check disagree."""
    low = result.lower()
    out = []
    if re.search(r"\bcommit(ted|s)?\b", low) and not proof.commits and proof.branch:
        out.append("The agent says it committed, but Bench sees no commits on the branch.")
    if re.search(r"tests? (pass|passed|green)|all (\d+ )?tests|checks? (pass|green)", low):
        if proof.tests and not proof.tests[-1].ok:
            out.append("The agent says the tests pass, but the last test run failed.")
        elif not proof.tests:
            out.append("The agent says the tests pass, but Bench saw no test command run.")
    if re.search(r"\b(opened|created) (a |the )?(pr|pull request)\b", low) and not proof.pr:
        out.append("The agent says it opened a pull request, but Bench found no link to one.")
    return out


def _numstat(text: str) -> tuple[FileChange, ...]:
    out = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            a, r, path = parts
            out.append(
                FileChange(path, int(a) if a.isdecimal() else 0, int(r) if r.isdecimal() else 0)
            )
    return tuple(out)


async def proof_for(task: Task, repo: Path | None, runs: list[RunView]) -> Proof:
    """Bench's own look at a task's branch and runs. Never raises: a git error is a field."""
    text = "\n".join([task.result, *(r.text for r in runs)])
    pr = (PR_URL.findall(text) or [""])[-1]
    tests = tuple(
        CheckRun(s.summary, not s.is_error)
        for r in runs
        for s in r.steps
        if s.kind == "tool" and TEST_CMD.search(s.summary)
    )
    if repo is None or not task.base:
        return Proof(pr=pr, tests=tests)
    branch = task.branch
    base = task.base
    try:
        commits: tuple[Commit, ...] = ()
        files: tuple[FileChange, ...] = ()
        if branch and await repos.branch_exists(repo, branch):
            log = await repos.git(
                repo, "log", "--format=%h%x09%s%x09%cr", f"{base}..{branch}", check=False
            )
            commits = tuple(
                Commit(*(line.split("\t", 2) + ["", ""])[:3]) for line in log.splitlines() if line
            )
            files = _numstat(
                await repos.git(repo, "diff", "--numstat", f"{base}...{branch}", check=False)
            )
        dirty: tuple[str, ...] = ()
        if task.workdir and Path(task.workdir).is_dir():
            status = await repos.git(Path(task.workdir), "status", "--porcelain", check=False)
            dirty = tuple(line[3:] for line in status.splitlines() if line.strip())
        return Proof(str(repo), branch, base, task.workdir, commits, files, dirty, pr, tests)
    except repos.GitError as e:
        return Proof(str(repo), branch, base, task.workdir, pr=pr, tests=tests, error=str(e)[:300])


async def diff_for(task: Task, repo: Path) -> str:
    """The whole change of a task: its branch against its base, then what is uncommitted."""
    parts = []
    if task.branch and task.base and await repos.branch_exists(repo, task.branch):
        parts.append(await repos.git(repo, "diff", f"{task.base}...{task.branch}", check=False))
    if task.workdir and Path(task.workdir).is_dir():
        if dirty := await repos.git(Path(task.workdir), "diff", "HEAD", check=False):
            parts.append(dirty)
    return "\n".join(p for p in parts if p)


@dataclass(slots=True)
class Proofs:
    """A short cache: pages repaint often, git does not change that fast."""

    ttl: float = 4.0
    items: dict[int, tuple[float, Proof]] = field(default_factory=dict)

    async def get(self, task: Task, repo: Path | None, runs: list[RunView]) -> Proof:
        hit = self.items.get(task.id)
        if hit and time.monotonic() - hit[0] < self.ttl:
            return hit[1]
        found = await proof_for(task, repo, runs)
        self.items[task.id] = (time.monotonic(), found)
        return found
