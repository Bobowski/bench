"""The web lock: only this machine's host names, only with the `bench open` cookie."""

from stario.testing import TestClient

from app.guard import cookie_name, host_ok
from app.main import bootstrap
from app.urls import HOME, OPEN, SAY
from tests.conftest import BASE, owner_token, sql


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


async def test_pages_need_a_session_from_a_one_time_key(home, monkeypatch):
    monkeypatch.setenv("BENCH_HOME", str(home))
    monkeypatch.delenv("PROJECT_DATA_DIR", raising=False)
    monkeypatch.delenv("DATABASE_PATH", raising=False)
    monkeypatch.setenv("BENCH_ENGINE", "0")
    monkeypatch.setenv("STARIO_PORT", "7380")
    owner = {"Authorization": f"Bearer {owner_token(home)}"}
    async with TestClient(bootstrap, request_timeout=5, base_url=BASE) as bare:
        r = await bare.get(HOME.href())
        assert r.status_code == 401 and "bench open" in r.text
        # A post with no Origin (curl, another local user) is refused too.
        r = await bare.post(SAY.href(), json={"text": "hi", "thread": "chat"})
        assert r.status_code == 401
        assert (await bare.get(OPEN.href(query={"key": "wrong"}))).status_code == 401
        # Only the owner token mints a key: no key without it.
        assert (await bare.post("/api/open-key")).status_code == 401
        key = (await bare.post("/api/open-key", headers=owner)).json()["key"]
        r = await bare.get(OPEN.href(query={"key": key}))
        # It sets the session cookie (this port's name) and lands on the log.
        name = cookie_name(7380)
        assert r.status_code == 200 and name in bare.cookies
        assert "bench_key" not in bare.cookies
        sid = bare.cookies[name]
        assert sid != key and len(sid) >= 40
        assert (await bare.get(HOME.href())).status_code == 200
        # The key works once.
        bare.cookies.clear()
        assert (await bare.get(OPEN.href(query={"key": key}))).status_code == 401
        assert (await bare.get(HOME.href())).status_code == 401
        # The session id is random and server-side: a made-up one opens nothing.
        bare.cookies[name] = "x" * 43
        assert (await bare.get(HOME.href())).status_code == 401
        # A session for another port does not open this one.
        bare.cookies.clear()
        bare.cookies[cookie_name(7381)] = sid
        assert (await bare.get(HOME.href())).status_code == 401
        bare.cookies.clear()
        bare.cookies[name] = sid
        assert (await bare.get(HOME.href())).status_code == 200
        # The API keeps its token and needs no cookie.
        bare.cookies.clear()
        assert (await bare.get("/api/status")).status_code == 401


async def test_the_session_cookie_is_strict_and_slides(home, monkeypatch):
    monkeypatch.setenv("BENCH_HOME", str(home))
    monkeypatch.setenv("BENCH_ENGINE", "0")
    monkeypatch.setenv("STARIO_PORT", "7380")
    owner = {"Authorization": f"Bearer {owner_token(home)}"}
    async with TestClient(bootstrap, request_timeout=5, base_url=BASE) as bare:
        key = (await bare.post("/api/open-key", headers=owner)).json()["key"]
        r = await bare.get(OPEN.href(query={"key": key}), follow_redirects=False)
        cookie = r.headers.get("set-cookie", "")
        assert "HttpOnly" in cookie and "samesite=strict" in cookie.lower()
        assert f"Max-Age={30 * 86400}" in cookie
        left_sql = "SELECT julianday(expires) - julianday('now') FROM web_sessions"
        assert 29.9 < sql(home, left_sql)[0][0] <= 30
        # Used ten days later: it lasts 30 days from then.
        sql(home, "UPDATE web_sessions SET expires = datetime('now', '+20 days')")
        assert (await bare.get(HOME.href())).status_code == 200
        assert sql(home, left_sql)[0][0] > 29.9
        # A key no longer works after two minutes.
        key = (await bare.post("/api/open-key", headers=owner)).json()["key"]
        sql(home, "UPDATE open_keys SET expires = datetime('now', '-1 second')")
        bare.cookies.clear()
        assert (await bare.get(OPEN.href(query={"key": key}))).status_code == 401
