import pytest
from litewriter import LiteWriter
from stario import Relay
from stario.testing import TestClient

from app.data import schema
from app.engine import Engine
from app.guard import COOKIE, web_key
from app.main import bootstrap
from app.workspace import Workspace, init_workspace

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


def signed_in(home) -> dict[str, str]:
    """The web key cookie that `bench open` sets."""
    return {COOKIE: web_key((home / ".bench" / "token").read_text().strip())}


def make_client(home):
    return TestClient(bootstrap, request_timeout=5, base_url=BASE, cookies=signed_in(home))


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
