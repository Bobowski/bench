"""Git for tasks: one worktree and one branch for each task, so agents never share a checkout.

A task in `worktree` mode gets `.bench/worktrees/<project>/<id>-<slug>` on branch
`bench/<id>-<slug>`. A subtask starts from its parent's branch, so a lead agent can merge
its workers' branches into its own. When the task ends, a clean worktree is removed; a branch
with commits stays, and the result names it.
"""

import asyncio
import os
import re
from dataclasses import dataclass
from pathlib import Path


class GitError(Exception):
    """A git command failed; the message holds the command and its output."""


@dataclass(frozen=True, slots=True)
class Worktree:
    path: Path
    branch: str
    base: str  # the commit the branch started from


def slug(text: str, limit: int = 32) -> str:
    """'Write CSV rows for the export' -> 'write-csv-rows-for-the-export', cut at a whole word."""
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    if len(s) > limit:
        cut = s[: limit + 1]
        s = cut[: cut.rfind("-")] if "-" in cut else s[:limit]
    return s.strip("-") or "task"


async def git(repo: Path, *args: str, check: bool = True) -> str:
    proc = await asyncio.create_subprocess_exec(
        "git",
        "-C",
        str(repo),
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL,
    )
    out, err = await proc.communicate()
    if check and proc.returncode != 0:
        msg = (err or out).decode(errors="replace").strip()
        raise GitError(f"git {' '.join(args)}: {msg[:800]}")
    return out.decode(errors="replace").strip()


async def is_repo(path: Path) -> bool:
    if not path.is_dir():
        return False
    return (await git(path, "rev-parse", "--is-inside-work-tree", check=False)) == "true"


async def resolve(repo: Path, ref: str) -> str:
    return await git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")


async def branch_exists(repo: Path, branch: str) -> bool:
    out = await git(repo, "branch", "--list", branch, check=False)
    return bool(out.strip())


async def ensure_worktree(
    repo: Path, root: Path, task_id: int, title: str, base_ref: str
) -> Worktree:
    """Create the task's worktree, or return it when it exists."""
    name = f"{task_id}-{slug(title)}"
    path = root / name
    branch = f"bench/{name}"
    if path.is_dir() and (path / ".git").exists():
        base = await git(repo, "merge-base", base_ref or "HEAD", branch, check=False)
        return Worktree(path, branch, base)
    root.mkdir(parents=True, exist_ok=True)
    await git(repo, "worktree", "prune")
    if await branch_exists(repo, branch):
        await git(repo, "worktree", "add", str(path), branch)
        base = await git(repo, "merge-base", base_ref or "HEAD", branch, check=False)
        return Worktree(path, branch, base)
    base = await resolve(repo, base_ref or "HEAD")
    await git(repo, "worktree", "add", "-b", branch, str(path), base)
    return Worktree(path, branch, base)


NO_PUSH_HOOK = """#!/bin/sh
# Written by Bench: the agent of this worktree may not push (push = false in bench.toml).
echo "bench: this agent may not push from this worktree (push = false)." >&2
exit 1
"""


async def guard_push(repo: Path, wt: Path, hooks: Path, allow: bool) -> None:
    """Give the worktree its own hooks folder (outside the worktree, where the agent may not
    write) with a pre-push hook that refuses unless the agent may push. The repo's other
    hooks stay: the folder links to them. Only this worktree sees the folder
    (`extensions.worktreeConfig`, `git config --worktree`)."""
    original = Path(await git(repo, "rev-parse", "--path-format=absolute", "--git-path", "hooks"))
    hooks.mkdir(parents=True, exist_ok=True)
    for old in hooks.iterdir():
        old.unlink(missing_ok=True)
    if original.is_dir():
        for hook in original.iterdir():
            if hook.suffix == ".sample" or hook.name == "pre-push" or not hook.is_file():
                continue
            if os.access(hook, os.X_OK):
                (hooks / hook.name).symlink_to(hook)
    first = original / "pre-push"
    if not allow:
        body = NO_PUSH_HOOK
    elif first.is_file() and os.access(first, os.X_OK):
        body = f'#!/bin/sh\nexec "{first}" "$@"\n'
    else:
        body = "#!/bin/sh\nexit 0\n"
    hook = hooks / "pre-push"
    hook.write_text(body)
    hook.chmod(0o755)
    if await git(repo, "config", "--get", "extensions.worktreeConfig", check=False) != "true":
        await git(repo, "config", "extensions.worktreeConfig", "true")
    await git(wt, "config", "--worktree", "core.hooksPath", str(hooks))


