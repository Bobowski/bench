# Bench: design

Bench is one local process that turns events into runs of agent CLIs. It follows the five primitives of "Building always-on agents": an inbox, timers, memory, permissions, and an outbox. It adds delegation between agents and a UI. Date: 5 December 2026.

## 1. Goal

One place to work across several projects, with whatever agent CLIs you use. You talk to one agent. That agent hands work to dedicated agents that hold the tools: GitHub, Databricks, Fabric, and a scribe for Teams meetings, chats, and mail. You see every task, every question, and every run. The memory is a folder of Markdown that you can read and edit.

Constraints:

- **No model API keys.** You bring the agent CLIs you already use and pay for (GitHub Copilot CLI, Cursor, Grok Build, Claude Code). Bench drives CLIs in headless mode, so your own plans, models and policies stay in force.
- **Local only.** Your data stays on your machine and in the providers you chose.
- **Plain files.** A colleague can read the workspace without Bench.

## 2. Architecture

```text
            you (browser, terminal)          scripts, Power Automate, Graph poller
                  │        │                              │
                  ▼        ▼                              ▼
        ┌──────────── Bench (one Stario process, 127.0.0.1) ───────────────┐
        │  UI pages ── JSON API (/api, token) ── drop watcher ── scheduler │
        │                      │                                           │
        │                 events (inbox, SQLite)                           │
        │                      │                                           │
        │  dispatcher: one worker per agent, at most max_parallel runs     │
        │                      │                                           │
        │   prompt = BENCH.md + role + instructions + index + skills +     │
        │            projects + task + recent chat + new events            │
        │                      │                                           │
        └──────────────────────┼───────────────────────────────────────────┘
                               ▼
   ACP: copilot --acp | cursor-agent acp | grok agent stdio     or     claude -p …
                               │   (the agent calls `bench task new / ask / notify`)
                               ▼
              final answer → messages (outbox) or task result → requester's inbox
```

### Tables (SQLite through litewriter, one writer thread)

| Table | Purpose |
| --- | --- |
| `events` | The inbox. One row for each trigger, with `agent`, `thread`, `kind`, `source`, `status`, and a unique `dedupe` key. |
| `tasks` | Work for a dedicated agent. A task has its own thread `task:<id>`, a parent, and a requester. |
| `timers` | Schedules (cron) and follow-ups (once). The scheduler turns a due timer into an event or a task. |
| `messages` | The outbox and the threads: `chat` (the lead), `dm:<agent>`, `me` (your log), `task:<id>`; a project is an agent, so your chat about ACME is `dm:acme`, with its own provider session. Role `task` is a live task card; role `item` is a log card. |
| `items` | What came in (meeting, mail, Teams, GitHub, file), with its file or link, its project, and the task it went to. |
| `reads` | The last message you saw in each chat, for the unread counts. |
| `actions` | Your action items: text, owner, due (local time), project, source; a due one posts a reminder to the log once. |
| `search` | An FTS5 index of messages, items, tasks (triggers), runs (the agent's text, tool names and commands, written when a run ends) and workspace files (changed files go in at each search). |
| `approvals` | A question from an agent. The answer becomes an event that resumes the same session. |
| `runs`, `sessions` | Each provider call, and the provider session to resume for each agent and thread. |
| `seen` | Keys that a source already turned into events. |
| `accounts` | What Bench signed in to (`app/accounts.py`): kind (`mcp`, `graph`, `github`), name, URL, issuer, resource, scopes, who may use it, expiry, status, last use. The tokens are in the private store, never here. |
| `secret_uses` | When a run last got each secret, and for which agent. Never the value. |
| `audit` | One row for each permission decision (tool call, verdict, who decided: rules, you, timeout) and each owner action (`app/audit.py`). Rows never change. |
| `budget_days` | "Raise for today" and "Keep paused" per day and agent (`*` = all agents), `app/budget.py`. Usage comes from `runs`. |
| `notices` | The newest notifications (two days), for the open browser tab. |
| `search_files` | The mtime of each workspace file in the `search` index. |

### Rules of the engine

- One active run for each agent. A worker takes the oldest pending thread of its agent and claims every pending event of that thread. Three quick messages become one run.
- The inbox is the source of truth. After a crash, `recover` puts claimed events back, up to three attempts.
- A thread keeps its provider session. The lead's chat starts a fresh session after `session_runs` runs. A fresh session gets the full context; a resumed session gets only the clock and the new events.
- A resumed session that fails (expired, deleted) is retried once as a fresh session.
- A run in a chat answers in that chat. A task keeps `origin`, the chat it started in: a task for you reports there; a task for an agent wakes that agent in the origin chat. The lead decides what to tell you, and it can answer `NO_REPLY`. A task from a log card reports on the card only.
- Delegation depth is limited (`max_depth`, default 2). An agent cannot hand a task to itself.
- Each run is logged: the prompt in `.bench/runs/<id>.prompt.md`, the raw output in `.jsonl`, the short log in `.log`, and one journal line in `memory/journal/<date>.md`.

### Delegation

- A task has a parent and a requester. Any agent can run `bench task new`; the task records `parent_id` from the caller's `BENCH_TASK`.
- The dispatcher runs one worker for each (agent, thread). An agent runs up to `parallel` threads; `max_parallel` caps all.
- After a run, a task waits when it has open subtasks, a pending question, an open upgrade, or pending events in its own thread. Otherwise it is done or failed, and its result goes to the requester.
- A batch is a group of sibling tasks with one name. A finished sibling posts a quiet line; the last one sends one `batch.done` event with every result.
- Guards: `max_depth` (levels), `max_fanout` (open subtasks for each agent), `max_open_tasks` (all open tasks), and no task to oneself.

### Repos

- `worktree`: `git worktree add -b bench/<id>-<slug>` from the parent's branch, the running release (for Bench's own source), the project's `base`, or HEAD. At the end: a clean worktree is removed; a branch with no commits is deleted; merged subtask branches are deleted; a dirty worktree stays.
- `lock`: a row in `locks` for each repo, taken by a worker before a run and released when the task ends. The dispatcher skips a thread whose repo is locked by another task.

