"""Pass 3: undo a cancel or a delete, notifications beyond macOS, Linux and WSL, and the
Connections page order."""

import asyncio

import httpx
from stario.markup import render

from app import data, notify, system
from app.connectors import Connection
from app.dictation import Dictation
from app.notify import Notifier
from app.pages.setup import render_connections
from app.urls import (
    API_TASK_RESTORE,
    API_TIMER_RESTORE,
    DELETE_TIMER,
    RESTORE_TIMER,
    SCHEDULE,
    SETUP,
    TASK,
    TASK_CANCEL,
    TASK_RESTORE,
)
from app.workspace import Workspace
from tests.test_api import auth
from tests.test_pages import check


def _db(home):
    from litewriter import LiteWriter

    return LiteWriter(home / ".bench" / "bench.sqlite3", schema=data.schema)


async def test_a_cancelled_task_comes_back_with_its_thread(client, home):
    async with _db(home) as db:
        tid = await db.write(data.add_task, "github", "Fix CI", "brief")
        kid = await db.write(data.add_task, "worker", "Part", "brief", parent_id=tid)
        await db.write(data.save_session, "github", data.task_thread(tid), "fake", "s-1")
    r = await client.post(TASK_CANCEL.href(tid), json={})
    assert TASK_RESTORE.href(tid) in r.text  # the toast offers Undo
    page = (await client.get(TASK.href(tid))).text
    assert "Restore" in page
    await client.post(TASK_RESTORE.href(tid), json={})
    async with _db(home) as db:
        task, sub = data.get_task(db, tid), data.get_task(db, kid)
        assert task is not None and task.status == "queued"
        assert sub is not None and sub.status == "queued"
        # the same provider session: the agent goes on where it stopped
        assert data.get_session(db, "github", data.task_thread(tid)) is not None
        assert data.has_pending(db, "github", data.task_thread(tid))
    # only a cancelled task comes back
    r = await client.post(API_TASK_RESTORE.href(tid), json={}, headers=auth(home))
    assert r.status_code == 404


async def test_a_deleted_timer_stays_seven_days_and_comes_back(client, home):
    async with _db(home) as db:
        timer = await db.write(
            data.add_timer, "lead", "Brief me", "30 8 * * 1-5", "2026-12-08T08:30"
        )
    r = await client.post(DELETE_TIMER.href(timer), json={})
    assert RESTORE_TIMER.href(timer) in r.text
    async with _db(home) as db:
        assert not data.list_timers(db) and not data.due_timers(db, "2099-01-01T00:00")
        assert [t.id for t in data.deleted_timers(db)] == [timer]
    page = (await client.get(SCHEDULE.href())).text
    assert "Deleted in the last 7 days" in page
    assert not await check(client, SCHEDULE.href())
    r = await client.post(API_TIMER_RESTORE.href(timer), json={}, headers=auth(home))
    assert r.status_code == 200
    async with _db(home) as db:
        assert [t.id for t in data.list_timers(db)] == [timer]
        # older than 7 days: gone for good at the next delete
        await db.write(data.delete_timer, timer)
    from tests.conftest import sql

    sql(home, "UPDATE timers SET deleted = datetime('now', '-8 days')")
    async with _db(home) as db:
        assert not await db.write(data.restore_timer, timer)


async def test_ntfy_gets_a_push_only_when_you_set_the_url(home):
    ws = Workspace(home)
    got: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        got.append(request)
        return httpx.Response(200)

    n = Notifier(ws)
    n.transport = httpx.MockTransport(answer)
    n.allowed = lambda: True  # the ntfy seam only; the desktop is off below
    await n.send("failed", "#3 failed: Deploy", "not signed in")
    assert not got  # no default topic
    toml = (home / "bench.toml").read_text()
    (home / "bench.toml").write_text(
        toml + '\n[notify]\ndesktop = false\nntfy = "https://ntfy.sh/bench-test-topic"\n'
    )
    n.last_out = 0.0  # a new burst window
    await n.send("failed", "#3 failed: Deploy", "not signed in")
    assert len(got) == 1 and str(got[0].url) == "https://ntfy.sh/bench-test-topic"
    assert got[0].headers["Title"] == "Bench: #3 failed: Deploy"
    assert got[0].headers["Priority"] == "high" and got[0].content == b"not signed in"


