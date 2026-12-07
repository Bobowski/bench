<!-- BEGIN stario-create -->
# Stario app guide

A Stario app is Python 3.14: the server renders `h.*` tags, Datastar (`data.*`, `at.*`) sends
commands and keeps pages live over SSE, litewriter keeps SQLite (stario 5.9, litewriter 0.3).
The names are here or in a skill: never read `site-packages`.

## The loop

1. Start in one command with the kits the task needs (a kit replaces only files still equal to
   the scaffold): `uvx stario-create@latest new app --db && cd app && uvx stario-create@latest add auth --password`.
   Kits: `add auth --password` (email and password), `add auth` (Google, GitHub), `add tailwind`
   (DaisyUI, no Node). `new` prints the files you change: do not open them.
2. Read the spec and tests, many files per command.
3. Write `app/urls.py` (every route), `app/data.py` (tables, rows, SQL), `app/layout.py`
   (shared markup), `app/pages/<area>.py` (a module per area), then `app/main.py` (one
   register line per page class). Import what a file uses; do not tidy imports or unused names
   by hand: `check` sorts and drops them.
4. `uvx stario-create@latest check` (lint, types, tests): each problem names its fix. Repeat
   until `check: ok`.
5. See a page with no server: `uvx stario-create@latest request GET /bookmarks`. Each call starts
   on an empty database, so chain steps: `request POST /signup -d email=a@b.co -d password=12345678
   -d username=a GET /bookmarks` (`-d` a form field, `-j JSON` a Datastar action, `-s JSON` signals
   on a GET).
6. An acceptance suite (`npm test`): run it in the foreground with the Bash tool's timeout
   (600000), never in the background. When it passes, stop: no screenshots, no own tests. No
   suite: write TestClient tests (skill `stario-tests`).

Shell: macOS has no `timeout`; `sed -i ''`. Stop a server of an earlier call by its port:
`lsof -ti tcp:8000 | xargs kill`, never `pkill -f` (it stops other apps). The app listens on
127.0.0.1:8000; a host's `PORT`: `STARIO_HOST=0.0.0.0 STARIO_PORT=$PORT`. `Config` already
reads `DATABASE_PATH`.

Changing an app that holds data: read `app/urls.py`, `app/data.py` and the pages to change first.
A new column on a table with rows: skill `stario-migrate` (never drop and create). A new table
is one more `CREATE TABLE IF NOT EXISTS`.

## A page: list, search, paging, live stream, a command

```python
# app/urls.py (add)
BOOKMARKS = Route("GET /bookmarks")
BOOKMARKS_LIVE = Route("GET /bookmarks/live")
ADD_BOOKMARK = Route("POST /bookmarks")
```

```python
# app/data.py
from dataclasses import dataclass

from litewriter import LiteWriter, Tx

PER_PAGE = 20


def schema(tx: Tx) -> None:
    """Runs at each start: every statement is IF NOT EXISTS."""
    tx.execute(
        "CREATE TABLE IF NOT EXISTS bookmarks (id INTEGER PRIMARY KEY,"
        " title TEXT NOT NULL, url TEXT NOT NULL, created TEXT NOT NULL DEFAULT (datetime('now')))"
    )


@dataclass(frozen=True, slots=True)
class Bookmark:
    id: int
    title: str
    url: str


# A stream repaints when this result changes: it changes with every write the page shows.
CHANGES = "SELECT count(*), max(id) FROM bookmarks"
_MATCH = "instr(lower(title), lower(:q)) > 0"


def list_bookmarks(db: LiteWriter, q: str, page: int) -> tuple[list[Bookmark], int]:
    sql = f"SELECT id, title, url FROM bookmarks WHERE {_MATCH} ORDER BY id DESC"
    rows = db.query(
        f"{sql} LIMIT :n OFFSET :skip", Bookmark, q=q, n=PER_PAGE, skip=(page - 1) * PER_PAGE
    )
    total: int = db.value(f"SELECT count(*) FROM bookmarks WHERE {_MATCH}", q=q)
    return rows, total


def add_bookmark(tx: Tx, title: str, url: str) -> int:
    return tx.value(
        "INSERT INTO bookmarks (title, url) VALUES (:t, :u) RETURNING id", t=title, u=url
    )
```

