"""Pass 3: budgets, timer catch-up, the background service, backup and restore, cleanup, a full
disk, installers that ask first, and `bench doctor --live`."""

import io
import os
import plistlib
import stat
import sys
import tarfile
import time
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from stario import Relay

from app import backup, budget, cli, data, housekeeping, service
from app.connectors import Connections
from app.engine import missed
from app.urls import ANSWER, API_APPROVALS, API_SAY, SETUP
from app.workspace import Workspace
from tests.conftest import FAKE_TOML, sql
from tests.test_api import auth
from tests.test_engine import until


def _db(home):
    from litewriter import LiteWriter

    return LiteWriter(home / ".bench" / "bench.sqlite3", schema=data.schema)


# Budgets -------------------------------------------------------------------------------


def test_limits_read_from_bench_and_each_agent(home):
    toml = FAKE_TOML.replace("max_depth = 2", "max_depth = 2\ndaily_runs = 50\ndaily_cost = 5")
    toml = toml.replace(
        'shell = ["bench", "git", "gh"]', 'shell = ["bench", "git", "gh"]\ndaily_runs = 2'
    )
    (home / "bench.toml").write_text(toml)
    s = Workspace(home).settings()
    assert s.daily == budget.Limit(50, 5.0, 0)
    assert s.agents["github"].daily.runs == 2 and not s.agents["lead"].daily.any
    assert budget.over(budget.Usage(2, 0, 0), s.agents["github"].daily) == "2 runs today (limit 2)"
    assert budget.over(budget.Usage(2, 0, 0), s.agents["github"].daily, extra=1) == ""
    assert "$5.10" in budget.over(budget.Usage(1, 5.1, 0), s.daily)


async def test_a_limit_pauses_new_runs_until_you_raise_it(live, home):
    (home / "bench.toml").write_text(
        FAKE_TOML.replace("[agents.lead]\n", "[agents.lead]\ndaily_runs = 1\n", 1)
    )
    await live.post(API_SAY.href(), json={"text": "FAKE_REPLY: one"}, headers=auth(home))

    async def ran():
        return sql(home, "SELECT count(*) FROM runs WHERE status = 'ok'")[0][0] == 1

    await until(ran)
    await live.post(API_SAY.href(), json={"text": "FAKE_REPLY: two"}, headers=auth(home))

    async def card():
        rows = (await live.get(API_APPROVALS.href(), headers=auth(home))).json()["approvals"]
        return [a for a in rows if a["kind"] == "budget"]

    found = (await until(card))[0]
    assert "reached the daily limit: 1 runs today (limit 1)" in found["question"]
    assert found["options"] == '["Raise for today","Keep paused"]'
    assert sql(home, "SELECT count(*) FROM runs")[0][0] == 1  # the second message waits
    page = (await live.get(SETUP.href(query={"tab": "agents"}))).text
    assert "Today: 1 run" in page and "limit 1 runs" in page and "Paused" in page
    await live.post(ANSWER.href(found["id"]), json={"answer": "Raise for today"})

    async def second():
        return sql(home, "SELECT count(*) FROM runs WHERE status = 'ok'")[0][0] == 2

    await until(second, 15)
    rows = sql(home, "SELECT kind, target FROM audit WHERE kind = 'budget'")
    assert rows == [("budget", "lead: raised for today")]


async def test_keep_paused_asks_no_more_today(home):
    async with _db(home) as db:
        await db.write(budget.answer, "github", "Keep paused")
        assert budget.paused(db, budget.today(), "github")
        assert budget.raises(db, budget.today(), "github") == 0


# Timer catch-up -------------------------------------------------------------------------


def test_a_missed_timer_fires_once_and_says_so():
    now = datetime(2026, 12, 7, 9, 0)
    assert missed("*/30 * * * *", "2026-12-07T08:59", now) == ""
    note = missed("*/30 * * * *", "2026-12-07T06:00", now)
    assert "due at 2026-12-07 06:00" in note and "7 times were missed" in note
    assert "times were missed" not in missed("", "2026-12-06T09:00", now)


async def test_the_scheduler_catches_up_once_after_sleep(engine):
    await engine.db.write(data.add_timer, "lead", "Check CI", "0 * * * *", "2026-12-07T05:00")
    assert await engine.fire_due(datetime(2026, 12, 7, 9, 10)) == 1
    events = engine.db.query("SELECT body FROM events", str)
    assert len(events) == 1 and "This run is late" in events[0] and "5 times" in events[0]
    (timer,) = data.list_timers(engine.db)
    assert timer.next_due == "2026-12-07T10:00"  # the next slot, not the missed ones
    assert await engine.fire_due(datetime(2026, 12, 7, 9, 20)) == 0


# The background service ---------------------------------------------------------------


def _service(tmp_path: Path, kind: str) -> service.Service:
    return service.Service(
        tmp_path / "Bench", "7380", tmp_path / "user", kind, ("/opt/bin/bench",), "/usr/bin:/bin"
    )


