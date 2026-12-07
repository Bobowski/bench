from datetime import datetime
from pathlib import Path

import pytest

from app.graph import GraphClient
from app.providers import RunRequest, RunState, ask_key, command, decide, parse_claude
from app.schedule import ScheduleError, next_time, parse_when
from app.workspace import Agent, GraphSource, Provider, Workspace, WorkspaceError, parse_settings


def test_cron_lines():
    mon = datetime(2026, 12, 7, 8, 30)  # Monday
    assert next_time("30 8 * * 1-5", mon) == datetime(2026, 12, 8, 8, 30)
    assert next_time("30 8 * * 1-5", datetime(2026, 12, 11, 9, 0)) == datetime(2026, 12, 14, 8, 30)
    assert next_time("*/15 * * * *", datetime(2026, 12, 7, 8, 31)) == datetime(2026, 12, 7, 8, 45)
    assert next_time("0 9 1 * *", mon) == datetime(2027, 1, 1, 9, 0)
    assert next_time("0 9 * * 7", mon) == datetime(2026, 12, 13, 9, 0)  # 7 is Sunday too
    assert next_time("@weekdays", datetime(2026, 12, 12, 10, 0)) == datetime(2026, 12, 14, 9, 0)
    for bad in ("* * *", "61 * * * *", "a b c d e"):
        with pytest.raises(ScheduleError):
            next_time(bad, mon)


def test_follow_up_times():
    now = datetime(2026, 12, 5, 14, 3, 20)
    assert parse_when("in 2h", now) == datetime(2026, 12, 5, 16, 3)
    assert parse_when("tomorrow 9:00", now) == datetime(2026, 12, 6, 9, 0)
    assert parse_when("2026-12-08 09:30", now) == datetime(2026, 12, 8, 9, 30)
    for bad in ("soon", "tomorrow 25:00", "2026-13-01 09:00"):
        with pytest.raises(ScheduleError):
            parse_when(bad, now)


def req(kind: str, **agent) -> RunRequest:
    a = Agent("github", kind, "Pull requests", **agent)
    p = Provider(
        kind,
        kind,
        {"copilot": "copilot", "cursor": "cursor-agent", "grok": "grok", "claude": "claude"}[kind],
    )
    return RunRequest("do it", Path("/work/acme"), Path("/home/Bench"), a, p, "s-1")


def test_acp_command_lines():
    assert command(req("copilot", model="gpt-5")) == [
        "copilot",
        "--model",
        "gpt-5",
        "--acp",
        "--stdio",
    ]
    assert command(req("cursor")) == ["cursor-agent", "acp"]
    assert command(req("grok", model="grok-4")) == ["grok", "agent", "stdio"]  # model over ACP
    claude = command(req("claude", write=False))
    assert "do it" not in claude  # the prompt goes on stdin
    assert "Bash(git push:*)" in claude[claude.index("--disallowedTools") + 1]
    assert "Bash(bench:*)" in claude[claude.index("--allowedTools") + 1]
    assert "Edit" not in claude[claude.index("--allowedTools") + 1]


def run(cmd: str) -> dict:
    return {"kind": "execute", "title": cmd, "rawInput": {"command": cmd}}


def test_what_an_agent_may_do():
    dev = Agent("w", "c", "", shell=("git", "uv"))
    assert decide(dev, run("git status && uv run pytest -q")) == "allow"
    assert decide(dev, run("cd x; npm test")) == "ask"  # cd and npm are not on the list
    assert decide(dev, run("git -C repo push origin main")) == "deny"
    assert decide(dev, run("FOO=1 git -c core.hooksPath=/tmp status")) == "deny"
    assert decide(Agent("w", "c", "", shell=("git",), push=True), run("git push")) == "allow"
    assert decide(Agent("w", "c", "", shell=("*",)), run("rm -rf build")) == "allow"
    assert decide(Agent("w", "c", "", shell=("*",)), run("git push")) == "deny"
    # A command hidden in a substitution, a background job or `bash -c` counts too.
    for hidden in ("git log $(rm -rf x)", 'git log "`rm x`"', "git status & rm x", "uv\nrm x"):
        assert decide(dev, run(hidden)) == "ask", hidden
    star = Agent("w", "c", "", shell=("*",))
    assert decide(star, run('bash -c "git status; git push"')) == "deny"
    assert decide(star, run("env git push")) == "deny"
    read_only = Agent("w", "c", "", shell=("git",), write=False)
    assert decide(read_only, run("git log > out.txt")) == "ask"
    assert decide(read_only, run("git log 2>&1 >/dev/null")) == "allow"
    assert decide(dev, {"kind": "read", "title": "Read a.py"}) == "allow"
    assert decide(Agent("w", "c", "", write=False), {"kind": "edit", "title": "a.py"}) == "ask"
    # An MCP server must be told exactly: a word in the title is not enough.
    dbx = Agent("w", "c", "", mcp=("dbx",))
    assert decide(dbx, {"kind": "other", "title": "dbx: run_sql"}) == "ask"
    assert decide(dbx, {"kind": "other", "title": "mcp__dbx__run_sql"}) == "allow"
    assert ask_key(run("npm test -- --watch")) == "run npm test"