```python
# app/pages/bookmarks.py
from dataclasses import dataclass

from litewriter import LiteWriter
from stario import App, Context, Writer, classes, h
from stario.datastar import SSE, at, data, read_signals
from stario.markup import HtmlElement

from app.data import CHANGES, PER_PAGE, Bookmark, add_bookmark, list_bookmarks
from app.layout import page
from app.urls import ADD_BOOKMARK, BOOKMARKS, BOOKMARKS_LIVE


@dataclass(frozen=True, slots=True)
class BookmarksPage:
    db: LiteWriter

    def register(self, app: App) -> None:
        app.add(BOOKMARKS, self.show)
        app.add(BOOKMARKS_LIVE, self.live)
        app.add(ADD_BOOKMARK, self.add)

    def listing(self, c: Context) -> HtmlElement:
        """The live part, from the URL query: the page and the stream send it."""
        q, raw = c.req.query.get("q", "").strip(), c.req.query.get("page", "1")
        n = int(raw) if raw.isdecimal() and raw != "0" else 1
        return render_list(q, n, *list_bookmarks(self.db, q, n))

    async def show(self, c: Context, w: Writer) -> None:
        w.html(render(c.req.query.get("q", ""), self.listing(c)))

    async def live(self, c: Context, w: Writer) -> None:
        sse = SSE(w)
        async with self.db.watch(CHANGES) as changes:
            async for _ in c.alive(changes):  # now, then after each change, until the tab closes
                sse.patch_elements(self.listing(c))

    async def add(self, c: Context, w: Writer) -> None:
        signals = await read_signals(c.req)
        title, url = str(signals.get("title", "")).strip(), str(signals.get("url", "")).strip()
        if not title or not url.startswith(("https://", "http://")):
            SSE(w).patch_signals({"_error": "a title and an http(s) URL are required"})
            return
        await self.db.write(add_bookmark, title, url)
        SSE(w).patch_signals({"title": "", "url": "", "_error": ""})  # the streams repaint


def render_list(q: str, n: int, rows: list[Bookmark], total: int) -> HtmlElement:
    pages = range(1, (total + PER_PAGE - 1) // PER_PAGE + 1)
    return h.Section(
        {"id": "bookmarks"},
        data.init(at.get(BOOKMARKS_LIVE.href(query={"q": q or None, "page": n}))),
        h.Ul(*[h.Li(h.A({"href": b.url}, b.title)) for b in rows]),
        None if rows else h.P("No bookmarks yet."),
        h.Nav(*[
            h.A(
                classes({"active": p == n}),
                {"href": BOOKMARKS.href(query={"q": q or None, "page": p})},
                str(p),
            )
            for p in pages
        ]),
    )


def render(q: str, listing: HtmlElement) -> HtmlElement:
    return page(
        "Bookmarks",
        h.Main(
            {"id": "main"},
            data.signals({"title": "", "url": "", "_error": ""}),
            h.Form(
                {"method": "get", "action": BOOKMARKS.href()},
                h.Input({"type": "search", "name": "q", "value": q}),
            ),
            h.Form(
                data.on("submit", at.post(ADD_BOOKMARK.href()), prevent=True),
                h.Input({"placeholder": "Title"}, data.bind("title")),
                h.Input({"placeholder": "https://..."}, data.bind("url")),
                h.Button({"type": "submit"}, "Add"),
                h.P({"role": "alert"}, data.show("$_error"), data.text("$_error")),
            ),
            listing,
        ),
    )
```

`app/main.py`: import `BookmarksPage`; in bootstrap, `BookmarksPage(db).register(app)`. Link the
page in `LINKS` of `app/pages/home.py`. That file owns `GET /`: a task with its own home page
rewrites it (a second `GET /` raises).

## Names

- Every HTML tag is `h.<Name>`, one capital (`h.Tbody`). Attribute dicts, `classes(...)` (never
  a dict value) and `data.*` come before the children (text, tags, `None`, `*list`). A list of
  nodes in a variable is `list[HtmlElement]`;
  a `list[str]` in `data.signals` is spread, `{"tags": [*tags]}`.
  `SafeString(html)` is for trusted HTML only.