def test_the_launchd_agent_runs_serve_and_logs_to_the_state_dir(tmp_path):
    s = _service(tmp_path, "macos")
    plist = plistlib.loads(s.content().encode())
    assert plist["ProgramArguments"] == ["/opt/bin/bench", "serve", "--no-open", "--port", "7380"]
    assert plist["EnvironmentVariables"]["BENCH_HOME"] == str(tmp_path / "Bench")
    assert plist["StandardOutPath"] == str(tmp_path / "Bench" / ".bench" / "logs" / "service.log")
    assert plist["RunAtLoad"] is True and plist["Label"] == s.label
    assert s.file == tmp_path / "user" / "Library" / "LaunchAgents" / f"{s.label}.plist"
    assert s.commands("install")[0][:2] == ["launchctl", "bootstrap"]


def test_the_systemd_unit_and_install_without_touching_the_system(tmp_path):
    s = _service(tmp_path, "linux")
    unit = s.content()
    assert "ExecStart=/opt/bin/bench serve --no-open --port 7380" in unit
    assert f'Environment="BENCH_HOME={tmp_path / "Bench"}"' in unit
    assert "Restart=on-failure" in unit and "WantedBy=default.target" in unit
    assert f"StandardOutput=append:{s.log}" in unit
    ran: list[list[str]] = []

    def fake(argv: list[str]) -> tuple[int, str]:
        ran.append(argv)
        return 0, "active"

    lines = service.install(s, fake)
    assert s.file.read_text() == unit and lines[0] == f"wrote {s.file}"
    assert ran == [
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", "--now", s.unit],
    ]
    assert service.status(s, fake)[0] is True
    service.uninstall(s, fake)
    assert not s.file.exists()


# Backup and cleanup -------------------------------------------------------------------


async def test_a_backup_has_the_workspace_and_database_but_no_worktrees_or_secrets(home, tmp_path):
    async with _db(home) as db:
        await db.write(data.add_task, "github", "Keep me", "brief")
    (home / ".bench" / "worktrees" / "acme" / "1-x").mkdir(parents=True)
    (home / ".bench" / "worktrees" / "acme" / "1-x" / "code.py").write_text("x")
    (home / ".bench" / "secrets.json").write_text("{}")
    (home / "memory" / "notes" / "a.md").write_text("# A\n")
    (tmp_path / "out").mkdir()
    path, count = backup.backup(home, tmp_path / "out")
    assert path.parent == tmp_path / "out" and path.name.endswith(".tar.gz") and count > 3
    names = tarfile.open(path).getnames()
    assert "Bench/bench.toml" in names and "Bench/memory/notes/a.md" in names
    assert "Bench/.bench/bench.sqlite3" in names
    assert not any("worktrees" in n or "secrets.json" in n or n.endswith("-wal") for n in names)
    target = tmp_path / "restored"
    assert backup.restore(path, target) == count
    rows = sql(target, "SELECT title FROM tasks")
    assert rows == [("Keep me",)]
    import pytest

    with pytest.raises(backup.BackupError, match="not empty"):
        backup.restore(path, target)
    with pytest.raises(backup.BackupError, match="outside the workspace"):
        backup.backup(home, home / "inside.tar.gz")


def test_bench_backup_from_the_cli(home, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "ENV", cli.CliConfig(bench_home=str(home)))
    out = io.StringIO()
    with redirect_stdout(out):
        assert cli.main(["backup", str(tmp_path / "b.tar.gz")]) == 0
    assert (tmp_path / "b.tar.gz").is_file() and "Sign-ins and secrets" in out.getvalue()
    assert sql(home, "SELECT kind FROM audit") == [("backup",)]