def test_ntfy_must_be_https(home):
    import pytest

    from app.workspace import WorkspaceError

    (home / "bench.toml").write_text(
        (home / "bench.toml").read_text() + '\n[notify]\nntfy = "http://ntfy.sh/x"\n'
    )
    with pytest.raises(WorkspaceError, match="https"):
        Workspace(home).settings()


async def test_the_notifier_never_runs_a_program_under_pytest(home, monkeypatch):
    import asyncio

    async def boom(*args, **kwargs):
        raise AssertionError(f"a notification ran a program: {args}")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", boom)
    monkeypatch.delenv("BENCH_NOTIFY")  # even without the fixture: pytest itself is enough
    n = Notifier(Workspace(home))
    await n.send("question", "github asks", "May I?")
    await n.send("test", "Bench", "Notifications work.")
    assert n.sent  # it would have gone out
    assert not notify.notify_allowed()


async def test_calm_by_default_one_per_task_and_bursts_grouped(home, monkeypatch):
    n = Notifier(Workspace(home))
    out: list[tuple[str, str, str]] = []

    async def keep(kind, title, text):
        out.append((kind, title, text))

    monkeypatch.setattr(n, "_out", keep)
    await n.send("done", "#1 done", "x", key="task:1")  # not on by default
    await n.send("failed", "#2 failed", "x", key="task:2")
    await n.send("failed", "#2 failed again", "x", key="task:2")  # same task: it waits
    assert [t for _, t, _ in out] == ["#2 failed"]
    assert [t for _, t, _ in n.held] == ["#2 failed again"]  # held for the next group, not lost
    monkeypatch.setattr(notify, "BURST", 0.2)
    n.last_out = 0.0
    await n.send("question", "a asks", "x", key="t:a")
    await n.send("question", "b asks", "x", key="t:b")
    await n.send("question", "c asks", "x", key="t:c")
    await asyncio.sleep(0.4)
    await n.flush_due()
    assert out[-2][1] == "a asks" and out[-1][1] == "3 things need you"
    assert "#2 failed again" in out[-1][2] and not n.held


def test_the_desktop_command_per_system(monkeypatch):
    monkeypatch.setattr(notify.shutil, "which", lambda name: f"/usr/bin/{name}")
    mac = notify.desktop_command("Ask", "May I?", "Darwin")
    linux = notify.desktop_command("Ask", "May I?", "Linux")
    assert mac is not None and mac[0] == "osascript"
    assert linux == ["notify-send", "--app-name=Bench", "Bench: Ask", "May I?"]
    monkeypatch.setattr(notify.shutil, "which", lambda name: None)
    assert notify.desktop_command("Ask", "May I?", "Linux") is None
    assert notify.desktop_status("Linux")[0] == "off"
    assert "not on this system" in notify.desktop_status("Linux")[1]


async def test_the_open_tab_gets_the_newest_notification(client, home):
    ws = Workspace(home)
    async with _db(home) as db:
        await Notifier(ws, db).send("question", "github asks", "May I run npm test?")
    page = (await client.get(SETUP.href(query={"tab": "start"}))).text
    assert "May I run npm test?" in page and "app.notify.bell" in page
    assert "Allow in this browser" in page
    assert "Script Editor" not in page and "in your editor" not in page


def test_linux_and_wsl_degrade_without_errors(home, monkeypatch):
    assert system.kind("Linux", "5.15.90.1-microsoft-standard-WSL2") == "wsl"
    assert system.kind("Linux", "6.8.0-generic") == "linux"
    assert system.kind("Darwin", "25.0") == "macos"
    monkeypatch.setattr(system.shutil, "which", lambda name: None)
    found = {c.name: c for c in system.checks("wsl")}
    assert found["Dictation (on-device)"].status == "off"
    assert found["Desktop notifications"].status == "off"
    assert "not on this system" in found["Read .docx (textutil)"].detail
    assert all(c.status != "error" for c in found.values())
    monkeypatch.setattr("app.dictation.platform.system", lambda: "Linux")
    status, detail = Dictation(Workspace(home)).status("mac")
    assert status == "off" and "not on this system" in detail


def test_connections_list_providers_and_mcp_first_and_fold_tools():
    rows = [
        Connection("provider:fake", "Providers", "fake", "ok", "test provider", ("lead",)),
        Connection("tool:make", "Tools", "make", "ok", "/usr/bin/make", ("worker",)),
        Connection("source:drop", "Sources", "Drop folder", "ok", "drop/"),
    ]
    html = render(render_connections(rows, False, "2026-12-07 10:00"))
    assert html.index("Providers") < html.index("MCP servers") < html.index("Tools")
    assert "No MCP servers yet" in html  # shown with no provider and no server
    assert '<details class="conn-group tools-group"' in html and "make" in html