- Request: `c.req.query.get("q", "")`, `.getlist("tag")`, `c.match.params["slug"]` (a `str`),
  `c.req.cookies.get("k")`, `c.req.headers.get("k")`.
- Answer once: `w.html(el)`, `w.text("not found", status=404)`, `w.json(v)`, `w.empty()`,
  `w.redirect(url, 303)`, `w.respond(body, b"text/csv")`. A Datastar action answers through
  `SSE(w)`: `.patch_signals`, `.patch_elements(el)` (morphs the element with that id;
  `mode="append", selector="#list"` adds), `.remove("#id")`, `.navigate(url)`; or `w.empty()`.
- Plain form: `h.Form({"method": "post", "action": R.href()}, ...)`; `form = await read_form(c.req)`
  (`stario.forms`), `form.get("title", "")`, `form.getlist("tag")`; then `w.redirect(url, 303)`, or
  the page again with its errors, `w.html(..., status=422)`.
- Routes: `Route("GET /tags/{tag}")`, `{path...}` takes the rest; `R.href("x", query={"page": 2})`
  drops `None` values. `app.use("/admin", middleware)`; `app.not_found("/", handler)`.
- A row's button: `data.on("click", at.post(DONE.href(item.id)))`; a missing or another user's
  row answers 404. Search as you type: an input with `data.bind("q")` and `data.on("input",
  at.get(RESULTS.href()), debounce="300ms")`; that handler reads `read_signals` and patches.
- What only this tab needs before a submit (tags being typed, an open panel) is a signal set in
  an expression, `$tags = [...$tags, $tag]`, no server call; the submit sends it.
- Data: `db.one(sql, Row, **p)` is a row or None; `db.value` raises `QueryError` on no row;
  `db.watch(sql, Row, **p)`. In a write: `tx.execute`, `tx.value`, `tx.one`, `tx.query`. A taken unique value raises `apsw.ConstraintError`.
- Static: `ASSETS.href("css/x.css")` renames to `x.<hash>.css`. A URL that must keep its file name
  (a default avatar): `MEDIA = Files(ASSETS.directory / "media", "/media")` in
  `app/layout.py`, `await MEDIA.attach(app)` in bootstrap, `MEDIA.href("avatar.svg")`.
- `set_cookie(w, "k", value, max_age=86400)` (`stario.cookies`). `from stario.json import dumps,
  loads`; `loads` returns `object`: `cast(list[str], loads(s))`.
- A setting is one field with a default in `Config` (`site_url: str = ""` reads `SITE_URL`;
  no `os.environ`), passed from bootstrap to page classes. State lives in objects, not modules.

## Rules that bite

- `page()` in `app/layout.py` is `@baked`: it runs once at import with placeholders, so an `if`,
  `==`, f-string or loop on its parameters raises. A per-request part (a signed-in header) is a
  new parameter that every caller passes.
- A write function (`fn(tx, ...)`) makes no network call and hashes no password: do that first,
  slow work through `await asyncio.to_thread(...)`.
- `watch` wakes on a commit to a table it reads and yields only when its result changes. Watch
  something every shown edit changes: `max(updated)`, the edited columns, a count per table.
- `ORDER BY` takes no parameter: pick the SQL text from a dict, `SORTS = {"new": "id DESC"}`.
- A Datastar action follows no redirect: `SSE(w).navigate(url)`. A duration is a string, `"300ms"`.
- Do not read or edit the generated `tests/test_pages.py`, `_pagecheck.py`, `_lint.py`,
  `test_js.py`: their failures name the fix.

## Accounts

`add auth --password` writes `app/auth/` (users table, `Session`, hashes) and `app/pages/login.py`
(plain forms: `/login`, `/signup`, `POST /logout`) with `tests/test_login.py`. Change paths in
`app/urls.py`, labels and markup freely; keep the route names and the fields `email`, `password`,
`username`, and the tests hold. User columns go in `CREATE TABLE users` (`app/auth/data.py`).
Protect a prefix in `app/main.py`: `app.use("/settings", session.require)`. In a handler,
`current_user(c)` is the user id or None; `signed_in_user(c)` behind `require`.

## Skills

