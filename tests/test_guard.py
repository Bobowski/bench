"""The web lock: only this machine's host names, only with the `bench open` cookie."""

from stario.testing import TestClient

from app.guard import host_ok, web_key
from app.main import bootstrap
from app.urls import HOME, OPEN, SAY
from tests.conftest import BASE, signed_in


def test_only_local_host_names_pass():
    for ok in ("127.0.0.1:7380", "localhost", "[::1]:7380", "bench.localhost:7380"):
        assert host_ok(ok), ok
    for bad in ("evil.example", "evil.example:7380", "127.0.0.1.evil.example", "", "10.0.0.2"):
        assert not host_ok(bad), bad


async def test_a_foreign_host_gets_nothing(client):
    r = await client.get(HOME.href(), headers={"host": "evil.example"})
    assert r.status_code == 421 and "log" not in r.text.lower()
    r = await client.post(
        SAY.href(),
        json={"text": "hi", "thread": "chat"},
        headers={"host": "evil.example", "origin": "http://evil.example"},
    )
    assert r.status_code == 421


async def test_pages_need_the_web_key(home, monkeypatch):
    monkeypatch.setenv("BENCH_HOME", str(home))
    monkeypatch.delenv("PROJECT_DATA_DIR", raising=False)
    monkeypatch.delenv("DATABASE_PATH", raising=False)
    monkeypatch.setenv("BENCH_ENGINE", "0")
    async with TestClient(bootstrap, request_timeout=5, base_url=BASE) as bare:
        r = await bare.get(HOME.href())
        assert r.status_code == 401 and "bench open" in r.text
        # A post with no Origin (curl, another local user) is refused too.
        r = await bare.post(SAY.href(), json={"text": "hi", "thread": "chat"})
        assert r.status_code == 401
        assert (await bare.get(OPEN.href(query={"key": "wrong"}))).status_code == 401
        key = signed_in(home)
        r = await bare.get(OPEN.href(query={"key": next(iter(key.values()))}))
        # It sets the cookie and lands on the log.
        assert r.status_code == 200 and "bench_key" in bare.cookies
        assert (await bare.get(HOME.href())).status_code == 200
        # The API keeps its token and needs no cookie.
        bare.cookies.clear()
        assert (await bare.get("/api/status")).status_code == 401
    assert web_key("a") != web_key("b")