### Self-upgrade

```text
bench serve ─► supervisor (stable code, sync loop)
                 │ runs the server from .bench/releases/<sha> (or the installed code)
                 │ reads .bench/supervisor/requests/*.json  ◄── POST /api/upgrade, /api/rollback
                 │ writes .bench/supervisor/notes/*.json    ──► the server applies each note once
                 │ writes .bench/supervisor/drain           ──► the dispatcher starts no new run
                 ▼
   build ─► checks ─► drain ─► swap ─► probe ─► live
     └──────────┴────────┴────────┴───────┴──► failed: the old release keeps running or starts again
```

Files, not HTTP: the supervisor reaches the server's state even while the server is down, and a note written during a restart waits for the next server. A request file alone does nothing: the supervisor reads the `upgrades` row (read-only SQLite) and runs only your upgrade, an agent's upgrade that you answered yes, or your rollback, each row once. An upgrade from an agent always waits for your yes; its outcome comes back to the agent as `upgrade.live` or `upgrade.failed` with the log. `max_attempts` failures make the agent ask you. Three crashes in five minutes roll back to the previous release.

### Providers

Two drivers. Copilot, Cursor and Grok speak the Agent Client Protocol (`app/acp.py`): `initialize`, `session/load` (resume) or `session/new`, one `session/prompt`; `session/update` notifications carry text and tool calls, and `session/request_permission` asks Bench before a tool call. Claude Code keeps its headless mode (`claude -p --output-format stream-json`). `app/runner.py` is the one entry for both.

| Provider | Started as | Permissions | Resume |
| --- | --- | --- | --- |
| Copilot CLI | `copilot --acp --stdio` (`--model` flag) | asked per tool call: `decide()` from `shell`, `write`, `mcp`, `push` | `session/load` |
| Cursor CLI | `cursor-agent acp` (`--model` flag) | the same | `session/load` |
| Grok Build | `grok agent stdio` (model over `session/set_model`) | the same | `session/load` |
| Claude Code | `claude -p --output-format stream-json --verbose` | `--allowedTools`, `--disallowedTools` | `--resume <id>` |