Load one only when a task needs it: `stario-tests` (TestClient tests, when no acceptance suite),
`stario-migrate` (tables that already hold rows), `stario-outside-api` (another service over HTTP),
`stario-js` (any JavaScript file), `stario-background` (state in memory, slow jobs, timers),
`stario-accounts` (past the kit: Google setup, roles, tokens), `stario-reference` (a name this
file lacks or pyrefly rejects).

<!-- END stario-create -->

## This app

Bench: a local work desk for agents. You talk to one lead agent; it hands tasks to dedicated agents (GitHub, Databricks, Fabric, scribe). Providers are agent CLIs (Copilot CLI, Cursor CLI, Grok Build over ACP; Claude Code headless); Bench calls no model API. Design and sources: `DESIGN.md`. Setup: `README.md`.

- Not deployed by Yard. It runs on the user's laptop, bound to 127.0.0.1. `bench serve` (port 7380) or `just dev`.
- `app/engine.py`: dispatcher (one worker per agent), runs, scheduler, drop watcher, Graph loop. `app/data.py`: events (inbox), tasks, timers, messages (outbox), approvals, runs, sessions. `app/providers.py`: command lines, `decide()` (what an agent may run), the Claude Code parser. `app/acp.py`: the ACP client. `app/runner.py`: one run for either driver. `app/catalog.py`: the known CLIs (installer, sign-in); `app/connect.py`: Connect (install, add, sign in in a pty, test). `app/vault.py`: secrets for the agents. `app/prompts.py`: the prompt of a run. `app/api.py`: JSON API for the CLI (owner token or a run token; `identify` reads the caller from the token). `app/keys.py`: the private store (OS keychain or 0600 files outside the workspace) for the owner token and the secrets. `app/procs.py`: stop a CLI's process group. `app/lock.py`: one `bench serve` per workspace. `app/cli.py`: the `bench` command. `app/graph.py`: Microsoft Graph poller (writes files into `drop/`; its token is the `graph` account). `app/oauth.py`: OAuth per the MCP authorization spec (discover, register, PKCE authorize, refresh, revoke; httpx, `oauth.TRANSPORT` is the tests' seam). `app/accounts.py`: accounts (`accounts` table; tokens in the private store as `account.<id>`), pending sign-ins, `grants(agent)` for a run. `app/mcpaccess.py`: ACP `mcpServers`, Claude Code's per-run `--mcp-config` with `headersHelper` → `bench mcp-token`, and `Redactor`. `app/pages/accounts.py`: Settings → Accounts, "Add MCP server", the MCP row actions, and `GET /oauth/callback` (no cookie; locked by the one-time state).
- The workspace (`BENCH_HOME`, default `~/Bench`) holds `bench.toml`, `BENCH.md`, `agents/`, `memory/`, `projects/`, `tasks/`, `skills/`, `drop/`, and `.bench/` (SQLite, run logs, worktrees; agents may not read it). `bench init` copies `app/workspace_template/`.
- Tests use the fake provider (`app/fake_agent.py`, an ACP agent): prompt lines `FAKE_REPLY:`, `FAKE_FAIL`, `FAKE_SLEEP:`, `FAKE_RUN: <command>`, `FAKE_LIMIT` steer it; `--at-limit` makes it a provider out of credits. `tests/conftest.py` sets `BENCH_ENGINE=0`; `tests/test_engine.py` turns it on.
- The CLI reads env through `CliConfig` in `app/config.py` (the lint allows env reads there only).
- Delegation: tasks have parents and batches; a task waits while it has open subtasks, questions, upgrades, or pending events. Agents set `parallel` and `repo` (worktree | lock | shared). `app/repos.py` holds the git worktree code.
- Self-upgrade: `bench serve` runs `app/supervisor.py` (sync loop, releases in `.bench/releases/<sha>`). It talks to the server through files in `.bench/supervisor/` (`app/supervisor_files.py`). Keep the supervisor small and stable: it cannot roll itself back.
- UI language (from the 2026-12-05 audit): a status is `badge(status)` (symbol + one word, same everywhere; connections use `conn-*`, updates `up-*`); a time is `when()` (local, short); an icon is `icon(name)` (stroke SVG, no emoji); every page uses `Chrome.shell()`. Labels are one or two plain words; no jargon (thread, provider CLI, event) in the UI. If a label needs a sentence, simplify the feature.
- Type: IBM Plex Sans (UI) + IBM Plex Mono (code) + Newsreader (page and task titles), self-hosted in `static/fonts/` and served from `/fonts` (no Google request). Tabular numbers only on times and counts.
- `app/pages/chat.py`: Log is the home page (thread `me`); `app/pages/rail.py` draws the rail beside it (Needs you, My actions, In progress, Remind me); Chat is one conversation per agent (`chat` = the lead, `dm:<agent>`). Only agents (Adam, 2026-12-06): one flat list; an agent with `[agents.<name>.project]` has its own folder (`Settings.projects` / `project_of()`); `worker` is a built-in agent (`Agent.worker`, `[worker]`) for a fresh coding agent per task, hidden from Chat; `@Name` tasks are for people (`data.is_person`, waiting until `engine.finish_by_hand`). No picker, no scoped threads, no engineer agent. No channels (Adam, 2026-12-05). `recipients()` routes: a chat goes to its agent; a log note goes to the agents it @names (or @all), else nobody. `items` are log cards from `app/sources.py` (drop files, `gh api notifications`); Graph writes into drop/. A task keeps `origin` and reports back there; `BENCH_THREAD` / `X-Bench-Thread` carry the chat to `bench task new`.
- Avatars: `app/headgear.py` draws one flat, ink-outlined body; the agent's job is its hat (45 hats, `HATS`), picked by `role_of(name, description)`; eyes (capsule or pupil) show the state. `app/avatars.py` wraps it (`Look` = hat, colour, eyes; `avatars.json` keeps picks; Settings → Agents has the hat grid). Flat style only: no gradients or shine (Adam, 2026-12-05).
- UI style follows the avatars: ink outlines (`--edge`), flat colour fills (`--*-soft`), a small offset shadow (`--pop`) on what you can press; hairline rows and Newsreader heads keep it serious. The design system (tokens, components, layout, states, writing, new-page checklist) is `DESIGN-SYSTEM.md`; `/design` (`app/pages/design.py`) renders every part from the real helpers. Bench is a conversation: agents speak in bubbles (`speech()` in app/layout.py) from their avatars, you answer with reply chips; a yellow bubble waits for you. No edge stripes, no left borders; colour on a word or symbol. Use tokens only, one class per component, `AV` sizes, `busy()` on server actions.
- Dictation: `app/dictation.py` + `app/native/hear.swift` (built into `.bench/bin/hear`, Mac on-device SpeechAnalyzer, DictationTranscriber fallback for languages like Polish, SFSpeechRecognizer before macOS 26). `static/js/dictate.js` records, encodes 16 kHz WAV, POSTs `/dictate`. `Chrome.mic()` renders the button; `COMPOSER_KEYS` (layout) is the keydown for every message box. Tests use a fake helper script; the browser check uses Chromium's fake mic with a `say` WAV.
- Fix-all round (2026-12-05, from the usability audit): `app/guard.py` (host allowlist + `bench open` session cookie; the `HOME` context var turns paths in answers into links), projects (first as scoped threads and a picker; on 2026-12-06 replaced by project agents: a task's `project` is derived in `api.task_new` from the agent, the parent task, or the caller; `data._flatten_threads` migrates old `chat@<p>` to `dm:<p>`; `app/pages/branches.py` holds the branches view), files in/out (`app/files.py`, `app/pages/output.py`, `static/js/attach.js`, `static/js/rich.js`, vendored `static/js/vendor/mermaid.min.js` 12.4.1 MIT, pygments `hl-` classes), proof (`app/proof.py`, `app/runlog.py`, `app/pages/proofview.py`), flow (`app/notify.py` osascript, FTS5 `search` table + `app/pages/search.py`, `actions` table, `bench watch`), day one (`app/tomledit.py`, `app/configure.py`, `app/addons/`, `app/pages/start.py`, `bench setup`, `bench doctor`). Answers wait 10 s (`events.not_before`) so they can be undone.
- Security (review of 2026-12-07; details in DESIGN.md and README Safety):
  - An agent run gets a run token in BENCH_TOKEN, never the owner token. Owner-only API calls (`api._owner`) answer 403 to an agent. Tests: `auth(home, agent=...)` mints a run token (`tests/conftest.run_token`).
  - `providers.Scope` protects `.bench/` (but `.bench/worktrees/`), `bench.toml` and the private store. `decide(agent, tool, scope)` denies first, then asks for lines it cannot read for sure. Keep the adversarial table in `tests/test_security.py` green when you change `decide()`.
  - Agents never get `git push` without `push = true` (decide and a pre-push hook per worktree), never `git -c`/`--config-env`/`--exec-path`/`git config KEY VALUE`, never `GIT_*`/`LD_*`/`DYLD_*` variables; env vars that look like secrets are stripped (`config.agent_env`, `pass_env`); Claude Code gets the prompt on stdin.
  - Outside content goes through `prompts.external_block` when stored; a run with it is in quarantine (`RunContext.quarantine`, `Scope.quarantine`).
  - Tests never touch the real keychain: `tests/conftest.py` sets BENCH_KEYRING=0 and BENCH_STATE_ROOT. A test that writes the database while the app runs uses `tests/conftest.sql` (apsw), never `sqlite3`.
- Second security review (2026-12-07; DESIGN.md "second review"): the rules are guard rails, not a sandbox, and the README says so. In `app/providers.py`: `risky()` asks for anything the shell rewrites (`$'`, braces, a backslash in a word, `~user`); `unwrap()` reads wrapper programs; `git_asks()` is an allowlist (`GIT_ALLOWED`), so a new git subcommand asks until you add it; `Scope.blocks` is case-folded and protects every `.git/`; `mentions_protected()` reads unknown fields of a tool call. Add a row to `REVIEW_DENY` / `REVIEW_ASK` / `REVIEW_ALLOW` in `tests/test_security.py` for each new rule. Quarantine travels: `Caller.quarantine` (from `run_tokens.quarantine`) marks tasks, timers and results as `external`. An agent's API reads go through `Api._reads_task` / `_reads_thread`. FTS deletes go through `data._unindex` (rowids in `search_rows`), never `DELETE FROM search WHERE kind = ...`.
- Accounts and MCP sign-in (2026-12-07, pass 2): tests use `tests/test_accounts.py`'s `FakeServers` (an authorization server and an MCP server on `httpx.MockTransport`, set with `monkeypatch.setattr(oauth, "TRANSPORT", ...)`). Never a real OAuth server. The fake agent says `mcpCapabilities.http` (not with `--no-http-mcp`); `FAKE_MCP: <file>` writes the session's `mcpServers`, `FAKE_ECHO_MCP` says the header (for the redaction). `bench mcp-token`, `bench account`, `bench mcp` are in `OWNER_COMMANDS`: an agent never runs them as a tool.
- Daily-use pass (2026-12-07, pass 3): `app/audit.py` (`audit` table; `record(tx, ...)` inside the write that does the action; `append()` for the CLI), `app/budget.py`, `app/housekeeping.py`, `app/service.py`, `app/backup.py`, `app/system.py`, `app/pages/activity.py` (Settings → Activity). A question is a message with `role = 'ask'` and `ref` = approval id; render it with `render_ask()` (app/pages/rail.py), never as text. Permission labels are `engine.PERMIT_OPTIONS` ("Allow once", "Allow for this task", "Deny") everywhere. Notifications: only `Notifier.send` goes out, and `config.notify_allowed()` blocks it under pytest and with `BENCH_NOTIFY=0` (tests/conftest sets it; set it for any scratch server too). Undo: `data.restore_task`, `timers.deleted` (7 days), `$_undo` in the toast. Search indexes runs (`data.index_run`) and files (`pages/search.refresh_index`). `tests/fixtures/acp/*.jsonl` + `replay.py` are the documented CLI shapes; `bench doctor --live` records real ones in the same format.
- Untested against real CLIs: a full ACP prompt with copilot, cursor, grok (cursor's handshake and login error are tested); Graph against a live tenant. The claude driver, the supervisor, and the head-of-engineering pattern passed end-to-end runs on 2026-12-05.