def test_old_run_files_go_and_big_logs_rotate(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    old, new = runs / "1.jsonl", runs / "2.jsonl"
    old.write_text("x")
    new.write_text("y")
    os.utime(old, (time.time() - 40 * 86400,) * 2)
    assert housekeeping.prune_runs(runs, 30 * 86400) == 1
    assert not old.exists() and new.exists()
    log = tmp_path / "server.log"
    log.write_bytes(b"a" * 100)
    assert housekeeping.rotate(log, max_bytes=50)
    assert log.stat().st_size == 0 and (tmp_path / "server.log.1").stat().st_size == 100
    assert not housekeeping.rotate(log, max_bytes=50)


def test_keep_runs_reads_a_duration(home):
    (home / "bench.toml").write_text(
        FAKE_TOML.replace("max_depth = 2", 'max_depth = 2\nkeep_runs = "7d"')
    )
    assert Workspace(home).settings().keep_runs == 7 * 86400


async def test_a_full_disk_pauses_runs_with_a_card(live, home, monkeypatch):
    monkeypatch.setattr(housekeeping, "free_bytes", lambda path: 10 * 1024 * 1024)
    await live.post(API_SAY.href(), json={"text": "FAKE_REPLY: hi"}, headers=auth(home))

    async def card():
        rows = (await live.get(API_APPROVALS.href(), headers=auth(home))).json()["approvals"]
        return [a for a in rows if a["kind"] == "disk"]

    found = (await until(card))[0]
    assert "The disk is almost full: 10 MB free" in found["question"]
    assert sql(home, "SELECT count(*) FROM runs")[0][0] == 0
    monkeypatch.setattr(housekeeping, "free_bytes", lambda path: 1 << 40)

    async def ran():
        return sql(home, "SELECT count(*) FROM runs WHERE status = 'ok'")[0][0] == 1

    await until(ran, 15)
    assert not await card()  # the card went when the space came back


# Installers and live checks -------------------------------------------------------------


def test_bench_connect_shows_the_installer_and_asks(home, monkeypatch):
    from app import catalog
    from app.catalog import Known

    monkeypatch.setattr(cli, "ENV", cli.CliConfig(bench_home=str(home)))
    monkeypatch.setitem(
        catalog.CATALOG,
        "grok",
        Known("grok", "Grok Build", "no-such-grok", "echo would-install", ("login",)),
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO("n\n"))
    out = io.StringIO()
    with redirect_stdout(out):
        assert cli.main(["connect", "grok"]) == 1
    assert "echo would-install" in out.getvalue() and "Run it?" in out.getvalue()


async def test_doctor_live_records_the_acp_transcript(home, tmp_path):
    wrapper = tmp_path / "grok"
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m app.fake_agent "$@"\n')
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
    (home / "bench.toml").write_text(
        FAKE_TOML.replace(
            "[agents.lead]",
            f'[providers.grok]\nkind = "grok"\ncommand = "{wrapper}"\n\n[agents.lead]',
        )
    )
    ws = Workspace(home)
    path = tmp_path / "live.jsonl"
    status, detail = await Connections(ws, Relay(), auto_smoke=False).smoke("grok", path)
    assert status == "ok", detail
    text = path.read_text()
    assert '"way":"out"' in text and '"way":"in"' in text
    assert "initialize" in text and "session/prompt" in text


# The second review pass: the service's environment, backups into a folder, private state ----


def test_the_service_keeps_the_proxy_and_does_not_loop(tmp_path, home, monkeypatch, capsys):
    s = service.Service(
        tmp_path / "Bench",
        "7380",
        tmp_path / "user",
        "macos",
        ("/opt/bin/bench",),
        "/usr/bin:/bin",
        (("HTTPS_PROXY", "http://u:50%25@proxy:8080"), ("BENCH_STATE_ROOT", "/x/state")),
    )
    plist = plistlib.loads(s.content().encode())
    env = plist["EnvironmentVariables"]
    assert env["HTTPS_PROXY"] == "http://u:50%25@proxy:8080" and env["BENCH_SERVICE"] == "1"
    assert env["BENCH_STATE_ROOT"] == "/x/state" and plist["ThrottleInterval"] == 60
    unit = replace(s, os_kind="linux").content()
    assert 'Environment="HTTPS_PROXY=http://u:50%%25@proxy:8080"' in unit  # % is escaped
    service.install(s, lambda argv: (0, ""))
    assert stat.S_IMODE(s.file.stat().st_mode) == 0o600  # a proxy URL may hold a password
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy:1")
    assert ("HTTPS_PROXY", "http://proxy:1") in service.Service.here(home, "7380").keep_env
    # Under the service, a workspace that another Bench holds is a clean exit, not a loop.
    from app import lock

    held = lock.take(home / ".bench", "7380")
    try:
        monkeypatch.setattr(cli, "ENV", cli.CliConfig(bench_home=str(home), bench_service="1"))
        assert cli.main(["serve", "--no-open", "--port", "7399"]) == 0
        assert "already runs" in capsys.readouterr().out
        monkeypatch.setattr(cli, "ENV", cli.CliConfig(bench_home=str(home)))
        assert cli.main(["serve", "--no-open", "--port", "7399"]) != 0
    finally:
        lock.release(held)


def test_a_backup_path_without_an_archive_name_is_a_folder(home, tmp_path):
    path, _ = backup.backup(home, tmp_path / "usb" / "backups")  # not there yet
    assert path.parent == tmp_path / "usb" / "backups" and path.name.endswith(".tar.gz")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    named, _ = backup.backup(home, tmp_path / "mine.tar.gz")
    assert named == (tmp_path / "mine.tar.gz").resolve()


def test_the_state_folder_is_yours_alone(home):
    from app.workspace import private_state

    state = home / ".bench"
    (state / "logs").mkdir(parents=True, exist_ok=True)
    for name in ("bench.sqlite3", "bench.sqlite3-wal", "logs/server.log"):
        (state / name).touch()
        (state / name).chmod(0o644)
    state.chmod(0o755)
    private_state(state)
    assert stat.S_IMODE(state.stat().st_mode) == 0o700
    for name in ("bench.sqlite3", "bench.sqlite3-wal", "logs/server.log"):
        assert stat.S_IMODE((state / name).stat().st_mode) == 0o600, name