What the rules do not cover is a live card (`approvals.kind = 'permission'`): the run waits for Allow once, Allow for this task, or Deny, up to `ask_timeout`. "Allow for this task" remembers a program with its subcommand, or an MCP server with its tool; a call with neither counts once. An agent's `fallback` provider takes over when the first one fails for an outage, a limit or a missing login (`connectors.is_outage`); the session is kept per provider.

### Accounts and MCP sign-in

`app/oauth.py` is the MCP authorization spec (2026-07-28) for a native client: discovery from the 401 (`WWW-Authenticate` `resource_metadata`, then the RFC 9728 well-known URLs, then RFC 8414 and OpenID Connect discovery in the spec's order, with the `issuer` check and PKCE S256 required), registration (a configured client id, a Client ID Metadata Document, then RFC 7591 as `application_type = "native"`), authorization code with PKCE, `state`, `resource` and the RFC 9207 `iss` check, refresh, and revocation. All HTTP goes through httpx; `oauth.TRANSPORT` is the tests' seam.

`app/accounts.py` keeps an account per server (`mcp:<name>`), Microsoft 365 (`graph`) and GitHub (`github`). Pending sign-ins live in memory, by `state`, for ten minutes, once. `GET /oauth/callback` needs the host check but no session cookie: the browser does not send a SameSite=Strict cookie on the cross-site redirect, so the one-time state is the lock. A refresh takes a lock per account; `invalid_grant` marks the account "needs sign-in".

`app/mcpaccess.py` hands the servers to a run. The engine asks `Accounts.grants(agent)` before each run (not in quarantine): the servers on the agent's `mcp` list that the account allows, each with a token that is good for five more minutes. An ACP CLI that says `mcpCapabilities.http` gets them in `session/new` and `session/load`. Claude Code gets a per-run `--mcp-config` (0600, in the private store's folder, deleted after the run) with `--strict-mcp-config`; each Bench server has a `headersHelper` that runs `bench mcp-token <server>` (`GET /api/mcp-token/{server}`, run tokens only), so a token refreshes during a long run. `Redactor` replaces each token the run holds on every recorded and shown line, and in the answer.

### Sources

Every outside source writes files into `drop/` (or `drop/<project>/`). The drop watcher turns each file into a log card; a transcript, a mail or a chat export also becomes a task for the scribe, and any other file waits on its card for you. Thus a downloaded transcript and a fetched one take the same path, and the content stays a file that the agent reads, not text in the prompt.

## 3. What the research says, and what Bench took

| Pattern | Source | In Bench |
| --- | --- | --- |
| A durable inbox, one worker for each inbox, dedupe on source ids, batch pending events | Building always-on agents | `events`, the dispatcher, `dedupe`, `claim_events` |
| Timers in their own store; a scheduler polls and enqueues | Building always-on agents | `timers`, `scheduler_loop` |
| Memory as files: instructions, an index, reported messages, notes, progress files | Building always-on agents; Claude Code memory | `memory/instructions.md`, `memory/index.md`, `memory/notes/`, `tasks/<id>.md` |
| Store only what cannot be looked up again; keep pointers | Building always-on agents | Rule in `BENCH.md` |
| Deferred tool call: end the run, ask the user, resume on the answer | Building always-on agents (hooks) | `bench ask`, `approvals`, the same session resumes |
| A progress file and a fixed startup routine for each session | Effective harnesses for long-running agents | `tasks/<id>.md`, the fresh-session prompt |
| Save memory as you go: a run can stop at any time | Memory tool docs; OpenClaw memory | Rule in `BENCH.md` |
| A curated index plus a raw daily log | OpenClaw memory | `memory/index.md` and `memory/journal/` |
| Scheduled jobs with quiet results instead of a heartbeat that always calls the model | OpenClaw cron (heartbeat retired) | Timers; the lead answers `NO_REPLY` |
| Skills listed by name and description, loaded on demand | OpenClaw skills; Claude Code skills | `skills/*/SKILL.md` in the prompt as one line each |
| Orchestrator and workers; workers return short results and keep detail in files | Multi-agent research system | Tasks, results, progress files |
| CLI tools with a README instead of many MCP tools; a small prompt | Pi (Zechner, Ronacher) | The `bench` CLI is the whole tool surface for coordination |
| Mark outside content; a reader agent without send tools | OpenClaw prompt injection; Willison, lethal trifecta | `<external-content>` blocks; the scribe has no send command |
| Isolation by container, not by prompt | NanoClaw | Not yet: Bench uses the provider's permission list (see section 5) |