async def finish_worktree(repo: Path, wt: Worktree) -> str:
    """Remove a clean worktree; keep a dirty one. Returns one line for the task result."""
    if not wt.path.is_dir():
        return ""
    dirty = await git(wt.path, "status", "--porcelain", check=False)
    ahead_raw = await git(repo, "rev-list", "--count", f"{wt.base}..{wt.branch}", check=False)
    ahead = int(ahead_raw) if ahead_raw.isdecimal() else 0
    if dirty:
        return (
            f"Worktree kept at {wt.path}: it has uncommitted changes. "
            f"Branch `{wt.branch}`, {ahead} commit(s) on {wt.base[:8]}."
        )
    await git(repo, "worktree", "remove", str(wt.path), check=False)
    if ahead == 0:
        await git(repo, "branch", "-D", wt.branch, check=False)
        return "No commits: the worktree and the branch are removed."
    return f"Branch `{wt.branch}`: {ahead} commit(s) on {wt.base[:8]}. The worktree is removed; merge the branch to use it."


async def prune_merged(repo: Path, into: str, branches: list[str]) -> list[str]:
    """Delete the branches that `into` already contains. Returns the deleted names."""
    gone: list[str] = []
    for branch in branches:
        if branch and await branch_exists(repo, branch) and await _is_ancestor(repo, branch, into):
            await git(repo, "branch", "-D", branch, check=False)
            gone.append(branch)
    return gone


async def _is_ancestor(repo: Path, a: str, b: str) -> bool:
    proc = await asyncio.create_subprocess_exec(
        "git",
        "-C",
        str(repo),
        "merge-base",
        "--is-ancestor",
        a,
        b,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    return await proc.wait() == 0


@dataclass(frozen=True, slots=True)
class BranchInfo:
    repo: Path
    branch: str
    task_id: int | None
    ahead: int  # commits not in the repo's HEAD
    merged: bool  # HEAD already contains it
    when: str  # last commit, relative
    worktree: str  # its worktree folder, or ''
    dirty: int  # uncommitted files in that worktree


async def bench_branches(repo: Path) -> list[BranchInfo]:
    """Every `bench/*` branch of a repo, with its worktree and how far it is from HEAD."""
    refs = await git(
        repo,
        "for-each-ref",
        "refs/heads/bench/",
        "--format=%(refname:short)%09%(committerdate:relative)",
        check=False,
    )
    trees: dict[str, str] = {}
    current = ""
    for line in (await git(repo, "worktree", "list", "--porcelain", check=False)).splitlines():
        if line.startswith("worktree "):
            current = line[9:]
        elif line.startswith("branch refs/heads/"):
            trees[line[18:]] = current
    out: list[BranchInfo] = []
    for line in refs.splitlines():
        branch, _, when = line.partition("\t")
        m = re.match(r"bench/(\d+)-", branch)
        ahead_raw = await git(repo, "rev-list", "--count", f"HEAD..{branch}", check=False)
        tree = trees.get(branch, "")
        dirty = 0
        if tree and Path(tree).is_dir():
            dirty = len((await git(Path(tree), "status", "--porcelain", check=False)).splitlines())
        out.append(
            BranchInfo(
                repo,
                branch,
                int(m[1]) if m else None,
                int(ahead_raw) if ahead_raw.isdecimal() else 0,
                await _is_ancestor(repo, branch, "HEAD"),
                when,
                tree,
                dirty,
            )
        )
    return out


async def remove_branch(repo: Path, branch: str, force: bool = False) -> str:
    """Remove a Bench branch and its worktree. A worktree with uncommitted work stays unless
    `force`. Returns what happened, in one line."""
    if not branch.startswith("bench/"):
        raise GitError(f"{branch} is not a Bench branch")
    for b in await bench_branches(repo):
        if b.branch != branch:
            continue
        if b.worktree:
            if b.dirty and not force:
                return f"{branch}: kept, its worktree has {b.dirty} uncommitted file(s)"
            await git(repo, "worktree", "remove", "--force", b.worktree, check=False)
        await git(repo, "branch", "-D", branch, check=False)
        return f"{branch}: removed"
    return f"{branch}: not found"
