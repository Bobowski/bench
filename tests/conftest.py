import secrets
from contextlib import asynccontextmanager

import apsw
import pytest
from litewriter import LiteWriter
from stario import Relay
from stario.testing import TestClient

from app.data import schema
from app.engine import Engine, token_digest
from app.main import bootstrap
from app.workspace import Workspace, init_workspace


@pytest.fixture(autouse=True)
def no_notifications(monkeypatch):
    """No test ever reaches the owner's desktop or phone (app/notify.py checks it too)."""
    monkeypatch.setenv("BENCH_NOTIFY", "0")


@pytest.fixture(autouse=True)
def private_store(tmp_path, monkeypatch):
    """The tests never touch the real keychain or ~/.local/state."""
    monkeypatch.setenv("BENCH_KEYRING", "0")
    monkeypatch.setenv("BENCH_STATE_ROOT", str(tmp_path / "state"))
    for name in ("BENCH_TOKEN", "BENCH_AGENT", "BENCH_TASK", "BENCH_THREAD", "BENCH_URL"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path / "state"


FAKE_TOML = """
[bench]
lead = "lead"
max_parallel = 2
max_depth = 2

[providers.fake]
kind = "fake"

[agents.lead]
provider = "fake"
description = "The one you talk to."

[agents.github]
provider = "fake"
description = "Pull requests."
shell = ["bench", "git", "gh"]

[agents.scribe]
provider = "fake"
description = "Transcripts."

[agents.acme]
provider = "fake"
description = "Owns the ACME analytics project."

[agents.acme.project]
name = "ACME analytics"
repos = []
databricks_profile = "acme"

[sources.drop]
agent = "scribe"
every = "1s"
"""


@pytest.fixture
def home(tmp_path):
    ws = tmp_path / "Bench"
    init_workspace(ws)
    (ws / "bench.toml").write_text(FAKE_TOML)
    return ws


BASE = "http://127.0.0.1:7380"


def owner_token(home) -> str:
    return Workspace(home).token()


def run_token(home, agent: str, task: int | None = None, thread: str = "") -> str:
    """A token as an agent run gets it (the engine mints one per run)."""
    token = secrets.token_urlsafe(16)
    sql(
        home,
        "INSERT INTO run_tokens (hash, run_id, agent, task_id, thread) VALUES (?, ?, ?, ?, ?)",
        token_digest(token),
        None,
        agent,
        task,
        thread,
    )
    return token


def sql(home, query: str, *params) -> list[tuple]:
    """One statement on the workspace database, with the same SQLite library as the app (two
    libraries in one process break each other's file locks)."""
    con = apsw.Connection(str(home / ".bench" / "bench.sqlite3"))
    con.set_busy_timeout(5000)
    try:
        return list(con.execute(query, params))
    finally:
        con.close()


async def sign_in(client, home) -> None:
    """What `bench open` does: a one-time key from the API, then /open sets the cookie."""
    r = await client.post("/api/open-key", headers={"Authorization": f"Bearer {owner_token(home)}"})
    assert r.status_code == 201, r.text
    r = await client.get(f"/open?key={r.json()['key']}")
    assert r.status_code == 200, r.text


@asynccontextmanager
async def make_client(home):
    async with TestClient(bootstrap, request_timeout=5, base_url=BASE) as c:
        await sign_in(c, home)
        yield c


@pytest.fixture
async def client(home, monkeypatch):
    monkeypatch.setenv("BENCH_HOME", str(home))
    monkeypatch.delenv("PROJECT_DATA_DIR", raising=False)
    monkeypatch.delenv("DATABASE_PATH", raising=False)
    monkeypatch.setenv("BENCH_ENGINE", "0")
    async with make_client(home) as c:
        yield c


@pytest.fixture
async def live(home, monkeypatch):
    """The real bootstrap with the engine on."""
    monkeypatch.setenv("BENCH_HOME", str(home))
    monkeypatch.delenv("PROJECT_DATA_DIR", raising=False)
    monkeypatch.delenv("DATABASE_PATH", raising=False)
    monkeypatch.setenv("BENCH_ENGINE", "1")
    async with make_client(home) as c:
        yield c


@pytest.fixture
async def engine(home):
    ws = Workspace(home)
    async with LiteWriter(home / ".bench" / "bench.sqlite3", schema=schema) as db:
        yield Engine(ws, db, Relay(), "http://127.0.0.1:1")