## 4. Decisions

- **Agent CLIs, not model APIs.** Any CLI that speaks ACP plugs in; a new one needs one line in the table above. One ACP driver serves Copilot, Cursor and Grok; Claude Code keeps its own.
- **The `bench` CLI as the coordination tool.** Every provider can run a shell command; not every provider has the same MCP support. One CLI works in all of them.
- **One Stario process.** The UI, the API, and the workers share one event loop and one SQLite writer. There is no queue service to run.
- **Settings in TOML, prose in Markdown.** `bench.toml` holds what the code reads. Roles and memory are Markdown that agents and people both edit.
- **Graph writes files.** Fetched transcripts, chats, and mail land in `drop/`, so the Graph source needs no second pipeline.
- **The name.** "Bench": a workbench, where work is laid out and handed on task by task. (It was called Baton from 6 to 7 December 2026.)

## 5. Not done yet

- **MCP sign-in against real servers and CLIs.** The OAuth flow is tested against a fake authorization server and a fake MCP server in the test process. Not tested yet: a real authorization server, the `mcpServers` hand-off in Copilot, Cursor and Grok, Claude Code's `headersHelper` and `--strict-mcp-config`, and `claude mcp login` / `cursor-agent mcp login`. Step-up on a runtime `403 insufficient_scope` is not done: Sign in again asks for the scopes of the new challenge.

- **ACP against the real CLIs: only the handshake is tested.** `cursor-agent acp` answered `initialize` and refused `session/new` for a missing login, and Bench reported "not signed in: run `cursor-agent login`" (7 December 2026). A full prompt with Copilot, Cursor and Grok is not tested yet; the test agent (`app/fake_agent.py`) speaks ACP and runs in every engine test. The Claude Code driver passed an end-to-end test (delegation, result, question, resumed session).
- **Graph is untested against a live tenant.** The endpoints follow Graph v1.0. Transcripts always need admin consent.
- **Tested end to end on 5 December 2026:** the supervisor with real processes (a release that crashed at start rolled back with its traceback in the note; a release that failed its checks was never started; a good release went live; a rollback waited for a running run), and the head-of-engineering pattern with Claude Haiku (two engineers in one batch, in parallel worktrees, merged by the head).
- **The supervisor does not upgrade itself.** It runs from the installed code; a change to it takes effect at the next `bench serve`.
- **Merge conflicts are the agents' job.** Bench gives each task a branch; it does not resolve conflicts between siblings.
- **An answer widens permissions only over ACP.** A Copilot, Cursor or Grok run asks before a command outside its lists, and "Allow" or "Allow for this task" lets it run. Claude Code does not ask during a run: a command outside its lists is refused.
- **No container isolation.** Agents run as you, with your credentials. A container mode (NanoClaw style) would mount only the project folder.
- **No memory consolidation ("dreaming").** A weekly timer for the lead can do it with a skill; there is no built-in job.
- **Teams as an outbox.** Bench posts only to its own UI. Posting to Teams needs `ChatMessage.Send` and an explicit approval for each message.
- **Windows.** Not supported. Bench runs on macOS and Linux; on Windows, use WSL. On Linux and WSL the macOS-only parts (dictation, `textutil`, Notification Center) say "not on this system" (`app/system.py`).
- **Real CLI transcripts.** `tests/fixtures/acp/` holds the documented shapes, not recordings. `bench doctor --live` makes recordings; none are in the repo yet.

## Sources

