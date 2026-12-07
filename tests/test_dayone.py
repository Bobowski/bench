"""Day one: guided setup, forms that write bench.toml safely, friendly failures."""

import os
import subprocess
import sys

import pytest

from app import configure, data, tomledit
from app.urls import ADDON_ADD, AGENT_ADD, SETUP, TALK_RETRY
from app.workspace import Workspace, WorkspaceError, init_workspace, parse_settings
from tests.test_pages import check

TOML = """# my settings
[bench]
lead = "lead"   # the one I talk to

[providers.copilot]
kind = "copilot"
command = "copilot"   # AWS here!

[agents.lead]
provider = "copilot"
description = "x"

[agents.scribe]
provider = "copilot"
"""


def test_edits_keep_comments_and_refuse_bad_settings():
    text = tomledit.set_key(TOML, "providers.copilot", "command", "~/.copilot-bin/bin/copilot")
    assert (
        'command = "~/.copilot-bin/bin/copilot"   # AWS here!' in text and "# my settings" in text
    )
    text = tomledit.add_table(text, "agents.acme", {"description": "Owns ACME"})
    text = tomledit.add_table(text, "agents.acme.project", {"name": "ACME", "repos": []})
    import tomllib

    assert parse_settings(tomllib.loads(text)).projects["acme"].name == "ACME"
    with pytest.raises(WorkspaceError):
        tomledit.add_table(text, "agents.acme.project", {})
    with pytest.raises(WorkspaceError, match="a project is an agent"):
        tomledit.check(tomledit.add_table(text, "projects.globex", {"name": "Globex"}))
    with pytest.raises(WorkspaceError):
        tomledit.check(tomledit.set_key(text, "agents.lead", "provider", "nobody"))


def test_the_template_is_small_and_add_ons_add_a_team(tmp_path):
    home = tmp_path / "Bench"
    init_workspace(home)
    ws = Workspace(home)
    agents = ws.settings().agents
    assert {n for n, a in agents.items() if not a.worker} == {
        "lead",
        "github",
        "researcher",
        "scribe",
    }
    assert agents["worker"].worker and agents["worker"].provider == "copilot"  # built in
    added = configure.add_addon(ws, "engineering-head", "copilot")
    assert added == ["engineering-head"]  # it starts workers: no engineer agent to keep
    assert "fanout --batch" in (home / "agents" / "engineering-head.md").read_text()
    repo = tmp_path / "repo"
    repo.mkdir()
    configure.add_project(ws, "acme", "ACME analytics", [str(repo)])
    settings = ws.settings()
    assert settings.projects["acme"].repos[0] == repo
    assert settings.project_of("acme") == "acme" and settings.project_of("lead") == ""
    role = (home / "agents" / "acme.md").read_text()
    assert "ACME analytics" in role and "--person" in role and "new worker" in role
    assert (home / "projects" / "acme" / "decisions.md").exists()
    assert str(repo) in (home / "projects" / "acme" / "PROJECT.md").read_text()
    with pytest.raises(WorkspaceError):
        configure.add_project(ws, "Bad Name", "", [])
    with pytest.raises(WorkspaceError, match="already an agent"):
        configure.add_project(ws, "scribe", "", [])
    configure.set_provider_command(ws, "copilot", "~/.copilot-bin/bin/copilot")
    assert ws.settings().providers["copilot"].command == "~/.copilot-bin/bin/copilot"


async def test_the_start_tab_and_the_forms(client, home):
    page = (await client.get(SETUP.href())).text
    assert "Say hello" in page or "Your agent CLI works" in page
    for tab in ("start", "agents"):
        assert not await check(client, SETUP.href(query={"tab": tab})), tab
    await client.post(AGENT_ADD.href(), json={"a_name": "globex", "a_title": "Globex"})
    toml = (home / "bench.toml").read_text()
    assert "[agents.globex]" in toml and "[agents.globex.project]" in toml
    await client.post(AGENT_ADD.href(), json={"a_name": "reviewer", "a_folder": False})
    toml = (home / "bench.toml").read_text()
    assert "[agents.reviewer]" in toml and "[agents.reviewer.project]" not in toml
    await client.post(ADDON_ADD.href("databricks"), json={})
    assert "[agents.databricks]" in (home / "bench.toml").read_text()


async def test_a_failed_chat_says_why_and_retries(client, home):
    from litewriter import LiteWriter

    async with LiteWriter(home / ".bench" / "bench.sqlite3", schema=data.schema) as db:
        await db.write(data.post, "chat", "status?", [])
        await db.write(
            data.add_message,
            "chat",
            "system",
            "failed: The CLI is not signed in.\n\nraw 401",
            "lead",
        )
    page = (await client.get("/chat")).text
    assert "could not answer" in page and "Retry" in page and "not signed in" in page
    await client.post(TALK_RETRY.href(), json={"thread": "chat", "agent": "lead"})
    async with LiteWriter(home / ".bench" / "bench.sqlite3", schema=data.schema) as db:
        assert data.pending_threads(db) == [("lead", "chat")]


def test_doctor_runs_without_the_server(home):
    env = {**os.environ, "BENCH_HOME": str(home)}
    out = subprocess.run(
        [sys.executable, "-m", "app.cli", "doctor"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert "Providers" in out.stdout and "fake" in out.stdout, out.stderr


def test_setup_gives_every_agent_the_cli_it_found(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    grok = bin_dir / "grok"
    grok.write_text("#!/bin/sh\necho grok 1.0\n")
    grok.chmod(0o755)
    home = tmp_path / "Bench"
    env = {
        "PATH": str(bin_dir),
        "HOME": str(tmp_path),
        "BENCH_HOME": str(home),
        "BENCH_KEYRING": "0",
    }
    out = subprocess.run(
        [sys.executable, "-m", "app.cli", "setup"],
        input="1\nn\n\n",
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    agents = Workspace(home).settings().agents.values()
    assert {a.provider for a in agents} == {"grok"}  # the built-in worker too
