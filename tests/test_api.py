from litewriter import LiteWriter

from app import data
from app.urls import (
    API_ANSWER,
    API_ASK,
    API_EVENT_NEW,
    API_SAY,
    API_STATUS,
    API_TASK,
    API_TASK_NEW,
    API_TIMER_NEW,
    CHAT,
    HOME,
    MEMORY,
    SCHEDULE,
    SETUP,
    TASK,
)
from tests.conftest import owner_token, run_token
from tests.test_pages import check


def auth(home, agent: str = "", task: int | None = None, thread: str = "") -> dict[str, str]:
    """Your owner token, or (with `agent`) the run token of that agent's run on `task`."""
    if agent:
        return {"Authorization": f"Bearer {run_token(home, agent, task, thread)}"}
    headers = {"Authorization": f"Bearer {owner_token(home)}"}
    if task is not None:
        headers["X-Bench-Task"] = str(task)
    return headers


async def test_the_settings_page_shows_connections(client, home):
    r = await client.get(SETUP.href())
    assert "Connections" in r.text and "Settings" in r.text
    r = await client.get("/api/connections", headers=auth(home))
    assert r.status_code == 200 and "connections" in r.json()


async def test_the_api_refuses_a_call_without_the_token(client):
    assert (await client.get(API_STATUS.href())).status_code == 401
    r = await client.get(API_STATUS.href(), headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401


async def test_a_message_reaches_the_chat_and_the_lead_inbox(client, home):
    r = await client.post(
        API_SAY.href(), json={"text": "What is open on acme?"}, headers=auth(home)
    )
    assert r.status_code == 201
    assert "What is open on acme?" in (await client.get(CHAT.href())).text
    # A script's event for another agent lands in that agent's own chat.
    r = await client.post(
        API_EVENT_NEW.href(), json={"agent": "github", "body": "CI failed"}, headers=auth(home)
    )
    assert r.status_code == 201
    async with LiteWriter(home / ".bench" / "bench.sqlite3", schema=data.schema) as db:
        assert data.pending_threads(db) == [("lead", "chat"), ("github", "dm:github")]


async def test_project_work_goes_through_its_agent(client, home):
    # The lead hands ACME work to the agent `acme`; that agent hands a review to github.
    r = await client.post(
        API_TASK_NEW.href(),
        json={"agent": "acme", "brief": "Get PR 42 reviewed"},
        headers=auth(home, agent="lead"),
    )
    acme_task = r.json()["task"]
    r = await client.post(
        API_TASK_NEW.href(),
        json={"agent": "github", "brief": "Review PR 42 in the acme repo"},
        headers=auth(home, agent="acme", task=acme_task),
    )
    assert r.status_code == 201
    task_id = r.json()["task"]
    task = (await client.get(API_TASK.href(task_id), headers=auth(home))).json()["task"]
    assert task["requested_by"] == "acme"
    assert task["project"] == "acme"  # the project agent's project goes with its subtasks
    assert task["status"] == "queued"
    page = await client.get(TASK.href(task_id))
    assert "Review PR 42" in page.text
    assert not await check(client, TASK.href(task_id))


async def test_task_rules_unknown_agent_self_delegation_and_depth(client, home):
    r = await client.post(
        API_TASK_NEW.href(), json={"agent": "nobody", "brief": "x"}, headers=auth(home)
    )
    assert r.status_code == 400 and "no agent" in r.json()["error"]
    r = await client.post(
        API_TASK_NEW.href(),
        json={"agent": "github", "brief": "x"},
        headers=auth(home, agent="github"),
    )
    assert r.status_code == 400
    # lead -> github (#1) -> scribe (#2) -> github (#3) passes max_depth = 2 at the third level
    first = (
        await client.post(
            API_TASK_NEW.href(),
            json={"agent": "github", "brief": "a"},
            headers=auth(home, agent="lead"),
        )
    ).json()["task"]
    second = (
        await client.post(
            API_TASK_NEW.href(),
            json={"agent": "scribe", "brief": "b"},
            headers=auth(home, agent="github", task=first),
        )
    ).json()["task"]
    r = await client.post(
        API_TASK_NEW.href(),
        json={"agent": "github", "brief": "c"},
        headers=auth(home, agent="scribe", task=second),
    )
    assert r.status_code == 409


async def test_a_question_waits_for_the_answer_and_wakes_the_agent(client, home):
    task_id = (
        await client.post(
            API_TASK_NEW.href(),
            json={"agent": "github", "brief": "Merge PR 7"},
            headers=auth(home, agent="lead"),
        )
    ).json()["task"]
    r = await client.post(
        API_ASK.href(),
        json={"question": "Merge PR 7 into main?", "options": ["yes", "no"]},
        headers=auth(home, agent="github", task=task_id),
    )
    assert r.status_code == 201
    approval = r.json()["approval"]
    detail = (await client.get(API_TASK.href(task_id), headers=auth(home))).json()
    assert detail["task"]["status"] == "waiting"
    assert "Merge PR 7 into main?" in (await client.get(HOME.href())).text
    assert (
        await client.post(API_ANSWER.href(approval), json={"answer": "yes"}, headers=auth(home))
    ).status_code == 200
    detail = (await client.get(API_TASK.href(task_id), headers=auth(home))).json()
    assert detail["task"]["status"] == "queued"
    assert detail["approvals"] == []
    again = await client.post(API_ANSWER.href(approval), json={"answer": "no"}, headers=auth(home))
    assert again.status_code == 404


async def test_a_timer_needs_a_cron_line_or_a_time(client, home):
    r = await client.post(
        API_TIMER_NEW.href(), json={"prompt": "brief", "cron": "30 8 * * 1-5"}, headers=auth(home)
    )
    assert r.status_code == 201 and r.json()["next_due"].endswith("08:30")
    r = await client.post(
        API_TIMER_NEW.href(), json={"prompt": "brief", "cron": "every day"}, headers=auth(home)
    )
    assert r.status_code == 400
    r = await client.post(API_TIMER_NEW.href(), json={"prompt": "brief"}, headers=auth(home))
    assert r.status_code == 400
    assert "08:30" in (await client.get(SCHEDULE.href())).text


async def test_the_memory_page_edits_only_workspace_markdown(client, home):
    r = await client.post(
        MEMORY.href(),
        json={"path": "memory/notes/acme.md", "content": "# ACME\n\nUses Unity Catalog."},
    )
    assert (home / "memory" / "notes" / "acme.md").read_text().startswith("# ACME")
    assert (
        "Unity Catalog"
        in (await client.get(MEMORY.href(query={"path": "memory/notes/acme.md"}))).text
    )
    for bad in ("../outside.md", ".bench/token", "memory/x.py"):
        r = await client.post(MEMORY.href(), json={"path": bad, "content": "x"})
        assert "Only .md files" in r.text, bad
    assert not (home.parent / "outside.md").exists()
    # bench.toml is editable, but a broken one is never saved
    before = (home / "bench.toml").read_text()
    r = await client.post(MEMORY.href(), json={"path": "bench.toml", "content": "[bench\nlead ="})
    assert "Not saved" in r.text and (home / "bench.toml").read_text() == before


async def test_secrets_reach_only_their_agents_and_never_show(client, home):
    from app import vault
    from app.engine import Engine
    from app.providers import RunRequest
    from app.urls import SECRET_DELETE, SECRET_PUT
    from app.workspace import Workspace

    r = await client.post(
        SECRET_PUT.href(), json={"s_name": "gh_token", "s_value": "ghp-1", "s_agents": "github"}
    )
    assert r.status_code == 200
    vault.put(Workspace(home), "DBX_TOKEN", "dbx-2")
    # Not in the workspace: in the private store (a 0600 file here; the keychain is off).
    assert not (home / ".bench" / "secrets.json").exists()
    path = Workspace(home).keys.folder / "secrets"
    assert path.stat().st_mode & 0o777 == 0o600 and "dbx-2" in path.read_text()
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert home not in path.parents
    page = (await client.get(SETUP.href(query={"tab": "secrets"}))).text
    assert "GH_TOKEN" in page and "used by github" in page and "ghp-1" not in page
    ws = Workspace(home)
    s = ws.settings()

    def env(agent: str) -> dict[str, str]:
        a = s.agents[agent]
        req = RunRequest("x", home, home, a, s.providers[a.provider], thread="chat")
        return Engine._env(Engine(ws, None, None, ""), req, 1, None, ())  # type: ignore[arg-type]

    assert env("github")["GH_TOKEN"] == "ghp-1" and env("github")["DBX_TOKEN"] == "dbx-2"
    assert "GH_TOKEN" not in env("lead") and env("lead")["DBX_TOKEN"] == "dbx-2"
    await client.post(SECRET_DELETE.href("GH_TOKEN"))
    assert [x.name for x in vault.load(ws)] == ["DBX_TOKEN"]