- Building always-on agents, Claude (13 November 2026): https://claude.com/resources/articles/building-always-on-agents
- Effective harnesses for long-running agents: https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents
- Building effective agents: https://www.anthropic.com/engineering/building-effective-agents
- Effective context engineering for AI agents: https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents
- How we built our multi-agent research system: https://www.anthropic.com/engineering/multi-agent-research-system
- Memory tool: https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool
- Claude Code memory: https://code.claude.com/docs/en/memory
- OpenClaw docs (architecture, workspace, memory, queue, cron, skills, exec approvals, prompt injection): https://docs.openclaw.ai/concepts/architecture
- Pi coding agent (Mario Zechner): https://www.mariozechner.at/posts/2025-11-30-pi-coding-agent/
- Pi (Armin Ronacher): https://lucumr.pocoo.org/2026/1/31/pi/
- NanoClaw: https://github.com/gavrielc/nanoclaw
- nanobot memory: https://github.com/HKUDS/nanobot/blob/main/docs/memory.md
- The lethal trifecta (Simon Willison): https://simonwillison.net/2025/Jun/16/the-lethal-trifecta/
- GitHub Copilot CLI command reference: https://docs.github.com/en/copilot/reference/cli-command-reference
- Copilot CLI as an ACP server: https://docs.github.com/en/copilot/reference/copilot-cli-reference/acp-server
- Agent Client Protocol: https://agentclientprotocol.com
- Grok Build in the ACP registry: https://zed.dev/acp/agent/grok-build
- Cursor is now Grok Build: https://grok.com/news/cursor-is-now-grok-build
- Graph, list transcripts: https://learn.microsoft.com/en-us/graph/api/onlinemeeting-list-transcripts?view=graph-rest-1.0
- Work IQ MCP: https://learn.microsoft.com/en-us/microsoft-365-copilot/extensibility/work-iq/mcp/overview
- Databricks CLI authentication: https://learn.microsoft.com/en-us/azure/databricks/dev-tools/cli/authentication
- Fabric CLI: https://microsoft.github.io/fabric-cli/


## The 2026-12-05 audit: what changed

A usability audit (four people, one workday each: a forward-deployed engineer, an architect, an engineer, a first day on a managed laptop) found one security hole and six gaps. The fixes:

- **Safe.** The web pages check the Host header and need a session cookie that `bench open` starts (`app/guard.py`; see the 2026-12-07 review below). Agents: no `git push` without `push = true`, never `git -c`, no secret env vars, the prompt on stdin for Claude Code. A typed answer needs a second press; any answer can be undone for 10 s (`events.not_before`). Cancel stops the whole task tree. Providers get a real test prompt; a broken one does not run.
- **Only agents** (changed 2026-12-06; the first version had a top-bar picker and scoped threads, then project agents in their own group). An agent with its own folder (`[agents.<name>.project]`) works like a Claude project: it keeps up with one piece of work and delegates it task by task to new workers (`worker`, a built-in fresh coding agent per task), other agents, or people (`@Name` tasks that you close by hand). Its folder holds brief, decisions, risks, notes, inbox and out; its run sees only its own work and none of the other owners.
- **Files in, answers out.** Paste, drop or attach in every box; Mermaid, coloured code, workspace links and images in answers; Copy, Save, Open and .docx on an answer.
- **Proof.** Commits, diff, uncommitted files, test runs, PR and cost next to each question and on each task; the run page shows tool outputs and edits; Bench flags claims it cannot see.
- **Flow.** Failures in "Needs you" with Retry and Hand over; desktop notifications; `bench watch`; search; log filters; My actions with reminders.
- **Day one.** `bench setup`, `bench doctor`, a Start checklist, a smaller template with add-ons, forms that edit `bench.toml` safely.

## The 2026-12-07 security review: what changed

A review found that agents could act as you and reach Bench's own files. The fixes:

- **Run tokens.** Each run gets its own random token (`run_tokens`, SHA-256 only; deleted when the run ends and at each start). The API reads the caller from the token (`api.identify`), never from `X-Bench-Agent`. Owner-only calls answer 403 to an agent.
- **A private store.** The owner token and the secrets live in the OS keychain through `keyring`, else in 0600 files in `~/.local/state/bench/<hash of the workspace>/` (`app/keys.py`). `Keys.migrate` moves an old `.bench/token` and `.bench/secrets.json` once.
- **Bench's files are out of reach.** `providers.Scope` lists the protected paths (`.bench/` but its worktrees, `bench.toml`, the private store, the database). `decide()` denies reads, edits and commands that name them; Claude Code gets deny rules. The supervisor runs only requests that a row in the database stands behind.
- **Rules that hold against the plain attempts** (the second review below found more; they are guard rails, not a sandbox). `decide()` asks for a line with an expansion, a substitution, `eval`, `bash -c`, a here-string, or a `GIT_*`/`LD_*`/`DYLD_*` assignment; it denies `git -c` in every form, `--config-env`, `--exec-path`, `git config KEY VALUE`, and owner-only `bench` commands. Each worktree gets a pre-push hook (`repos.guard_push`, `extensions.worktreeConfig`). Fetch needs the host on `fetch`; MCP needs the server named exactly (`_meta` or `mcp__server__tool`).
- **Quarantine.** Outside content is stored with neutralised tags (`prompts.external_block`) and gets a random id for each run. A run with outside content (`events.external`) gets narrowed rules and a prompt section that says so.
- **Processes.** CLIs start in their own session; Stop, Cancel, a timeout and shutdown signal the group (`app/procs.py`). A broken reader stops the CLI and fails the run.
- **Web sessions.** A random session id per browser (`web_sessions`), cookie `bench_<port>_session`, SameSite=Strict, 30 days sliding; `/open` keys are one-time and last two minutes (`open_keys`).
- **Small things.** A dropped file gets its card before the move. Token files are created 0600. A second `bench serve` on a workspace stops at once (`app/lock.py`).

## The 2026-12-07 second review: what the fixes missed

A second review tried to break the fixes above with a table of 80 commands and tool calls. Three claims did not hold; all are fixed, and the table is in `tests/test_security.py` (`REVIEW_*`, `test_bench_files_by_another_name`). The rules are guard rails for a CLI that runs as your user, not a sandbox; README Safety says so first.

- **Words the shell rewrites.** `git $'push'`, `git pu{sh,}`, `\git`, `~user`: `risky()` now asks for `$'`, `$"`, brace expansion, a backslash in a word outside quotes, and `~` forms other than `~` and `~/`. `Scope.resolve` no longer raises on `~nobody` (it used to fail the run).
- **Names the disk treats as equal.** `Scope.blocks` compares real paths case-folded and NFC-normalised (`BENCH.TOML` is `bench.toml` on APFS); globs match the same way.
- **git as a launcher.** A denylist cannot follow git: `rebase --exec`, `bisect run`, `submodule foreach`, `clone -c`, `ls-remote --upload-pack`, `difftool -x`, `archive --exec` each run a program. `git_asks()` is an allowlist (`GIT_ALLOWED`) with no program-taking options; the rest asks. `send-pack` and `http-push` count as push. `.git/` is protected like `.bench/` (an edit of `.git/config` set `core.fsmonitor`, which ran when Bench itself called git). `-c` after the subcommand stays allowed: there it is `switch -c`, `commit -c`, `diff -c`; `clone` and `submodule`, where it sets config, are off the list.
- **Wrappers.** `unwrap()` reads `env`, `nice`, `nohup`, `time`, `timeout`, `command` with their options; an option it does not know asks. `sudo`, `xargs`, `exec` ask. An owner-only `bench` command is denied in any position of a simple command.
- **Tool calls with unknown fields.** `mentions_protected()` reads every short string of `rawInput` (but what a tool writes) and the title; a search of a folder that holds protected files, or a read Bench cannot place from such a folder, asks.
- **Quarantine travels.** `run_tokens.quarantine` tells the API that the caller reads outside content. `task_new` marks the task's event `external`, `timer_new` marks the timer (`timers.external`), `_report` wraps a tainted task's result in `external_block` and marks it. `mcp_token` refuses a run in quarantine. Not fixed, documented: a chat's quarantine ends with the run while the provider session keeps the text.
- **API reads.** An agent reads its own chat and run, tasks it works on or handed out with their trees, and its project (`Api._reads_task`, `_reads_thread`); the lead reads every task. `watch` is yours.
- **Small things.** Notifications are held, never dropped (`Notifier.send`). The search scan is an `os.walk` that prunes hidden and dependency folders; `search_rows` keeps each task's, run's and file's FTS rowid, so a delete does not scan the index. `.bench/` is 0700 (`workspace.private_state`). OAuth endpoints must be HTTPS or loopback (`oauth._safe`). `Redactor.add` learns a token from `bench mcp-token`. The service unit keeps the proxy variables, escapes `%`, and `BENCH_SERVICE=1` makes a second `bench serve` exit 0. `bench backup <folder>` makes the folder.
- **Left for later.** `bench answer N yes` on a budget card keeps it paused (say "raise"); a re-enabled or restored timer that is past due says the computer was asleep; runs from before the index are not searchable; `git diff` in a workspace repo shows `bench.toml`.