async def test_search_finds_run_logs_and_workspace_files_with_filters(live, home):
    from app.urls import API_TASK_NEW, RUN, SEARCH
    from tests.test_acp import task_done

    r = await live.post(
        API_TASK_NEW.href(),
        json={"agent": "github", "brief": "FAKE_RUN: git status --short\nFAKE_REPLY: zebrafish ok"},
        headers=auth(home, agent="lead"),
    )
    await task_done(live, home, r.json()["task"])
    (home / "projects" / "acme").mkdir(parents=True, exist_ok=True)
    (home / "projects" / "acme" / "notes.md").write_text("The zebrafish pipeline is slow.\n")
    page = (await live.get(SEARCH.href(query={"q": "zebrafish"}))).text
    assert "Runs" in page and "Files" in page and "projects/acme/notes.md" in page
    runs = (await live.get(SEARCH.href(query={"q": "git status", "kind": "run"}))).text
    assert "· github" in runs and RUN.href(1).split("/")[1] in runs
    assert "projects/acme/notes.md" not in runs
    only = (await live.get(SEARCH.href(query={"q": "zebrafish", "kind": "file"}))).text
    assert "notes.md" in only and "· github" not in only
    # a changed file is read again; a removed one leaves the index
    (home / "projects" / "acme" / "notes.md").unlink()
    gone = (await live.get(SEARCH.href(query={"q": "zebrafish", "kind": "file"}))).text
    assert "notes.md" not in gone
    assert not await check(live, SEARCH.href(query={"q": "zebrafish"}))


def test_the_file_scan_never_walks_hidden_or_dependency_folders(home, monkeypatch):
    """A search reads the workspace's notes, not every checkout under .bench/worktrees."""
    import os

    from app.pages.search import scan_files

    for rel in (
        ".bench/worktrees/acme/1-x/README.md",
        ".bench/releases/abc/notes.md",
        "projects/acme/node_modules/pkg/README.md",
        "projects/acme/.git/description.md",
        "drop/in.md",
        "projects/acme/notes/kept.md",
    ):
        (home / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / rel).write_text("# words\n")
    walked: list[str] = []
    real = os.walk

    def spy(top):
        for folder, dirs, files in real(top):
            walked.append(os.path.relpath(folder, top))
            yield folder, dirs, files

    monkeypatch.setattr(os, "walk", spy)
    changed, gone = scan_files(home, {"old/gone.md": 1.0})
    names = [c[0] for c in changed]
    assert "projects/acme/notes/kept.md" in names and gone == ["old/gone.md"]
    assert not [n for n in names if n.startswith((".", "drop/")) or "node_modules" in n]
    assert not [w for w in walked if w.split(os.sep)[0] in (".bench", "drop")]
    assert not [w for w in walked if "node_modules" in w or ".git" in w.split(os.sep)]


async def test_the_index_takes_a_row_out_by_its_rowid(home):
    """A run or a file that is indexed again replaces its old row (no second copy), and the
    side table knows where each one is."""
    from litewriter import LiteWriter

    from app import data

    async with LiteWriter(home / ".bench" / "bench.sqlite3", schema=data.schema) as db:
        await db.write(data.index_run, 7, "lead", "", "first words")
        await db.write(data.index_run, 7, "lead", "", "second words")
        await db.write(data.index_files, [("memory/a.md", 1.0, "", "alpha")], [])
        await db.write(data.index_files, [("memory/a.md", 2.0, "", "beta")], [])
        task_id = await db.write(data.add_task, "github", "Title", "brief words")
        await db.write(data.set_task_status, task_id, "done", "result words")
        assert [h.ref for h in data.search(db, "second")] == [7]
        assert not data.search(db, "first") and not data.search(db, "alpha")
        assert [h.title for h in data.search(db, "beta")] == ["memory/a.md"]
        assert len(data.search(db, "brief", kind="task")) == 1  # one row, not two
        assert len(data.search(db, "result", kind="task")) == 1
        await db.write(data.index_files, [], ["memory/a.md"])
        assert not data.search(db, "beta")
        kinds = db.query("SELECT kind FROM search_rows ORDER BY kind", str)
        assert kinds == ["run", "task"]