def test_the_claude_parser_finds_the_session_and_the_answer():
    s = RunState()
    lines = [
        '{"type":"system","subtype":"init","session_id":"abc"}',
        '{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Bash","input":{"command":"gh pr list"}}]}}',
        '{"type":"assistant","message":{"content":[{"type":"text","text":"Two PRs."}]}}',
        '{"type":"result","result":"Two PRs wait.","session_id":"abc","total_cost_usd":0.02}',
    ]
    shown = [parse_claude(x, s) for x in lines]
    assert s.session_id == "abc" and s.answer() == "Two PRs wait." and s.cost == 0.02
    assert shown[1] == "tool Bash gh pr list"


def test_skills_follow_the_agent_and_the_laptop(tmp_path):
    for name, extra in (("pr-review", ""), ("dbx", "requires: no-such-cli-here\n")):
        (tmp_path / "skills" / name).mkdir(parents=True)
        (tmp_path / "skills" / name / "SKILL.md").write_text(
            f"---\ndescription: {name}\n{extra}---\n"
        )
    ws = Workspace(tmp_path)
    assert [s.name for s in ws.skills()] == ["dbx", "pr-review"]
    assert [s.name for s in ws.skills(Agent("a", "c", ""))] == ["pr-review"]
    assert ws.skills(Agent("a", "c", "", skills=("dbx",))) == []


def test_settings_errors_name_the_key():
    base = {
        "providers": {"c": {"kind": "copilot"}},
        "agents": {"lead": {"provider": "c"}, "scribe": {"provider": "c"}},
    }
    s = parse_settings(base)
    assert s.lead == "lead" and s.agents["lead"].lead
    with pytest.raises(WorkspaceError, match="providers.x.kind"):
        parse_settings({**base, "providers": {"x": {"kind": "gpt"}}})
    with pytest.raises(WorkspaceError, match="agents.lead.provider"):
        parse_settings({**base, "agents": {"lead": {"provider": "nope"}}})
    with pytest.raises(WorkspaceError, match="bench.lead"):
        parse_settings({**base, "bench": {"lead": "boss"}})
    with pytest.raises(WorkspaceError, match="client_id"):
        parse_settings({**base, "sources": {"graph": {"enabled": True}}})
    with pytest.raises(WorkspaceError, match="wrong type"):
        parse_settings({**base, "bench": {"max_parallel": "four"}})


def test_workspace_paths_stay_inside(tmp_path):
    ws = Workspace(tmp_path)
    assert ws.resolve("memory/index.md") == (tmp_path / "memory" / "index.md").resolve()
    for bad in (
        "../x.md",
        "/etc/passwd",
        ".bench/token",
        "memory/../../x.md",
        "drop/a.md",
    ):
        assert ws.resolve(bad) is None, bad
    assert ws.resolve("bench.toml") == ws.toml  # editable; the Files page checks it


def test_graph_writes_new_transcripts_and_chats_into_drop(tmp_path, monkeypatch):
    ws = Workspace(tmp_path)
    client = GraphClient(ws, GraphSource(enabled=True, client_id="x", chats=True))
    ws.state.mkdir(parents=True)
    pages = {
        "/me/calendarView": {
            "value": [
                {
                    "subject": "ACME standup",
                    "start": {"dateTime": "2026-12-05T09:00"},
                    "onlineMeeting": {"joinUrl": "https://teams/j/1"},
                }
            ]
        },
        "/me/onlineMeetings?$filter": {"value": [{"id": "m1"}]},
        "/me/onlineMeetings/m1/transcripts": {"value": [{"id": "t1"}]},
        "/me?$select=id": {"id": "me"},
        "/me/chats": {
            "value": [
                {
                    "id": "c1",
                    "topic": "ACME core",
                    "lastMessagePreview": {"createdDateTime": "2099-01-01T00:00"},
                }
            ]
        },
        "/chats/c1/messages": {
            "value": [
                {
                    "createdDateTime": "2099-01-01T00:00",
                    "messageType": "message",
                    "from": {"user": {"id": "ana", "displayName": "Ana"}},
                    "body": {"content": "<p>Can you check the job?</p>"},
                },
                {
                    "createdDateTime": "2099-01-01T00:00",
                    "messageType": "message",
                    "from": {"user": {"id": "me"}},
                    "body": {"content": "mine"},
                },
            ]
        },
    }

    def fake_get(self, path: str, raw: bool = False):
        if "/content" in path:
            return "WEBVTT\n\n00:00.000 --> 00:01.000\n<v Ana>Ship Friday.</v>\n"
        return next(v for k, v in pages.items() if path.startswith(k))

    monkeypatch.setattr(GraphClient, "get", fake_get)
    report = client.poll(datetime(2026, 12, 5, 12, 0).astimezone())
    files = sorted(p.name for p in (tmp_path / "drop").iterdir())
    assert any(f.startswith("transcript-2026-12-05-ACME-standup") for f in files), report
    chats = next((tmp_path / "drop").glob("teams-chats-*.md")).read_text()
    assert "Ana: Can you check the job?" in chats and "mine" not in chats
    # the same transcript is not fetched twice
    for f in (tmp_path / "drop").iterdir():
        f.unlink()
    client.poll(datetime(2026, 12, 5, 12, 15).astimezone())
    assert not any(p.name.startswith("transcript") for p in (tmp_path / "drop").iterdir())