## The 2026-12-07 accounts pass: what changed

The owner wanted MCP servers to work with OAuth sign-in, not only with secrets in the environment.

- **OAuth for MCP servers.** `app/oauth.py` (the spec's discovery, registration, PKCE, `resource`, `iss`), `app/accounts.py` (accounts, pending sign-ins, refresh with a lock, revoke), `GET /oauth/callback` (locked by the one-time state).
- **Delivery.** ACP `mcpServers` with the `Authorization` header; Claude Code's per-run `--mcp-config` with `headersHelper` → `bench mcp-token`; the CLI's own `mcp login` in a pty where it is documented. `app/mcpaccess.py` also redacts tokens on every line Bench records.
- **Settings.** Connections shows each MCP server's sign-in state with Sign in, Sign out, Test and Used by; "Add MCP server" discovers, signs in and edits `bench.toml`. A new Accounts tab lists every sign-in. Secrets shows who uses each secret and when a run last got it.
- **Microsoft 365** signs in with PKCE on the loopback; the token moved from `.bench/graph.json` to the private store. **GitHub** shows `gh`'s sign-in; a device-flow sign-in needs your own OAuth app's client id. `GH_TOKEN` goes only to agents that work on GitHub.
- **CLI.** `bench account ls|login|logout`, `bench mcp add`, `bench mcp-token` (run tokens only).

## The 2026-12-07 daily-use pass: what changed

The owner wanted Bench to be safe to leave on all day. The changes:

- **Audit trail.** `audit` keeps each permission decision and each owner action. Settings → Activity has filters and CSV; `bench audit` prints the rows. A run page explains itself: the prompt file, the rules in force (recorded in `.bench/runs/<id>.rules.json` at the start), and each tool call with its verdict.
- **Questions in place.** A question or a permission card is one message (`role = 'ask'`, `ref` = the approval). It shows the yellow card while it waits, then the question with your answer under it. No "asks:" line and no "Answer to #" message. One set of labels: Allow once, Allow for this task, Deny.
- **Budgets.** Daily limits on runs, cost and tokens, for all agents and per agent. The dispatcher holds the events of an agent at its limit and asks you once (`approvals.kind = 'budget'`).
- **Notifications.** One way out (`Notifier.send`): the browser tab (`notices`), the desktop (osascript, notify-send), ntfy. Nothing leaves under pytest or with `BENCH_NOTIFY=0`. Calm by default: questions, failures of your tasks, reminders; a second notice for a task within 2 min and a burst wait for the next group (held, never dropped).
- **Linux and WSL.** `app/system.py` says what this system has; `bench doctor` prints it.
- **Background service.** `bench service` writes a launchd agent or a systemd user unit (`app/service.py`).
- **Timer catch-up.** The next time counts from now, so a missed schedule fires once; the prompt says it is late.
- **Backup and cleanup.** `bench backup` / `bench restore` (`app/backup.py`); `app/housekeeping.py` prunes run files (`keep_runs`), rotates logs, and pauses runs on a full disk (`approvals.kind = 'disk'`).
- **Undo.** A cancelled task comes back with its thread and session (`data.restore_task`); a deleted timer stays 7 days (`timers.deleted`). The toast carries Undo (`$_undo`).
- **Search** over runs and files, with kind and project filters.
- **Installers ask first**, and Connect shows the CLI's version.
- **Real CLIs.** `tests/fixtures/acp/` and `replay.py` play the documented shapes against the driver; `bench doctor --live` records real transcripts in the same format.
