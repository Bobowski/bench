"""Branches: what agents left in the project repos (worktrees and bench/* branches), and the
top bar's "need you" count, which every page streams.
"""

from dataclasses import dataclass
from pathlib import Path

from litewriter import LiteWriter
from stario import App, Context, Writer, h
from stario.datastar import SSE, at, data, read_signals
from stario.markup import HtmlElement

from app import data as db_
from app import repos
from app.data import BOARD_CHANGES, Task
from app.engine import Engine
from app.layout import Chrome, back, badge, head, icon, project_chip
from app.pages.proofview import editor_links
from app.urls import ALERTS_LIVE, BRANCH_DELETE, BRANCHES, BRANCHES_CLEAN, TASK, TASKS
from app.workspace import Settings, Workspace, WorkspaceError


@dataclass(frozen=True, slots=True)
class BranchesPage:
    ws: Workspace
    db: LiteWriter
    chrome: Chrome

    engine: Engine

    def register(self, app: App) -> None:
        app.add(BRANCHES, self.branches)
        app.add(BRANCH_DELETE, self.branch_delete)
        app.add(BRANCHES_CLEAN, self.branches_clean)
        app.add(ALERTS_LIVE, self.alerts_live)

    async def alerts_live(self, c: Context, w: Writer) -> None:
        """The top bar's count, on every page: questions and failures that wait for you."""
        sse = SSE(w)
        async with self.db.watch(BOARD_CHANGES) as changes:
            async for _ in c.alive(changes):
                sse.patch_elements(self.chrome.alerts())

    async def branches(self, c: Context, w: Writer) -> None:
        found = await self.engine.branches(self.agent_of(c))
        tasks = db_.tasks_by_id(self.db, [b.task_id for _, b in found if b.task_id])
        w.html(
            self.chrome.shell(
                "tasks",
                "Branches",
                back(TASKS.href(), "Tasks"),
                head(
                    "Branches",
                    "What agents left in your repos: worktrees and bench/* branches.",
                    h.Button(
                        {"class": "btn"},
                        data.on(
                            "click",
                            "confirm('Remove clean worktrees and merged or empty branches of "
                            "finished tasks?') && " + at.post(BRANCHES_CLEAN.href()),
                        ),
                        icon("trash"),
                        "Clean up",
                    ),
                ),
                render_branches(found, tasks),
            )
        )

    async def branch_delete(self, c: Context, w: Writer) -> None:
        s = await read_signals(c.req)
        repo, branch = str(s.get("repo", "")), str(s.get("branch", ""))
        known = {str(b.repo): b for _, b in await self.engine.branches()}
        if repo not in known:
            SSE(w).patch_signals({"_toast": "Not a project repo."})
            return
        try:
            line = await repos.remove_branch(Path(repo), branch, force=bool(s.get("force")))
        except repos.GitError as e:
            line = str(e)
        SSE(w).patch_signals({"_toast": line})
        SSE(w).navigate(BRANCHES.href())

    async def branches_clean(self, c: Context, w: Writer) -> None:
        done = await self.engine.clean()
        SSE(w).patch_signals({"_toast": f"Removed {len(done)}." if done else "Nothing to clean."})
        SSE(w).navigate(BRANCHES.href())

    def settings(self) -> Settings | None:
        try:
            return self.ws.settings()
        except WorkspaceError:
            return None

    def agent_of(self, c: Context) -> str:
        """?agent=acme: only that project agent's repos."""
        settings = self.settings()
        return settings.project_of(c.req.query.get("agent", "")) if settings else ""


def render_branches(
    found: list[tuple[str, repos.BranchInfo]], tasks: dict[int, Task]
) -> HtmlElement:
    if not found:
        return h.P({"class": "empty-line"}, "No Bench branches in your project repos.")
    rows = []
    for slug, b in found:
        task = tasks.get(b.task_id or 0)
        state = (
            "merged"
            if b.merged
            else f"{b.ahead} commit{'s' if b.ahead != 1 else ''} not in HEAD"
            if b.ahead
            else "no commits"
        )
        payload = f"{{repo: {str(b.repo)!r}, branch: {b.branch!r}}}"
        rows.append(
            h.Li(
                {"class": "branch-row"},
                h.Div(
                    h.P(h.Code(b.branch), " ", project_chip(slug)),
                    h.P(
                        {"class": "muted small"},
                        h.A({"href": TASK.href(task.id)}, f"#{task.id} {task.title}")
                        if task
                        else "no task",
                        " ",
                        badge(task.status) if task else None,
                        f" · {state} · {b.when}",
                        f" · {b.dirty} uncommitted" if b.dirty else "",
                    ),
                ),
                h.Div(
                    {"class": "row-actions"},
                    *editor_links(b.worktree),
                    h.Button(
                        {"type": "button", "class": "btn small ghost"},
                        data.on(
                            "click",
                            f"confirm('Remove {b.branch}"
                            + (" and its worktree" if b.worktree else "")
                            + (
                                "? It has commits that are not in HEAD."
                                if b.ahead and not b.merged
                                else "?"
                            )
                            + f"') && {at.post(BRANCH_DELETE.href(), payload=payload)}",
                        ),
                        icon("trash"),
                        "Remove",
                    ),
                ),
            )
        )
    return h.Ul({"class": "rows branch-rows"}, *rows)
