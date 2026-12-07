# Bench

Bench is a local front end for the agents you already use. It runs on your machine. You talk to one agent, the lead; long-running agents look after your projects and hand the work out, task by task, to fresh workers, other agents or people. You see every task, every question and every run in one place.

Bench calls no model API. It drives agent CLIs that are installed and signed in on your machine: GitHub Copilot CLI, the Cursor CLI, Grok Build (all three over the Agent Client Protocol), or Claude Code. Your own plans, models and policies stay in force. Mix them: each agent picks its provider, and a backup provider takes over when one is at its limit.

- A web UI (Stario): your log (the home page), one chat per agent, tasks, questions that wait for you, schedules, memory files, and the live log of each run.
- A CLI, `bench`, for you and for the agents: `bench say`, `bench task new`, `bench fanout`, `bench ask`, `bench timer add`, `bench upgrade`.
- Agents that delegate to agents, many at once, each task in its own git worktree and branch.
- A supervisor that lets Bench change its own code: checked releases, a drain, a health probe, and a rollback.
- A folder of plain files for memory and roles, which you can read, edit, and keep in git.

The design and the sources behind it are in [DESIGN.md](DESIGN.md).

## What you plug in

Bench needs four things from you, all in Settings:

1. **Providers.** Settings → Connections → Connect, or `bench connect copilot|grok|claude|cursor`. Bench runs the CLI's official installer when it is missing, adds it to `bench.toml`, runs its sign-in (the browser opens; the link and the one-time code also show in Bench), and sends one test prompt. `--use` makes every agent use it.
2. **MCP servers.** Two kinds:
   - A remote server that Bench signs in to: Settings → Connections → Add MCP server, or `bench mcp add <name> <url> --agent <agent>`. Bench finds the server's sign-in, opens the browser, keeps the token, and gives it to the agents (see Accounts and MCP sign-in).
   - The servers you set up in each CLI's own config (`~/.copilot/mcp-config.json`, `~/.cursor/mcp.json`, `~/.claude.json`). Bench lists them, tests them, and lets an agent use the ones on its `mcp` list. A server that answers 401 gets a Sign in button.
3. **Accounts.** Settings → Accounts: every sign-in (MCP servers, Microsoft 365, GitHub), its state, and who may use it. `bench account ls|login|logout`.
4. **Secrets.** Plain keys and tokens that tools read from the environment: an MCP server's API key, `DATABRICKS_TOKEN`. Set them in Settings → Secrets or with `bench secret set NAME`. They stay in the OS keychain (or a 0600 file in `~/.local/state/bench/`, outside the workspace). They go to the agents you name (or all; a GitHub token only to the agents that work on GitHub). Settings → Secrets shows who uses each one and when a run last got it. They never go in a prompt or show again.

The rest runs on your machine: the inbox, schedules, memory, the runs and their logs.

## Install

You need Python 3.14 and [uv](https://docs.astral.sh/uv/), on macOS or Linux. On Windows, use WSL: native Windows is not supported. On Linux and WSL, the parts that need macOS (on-device dictation, `textutil`, Notification Center) say "not on this system" in Settings → Connections and cause no errors. `bench doctor` lists what your system has and what it lacks.

```bash
git clone <this repo> bench && cd bench
uv tool install --editable .
bench setup           # writes ~/Bench (or $BENCH_HOME), finds your agent CLI, tests it, adds a project
bench serve           # starts Bench and opens it in your browser
```

`bench setup` finds the agent CLIs on your Mac (it tells GitHub Copilot CLI from AWS Copilot), sends one test prompt to check the sign-in, and writes a small `bench.toml`: a lead, a scribe, a GitHub agent and a researcher. Settings → Start in the web page shows what is left, each step with its fix. `bench doctor` checks everything without the server: first what this system has (macOS, Linux or WSL; notifications, dictation, keychain, service manager), then the providers, tools and sources. `--smoke` also sends a test prompt; `--live` records the full transcript of one real prompt per provider.

`bench serve` runs the supervisor, which runs the server: the agents, the scheduler, and the drop folder. Keep it open in a terminal tab, or install it as a background service:

```bash
bench service install      # macOS: a launchd agent; Linux: a systemd user unit
bench service status
bench service uninstall
```

The service runs `bench serve --no-open` at login and starts it again when it fails. It keeps the proxy and certificate variables of the shell you install it from (`HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY`, `NODE_EXTRA_CA_CERTS`, `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`) and `BENCH_KEYRING`, `BENCH_STATE_ROOT`, `XDG_STATE_HOME`; the unit file is 0600. When you already run Bench by hand on that workspace, the service exits quietly and does not try again until the next login. Its output goes to `~/Bench/.bench/logs/service.log`; the server's own log is `.bench/logs/server.log`. `--dry-run` prints the file and changes nothing. It binds to 127.0.0.1 only and opens the browser with a one-time key: the pages need it (see Safety). `bench open` opens it again. A second `bench serve` on the same workspace stops at once and names the pid and port of the first. `bench serve --direct` runs the server with no supervisor.

### Behind a corporate proxy

A proxy that inspects TLS breaks downloads that do not trust your company's root certificate:

- uv (Python 3.14 and the packages): `export UV_NATIVE_TLS=1` makes uv use the Mac keychain.
- Python tools: `export SSL_CERT_FILE=/path/to/company-root.pem` and `REQUESTS_CA_BUNDLE` to the same file.
- Node-based CLIs (Copilot CLI, Claude Code): `export NODE_EXTRA_CA_CERTS=/path/to/company-root.pem`.
- A proxy server: `export HTTPS_PROXY=http://proxy.company:8080` (and `NO_PROXY=127.0.0.1,localhost`, so the agents still reach Bench).

Export the root certificate from Keychain Access (System Roots or your company's keychain) as a `.pem` file.

## Providers

The quick way: `bench connect copilot` (or `grok`, `claude`, `cursor`), or the Connect button in Settings → Connections. It installs, signs in and tests in one step:

Before Bench runs an installer, it shows the exact line and waits for your yes (the "Run the installer" button, or `y` in `bench connect`; `--yes` skips the question). After the install it shows the CLI's version.

| CLI | Installer it runs | Sign-in it runs |
| --- | --- | --- |
| GitHub Copilot CLI | `curl -fsSL https://gh.io/copilot-install \| PREFIX="$HOME/.copilot-bin" bash` | `copilot login` |
| Grok Build | `curl -fsSL https://x.ai/cli/unified/install.sh \| bash` | `grok login` |
| Claude Code | `curl -fsSL https://claude.ai/install.sh \| bash` | `claude auth login` |
| Cursor CLI | `curl https://cursor.com/install -fsS \| bash` | `cursor-agent login` |

By hand: install a CLI, sign in once, then set it in `~/Bench/bench.toml`.

### GitHub Copilot CLI

```bash
curl -fsSL https://gh.io/copilot-install | PREFIX="$HOME/.copilot-bin" bash
~/.copilot-bin/bin/copilot          # sign in once, then /exit
```

```toml
[providers.copilot]
kind = "copilot"
command = "~/.copilot-bin/bin/copilot"
```

Use the full path when `copilot` on your PATH is another tool (AWS Copilot is also called `copilot`). The GitHub MCP server is built in. MCP servers that you add to `~/.copilot/mcp-config.json` can be named in an agent's `mcp` list.

### Cursor CLI and Grok Build

```toml
[providers.cursor]
kind = "cursor"
command = "cursor-agent"      # sign in once with `cursor-agent login`

[providers.grok]
kind = "grok"
command = "grok"              # sign in once with `grok login`
```

### Claude Code

```toml
[providers.claude]
kind = "claude"
command = "claude"
model = "sonnet"
```

### How Bench talks to them

Copilot, Cursor and Grok speak the Agent Client Protocol (ACP): Bench starts `copilot --acp --stdio`, `cursor-agent acp` or `grok agent stdio` and talks JSON-RPC on stdin and stdout. One driver serves all three (`app/acp.py`). Claude Code runs in its own headless mode (`claude -p --output-format stream-json`), which has passed real runs.

Over ACP the CLI asks before a tool call, and Bench answers from the agent's settings:

- A command runs when every program in it is on the agent's `shell` list (`*` allows all). Bench also reads the commands inside `$(...)`, backticks, `bash -c` and `eval`. `git push` (unless `push = true`) and `git -c` are refused, also inside `cd x && git push` or `env git push`. With `git` on the list, only the everyday git commands run without a question (see Safety).
- A redirection into a file (`> out.txt`) needs `write = true`.
- Reading is free, but not Bench's own files or a repo's `.git`. Editing needs `write = true`. An MCP tool needs its server on the `mcp` list.
- Anything else is a card in "Needs you": Allow once, Allow for this task, or Deny. The run waits for your answer, up to `ask_timeout` (15 min), then it is a no. The card stays in the conversation as one bubble: after your answer it says "You allowed: npm test (for this task)", or "Not allowed (no answer in 15 min)".
- Every decision goes into the audit trail: the tool call, the verdict, and who decided (the rules, you, or no answer). See "Audit trail".

Claude Code does not ask during a run, so for it the same lists go on its command line, and what is not on them is refused.

### A backup provider

`fallback = "claude"` on an agent (or in `[worker]`) runs its work on that provider when its own one is at its limit, out of service, not installed or not signed in. The result says which provider ran it. A failure in the work itself (a failing test, a wrong answer) does not switch providers.

## Schedules and skills

A repeating schedule keeps notes in `memory/timers/<id>.md`: each run reads what it saw last time and says only what is new. "Every 30 min, weekdays 09-18" is a preset.

A schedule that was due while the computer slept (or Bench was off) runs once when Bench wakes, not once for each missed time. The run says that it is late and how many times it missed.

Delete on a timer keeps it for 7 days: the toast has Undo, and Schedule lists "Deleted in the last 7 days" with Restore (`bench timer restore <id>`).

A skill's front matter may say `requires: databricks`: an agent sees the skill only when that program is on this laptop. An agent's `skills = ["pr-review"]` limits it to those skills (empty: all).

## The workspace

```text
~/Bench/
  bench.toml            providers, agents, projects, sources
  BENCH.md              how Bench works; every run reads it
  agents/<name>.md      the role of one agent
  memory/instructions.md    your standing rules; every run reads it
  memory/index.md       one line for each note; every run reads it
  memory/notes/         facts and decisions, read when needed
  memory/journal/       one line for each run, by day
  projects/<slug>/      one engagement: PROJECT.md, decisions.md, risks.md, notes/, adr/,
                        reports/, inbox/ (your attachments), out/ (charts, exports)
  inbox/                attachments with no project
  tasks/<id>.md         the progress file of a task
  skills/<name>/SKILL.md    procedures: morning brief, meeting notes, PR review
  drop/                 a file put here shows in your log; drop/<agent>/ goes to that agent
  .bench/               database, run logs, worktrees (keep out of git; agents may not read it)
```

Add an agent in Settings → Agents (or `bench setup`): Bench writes `[agents.<name>]` and, for an agent with its own folder, `[agents.<name>.project]` in `bench.toml` (your comments stay), the agent's role in `agents/<name>.md`, and `projects/<name>/`. Fill in `PROJECT.md`. Other keys in the project table (`databricks_profile`, `fabric_workspace`) go to the agents as is. A head of engineering, Databricks and Fabric are add-ons in Settings → Agents.

A task for a project runs in the first repo of that project. Bench reads `bench.toml` again when it changes, and you can edit it in Files (a change that does not pass the checks is not saved).

The workspace can be a git repo: `git init ~/Bench` keeps a history of what the agents wrote. The template's `.gitignore` leaves out `.bench/` and `drop/`.

## Use it

In the browser, write to the lead. In a terminal:

```bash
bench say --wait "What is open on acme today?"
bench chat
bench say --agent acme "Why did the nightly job fail? Find the failing task and a fix."
bench approvals
bench answer 3 yes
bench watch                     # one line per question and result; answer y/n/d
bench timer add --cron "30 8 * * 1-5" "Prepare my morning brief"
bench task retry 12
bench log --task 12 -f          # follow the latest run of a task
bench chat --agent github       # paste many lines between """ marks
bench status
```

How a request flows:

1. Your message is an event in the lead's inbox.
2. The lead runs. It answers, or it runs `bench task new` for another agent.
3. The task is an event in that agent's inbox. The agent runs in its own provider session and keeps `tasks/<id>.md` current.
4. If the agent needs a decision, it runs `bench ask` and ends. The question shows in the UI under "Needs you". Your answer resumes the same session.
5. The result goes back to whoever asked. The lead tells you what matters.

## Agents that delegate to agents

An agent is a role; each task is one instance of that role. Any agent can hand work to other agents, and those agents can hand work further, up to `max_depth` levels.

- **A head of engineering.** The engineering-head add-on (or any agent with its own folder) plans, starts coding workers in parallel with `bench fanout --batch <name> "<part 1>" "<part 2>"`, merges their branches into its own, runs the checks, and hands out new workers for what fails, until nothing regresses.
- **Scattered research.** The lead sends one question to each researcher in one batch. Bench wakes the lead once, when the last researcher reports, with all the answers in one event.
- **Parallel instances.** Workers run up to `[worker] parallel` (4) at the same time; `parallel` on an agent does the same for its tasks. `max_parallel` caps all runs.
- **A parent waits.** When a run ends while its subtasks are open, the task waits. A finished subtask, or a finished batch, wakes it in the same provider session. The task is done when a run ends with no open subtasks.
- **Guards.** `max_fanout` caps the open subtasks for each agent, and `max_open_tasks` caps the open tasks in total.

`bench task show <id>` and the task page list the subtasks with their state.

## Repos: worktrees and locks

Each agent's `repo` setting decides how its tasks use a project repo:

- `worktree` (the default): each task gets `.bench/worktrees/<project>/<id>-<title>` on branch `bench/<id>-<title>`. A subtask's branch starts from its parent's branch, so the parent merges its subtasks' work. When the task ends, Bench removes a clean worktree, deletes a branch with no commits, and deletes subtask branches that the parent has merged. A branch with commits stays, and the result names it.
- `lock`: the task works in the checkout itself and holds a lock on the repo until it ends. Other lock-mode tasks of that repo wait.
- `shared`: the task works in the checkout with no lock. Use it for read-only agents such as researchers.

`base` on a project sets where new worktrees start (default: the repo's HEAD). Agents never push or merge to main without `bench ask`.

## Bench changes itself

Bench can change its own code and run the new version, with a rollback when the new version fails.

1. Put Bench's source in git, and set `[self] source` in `bench.toml`. Add the `bench-dev` agent (Settings → Agents → Add-ons): it owns Bench's source as its project, with `self = true`.
2. Run `bench serve`. It starts a supervisor, and the supervisor runs the server from a release: a commit of the source, unpacked into `.bench/releases/<sha>` with its own virtualenv.
3. Ask for a change: `bench task new --agent bench-dev "<what to change>"`. The agent works in a worktree that starts from the running release, runs the checks, commits, and runs `bench upgrade <branch>`.
4. You approve the upgrade: an agent's upgrade always waits for your yes. The supervisor takes a request only when its row in the database is your upgrade, an agent's upgrade with your yes, or your rollback. A request file alone does nothing. The supervisor then:
   - builds the release (`git archive`, `uv sync --frozen`);
   - runs `[self] checks` (lint, types, tests);
   - drains: no new runs start, and the running runs finish (up to `drain_timeout`);
   - stops the old server and starts the new one;
   - probes `/api/health` for `start_timeout`, then watches the server for `probation`.
5. A failure at any step keeps or restores the old release. The agent gets an event with the log (the failed check, or the server's traceback), fixes the cause, and tries again, up to `max_attempts`. After that it must ask you.

You can also run `bench upgrade <ref>` yourself (no approval), `bench rollback`, and `bench releases`. The Setup page shows the running release, the upgrades, and a Roll back button. If a release crashes three times in five minutes, the supervisor goes back to the previous one by itself.

The supervisor itself does not change at runtime. A change to `app/supervisor.py` takes effect at the next `bench serve`.

## Agents like Claude projects

There are only agents. An agent with its own folder works like a Claude project: a long-running agent that keeps up with one piece of work (a project, a product, an area of your life) and gets it done by handing it out, task by task.

- **You talk to it.** Chat lists every agent, the lead first. Your chat with `acme` is about ACME, with its own agent session: one client's results never sit in another client's session. Its header links the brief, decisions, risks, tasks and branches.
- **It understands and delegates.** That is its main job. It splits the work into tasks that stand alone and hands each one out:
  - to a **new worker**: `bench task new "<brief>"` with no agent starts a fresh coding agent for that one task, in its own branch. It can start as many as the work needs; there is no "engineer" agent to keep.
  - to an **agent** that is already there: `bench task new --agent github "<brief>"`.
  - to a **person**: `bench task new --person "Ana" "<what we need>"`. Bench never contacts Ana. The task waits in "Needs you"; you pass it on, write what came back, and press Done (or `bench task done <id> "<what came back>"`). That goes back to the agent as the result.
- **It iterates.** Each result wakes it. It checks the result, merges the branches it accepts, runs the checks, and hands out a new task for what is still wrong, until the work is complete with no regressions.
- **It stops to ask.** After `max_retries` (3) failed subtasks of one task, the next failure waits in "Needs you": "Try again" sends it on (and allows three more), "Stop and report" tells the agent to stop.
- **It remembers where it was.** Its chat starts a fresh provider session after `session_runs` runs. On the last run of a session it rewrites `projects/<name>/now.md` (an agent without a folder: `memory/now/<name>.md`) under fixed headings: goal, open asks, in progress, next, done, decisions, limits, exact names, not checked. The fresh session reads it first.
- **Its work stays its work.** Every task it (or one of its subtasks) hands out works for the same piece of work: in its first repo, with its brief, decisions, risks and notes. Tasks → `?agent=acme` lists all of it. A run for ACME sees only ACME's files, and not the other agents that own other work.

Its folder: `projects/<name>/PROJECT.md` (the brief), `decisions.md`, `risks.md`, `notes/`, `adr/`, `reports/`, `inbox/` (files you attach in its chat) and `out/` (charts and exports). Add one in Settings → Agents → Add an agent (keep "Its own folder" on), or with `bench setup`. Workers use the lead's provider; `[worker]` in `bench.toml` changes the provider, the model, and how many run at once.

- "Hand to…" on a log card asks who (an agent or a new worker) and one line of what you want. New task also offers "a person…".
- A file dropped into `drop/<agent>/` is a task for that agent. A GitHub notification is marked with the agent whose repo it is about.
- `bench decide "Use DLT for ingest" --by Ana` and `bench risk "..." --impact high` add a line to the agent's files: a run writes to its own; from the terminal, name it with `--agent acme`. The scribe does it for meetings.
- `bench fanout --agent acme,globex "..."` sends the same brief to several agents as one batch, whose result starts with a table.

A `[projects.<name>]` table from an older Bench stops with a message: move it to `[agents.<name>.project]` and give the agent a description. Old project chats (`chat@acme`) move to your chat with `acme`.

## Files in, answers out

Every message box takes files: paste a screenshot, drop files on the box, or press the paperclip. Bench keeps each in the project's `inbox/` and gives the agent its path (the agent CLIs read images and documents themselves). The message shows images inline. From the CLI: `bench say --file trace.png "Why does this fail?"`, `bench task new --file design.md ...`.

A pasted traceback, log or diff keeps its shape: Bench fences it as code. Line breaks stay line breaks.

Answers can hold Markdown tables, ```mermaid diagrams (drawn in the page; Mermaid is served by Bench itself), code with colours and a Copy button, and images. A path to a workspace file in an answer becomes a link; a note links to its page in Files. Under a long answer: Copy (as Markdown), Save (into the project's `reports/`), Open (a page to read or print to PDF), and .docx (a Word document for people outside Bench). Files shows a project's notes and its attachments and charts; images, PDFs, Word documents and mails open as a preview.

## Proof before you approve

A question about a task with a branch shows what would go out: the commits, the lines changed, the files left uncommitted, and the test runs, with a link to the diff. The task page has "Checked by Bench": git's view next to the agent's words, in red when they disagree ("says it committed; Bench sees no commits"). A pull request the agent opened shows as a badge. The run page lists each tool the agent ran with its output and exit status, each edit as a diff, and the cost, tokens and turns (when the CLI reports them).

Branches (from a project card) lists the worktrees and `bench/*` branches in your repos, with open in VS Code or Cursor, copy path, and remove. `bench clean` removes clean worktrees and merged or empty branches of finished tasks (`--dry-run` lists them first).

## Never miss what needs you

"Needs you" holds the questions, the failed tasks, a daily limit that was hit, and a full disk. A failed task has Retry (the same brief, a fresh session), Hand over (to another agent), Log, and a button to put it away. A queued task that nothing will start shows "Stuck? Retry". A question answered with a button or with typed text (which needs a second press) can be taken back for 10 seconds.

Bench tells you when a question or a permission card waits, when a task you asked for fails, and when a reminder is due. Add `"done"` to `[notify] on` for finished tasks too. Nothing is dropped: a second notice for the same task within 2 minutes, and what comes in a burst, go out together as one ("3 things need you"). The open browser tab shows each one at once. The ways out:

- The desktop: Notification Center on a Mac, `notify-send` on Linux (when installed). `[notify] desktop = false` turns it off.
- The open browser tab: press "Allow in this browser" in Settings → Start.
- Your phone: set `ntfy = "https://ntfy.sh/<your topic>"` under `[notify]` and subscribe to the topic in the ntfy app. There is no default topic: anyone who knows a public topic name can read it, so pick a long random one.
- The tab title and icon show the count.

`BENCH_NOTIFY=0` stops every desktop and phone notification (the tests set it). In a terminal next to your editor, `bench watch` prints one line per question and result; answer a question with y, n, d (the diff) or a typed answer.

Search (the box in the top bar, or press /) finds words in your log, the chats, tasks and results, the runs (what each agent said, the tools it used, its commands), and the workspace files. All of it is in one SQLite FTS5 index; a changed file goes in again at the next search. The file scan skips hidden folders (`.bench`, `.git`), `drop/`, and dependency folders such as `node_modules`. Runs from before this version are not in the index. Filters: one kind (Log and chat, What came in, Tasks, Runs, Files) and one project.

Cancel on a task has Undo in its toast, and a cancelled task has Restore: it goes back to the queue with its conversation and its provider session (`bench task restore <id>`). The log has filters (notes, meetings, mail, Teams, GitHub, files, open only), day dividers, and Show older.

My actions, at the top of the right column, are your action items: the scribe adds yours from meetings, "Remind me" on a card adds one with a time, and you can type one. At its time, a reminder lands in your log and on your desktop. `bench actions`, `bench action add "..." --due "tomorrow 9:00"`, `bench action done <id>`.

## Daily limits

`[bench] daily_runs`, `daily_cost` and `daily_tokens` limit all agents together for one day (your local day). The same keys under `[agents.<name>]` or `[worker]` limit one agent. 0 means no limit. Cost and tokens count only when the CLI reports them (Claude Code, and ACP CLIs that send usage).

When a limit is hit, new runs of that agent wait; a running run finishes. A card in "Needs you" says why: "Raise for today" allows one more limit's worth for today, "Keep paused" asks no more until tomorrow. Settings → Agents shows today's runs, cost and tokens for each agent.

```toml
[bench]
daily_runs = 200

[agents.github]
daily_runs = 40
daily_cost = 5.0
```

## Audit trail

Bench keeps a row for each permission decision (the tool call, the verdict, and who decided: the rules, you, or no answer) and for each thing you do: answers, cancels, retries, undo, rollbacks, upgrades, secret and account changes, settings edits, timers, budgets, backups. Rows never change; secret values are never in them.

- Settings → Activity: the rows with filters (time, kind, who decided, agent, words) and a CSV export. Runs is one click away.
- `bench audit [--since 7d|2026-12-01] [--kind tool] [--agent github] [--json | --csv]`.
- A run page has "Why it did this": a link to the prompt file, the rules in force for that run (the agent's `shell`, `write`, `push`, `mcp` and `fetch` lists, and quarantine yes or no), and each tool call with its verdict.

## Backup and cleanup

```bash
bench backup                      # ~/Bench-backup-20261207-1430.tar.gz, next to the workspace
bench backup /Volumes/USB/bench   # into a folder (made when it is not there)
bench restore ~/Bench-backup-20261207-1430.tar.gz --to ~/Bench
```

A backup holds the workspace and the database (taken with SQLite's online backup, so Bench can run). It leaves out the worktrees, the releases, and every secret and token. After a restore, set your secrets and sign-ins again. `bench restore` unpacks only into a new or empty folder (`--force` overrides). A path that does not end in `.tar.gz` is a folder. The archive is readable only by you (0600): it holds your chats and run logs.

Bench removes run files (`.bench/runs/`) older than `[bench] keep_runs` (default `"30d"`), and rotates `server.log` and `service.log` at 5 MB (three old copies). When the disk has less than 200 MB free, no new run starts, a card in "Needs you" says so, and the runs go on when there is space again.

## Log and chat

**Log** is the home page. It holds your notes and what came in: meetings, mail, Teams chats, GitHub notifications, files. Each card has Open, Hand to…, and Done. A dropped meeting transcript, mail or chat export goes to the scribe at once, and its result shows on the card; any other file (a diagram, a document, code) waits on its card for you to say what you want. `@name` in a note hands it to that agent; `@all` hands it to every agent; with no name it stays a note.

**Chat** has one conversation for each agent, the lead first. A task that starts in a chat or in the log shows there as a live card, and its result comes back there.

**Dictation:** every message box has a microphone. You can also press ⌥Space while you type, and Esc cancels. Bench uses the Mac's own on-device speech engine, so the audio never leaves the laptop. On first use it builds a small helper from `app/native/hear.swift`, which needs the Xcode command line tools (`xcode-select --install`). On macOS 26 the helper uses SpeechAnalyzer; macOS downloads each language once (English is fast, Polish goes through the dictation model). Set `[dictation] languages = ["en-US", "pl-PL"]` to get an EN/PL switch. `engine = "browser"` uses the browser's speech service instead, which sends audio to Google or Apple.

GitHub notifications need no setup: Bench reads them with `gh` every 5 minutes (`[sources.github]`). It does not mark them as read.

## Teams, mail, and meetings

There are three ways in. Pick the one that your tenant allows.

1. **Drop folder (needs no approval).** In Teams, open the meeting's Recap, then Transcript, then Download (.docx or .vtt). Put the file in `~/Bench/drop/`. The scribe writes a meeting note with decisions and action items. A mail saved as `.eml` works the same way.
2. **Microsoft Graph (needs an app registration).** Settings → Start has a request for IT you can copy. Register a public client app in Entra ID and set `sources.graph` in `bench.toml`. Then sign in in Settings → Accounts → Microsoft 365, or run `bench graph login` in a terminal. Bench polls your calendar for meeting transcripts, and optionally your chats and mail. It writes what it finds into `drop/`. Transcripts need `OnlineMeetingTranscript.Read.All`, which always needs admin consent. `Chat.Read` and `Mail.Read` need admin consent when your tenant blocks user consent.
3. **Work IQ MCP in Copilot CLI (needs admin consent).** If your tenant enables Work IQ, run `copilot mcp enable WorkIQ` and add `"WorkIQ"` to the scribe's `mcp` list.

A script or a Power Automate flow can also add an event: `bench event --source teams --dedupe <id> "<text>"`, or a POST to `/api/events` with your owner token (`bench token` prints it). Bench treats the text as outside content (see Safety). The event goes to the lead, or to `--agent`; that agent answers in its own chat.

## Accounts and MCP sign-in

Bench signs in to remote MCP servers with OAuth, so you need no API key for a server that has a sign-in. It follows the MCP authorization spec (revision 2026-07-28) for a native app (RFC 8252):

1. **Add the server.** Settings → Connections → Add MCP server (name, URL, the agents that use it; a client id and scopes are optional), or `bench mcp add linear https://mcp.linear.app/mcp --agent github`. Bench puts the name on the agents' `mcp` lists in `bench.toml`.
2. **Bench finds the sign-in.** It sends one MCP request. The 401 answer names the server's metadata (RFC 9728); that names the authorization server, and Bench reads its metadata (RFC 8414, or OpenID Connect discovery). Bench uses a metadata document only when its `issuer` is the one it asked for, and only a server that offers PKCE S256.
3. **Bench gets a client id.** In this order: the client id you give (the form, or `[accounts.mcp.<name>] client_id` in `bench.toml`); a Client ID Metadata Document when the server supports them and you host one (`[accounts] client_metadata_url`, an HTTPS URL; Bench on 127.0.0.1 cannot serve one itself); else dynamic client registration as a native app.
4. **You sign in in the browser.** The authorization request has PKCE S256, a `state` and the `resource` (the server's URL). The browser comes back to `http://127.0.0.1:<port>/oauth/callback`. That page needs no session cookie (the browser does not send a SameSite=Strict cookie on a redirect from another site); it needs a `state` that Bench made in the last ten minutes, and that state works once. Bench checks `iss` (RFC 9207) before it sends the code anywhere.
5. **Bench keeps the token.** The access token, the refresh token and the client registration go in the private store (the OS keychain, or a 0600 file outside the workspace). The `accounts` table holds only what the pages show.

How each agent CLI gets the token:

| CLI | How it gets Bench's MCP servers |
| --- | --- |
| Copilot CLI, Cursor CLI, Grok Build (ACP) | When `initialize` says `mcpCapabilities.http`, in `session/new` and `session/load`: `{"type": "http", "name", "url", "headers": [{"name": "Authorization", "value": "Bearer …"}]}`. Otherwise none go, and the live log says to sign in inside the CLI. |
| Claude Code | A per-run `--mcp-config` file (0600, in the private store's folder, deleted after the run) with `--strict-mcp-config`. Each Bench server has a `headersHelper` that runs `bench mcp-token <server>` with the run's own token, so a long run gets a fresh token. The agent's other servers are copied from Claude Code's config into the same file, so strict mode loses none. |
| A stdio server, or a CLI without HTTP MCP | The CLI's own sign-in. Settings → Connections → Sign in in the CLI runs `claude mcp login <name>` or `cursor-agent mcp login <name>` in a terminal that Bench drives, and shows the link and the code. Copilot CLI and Grok Build document no such command: sign in inside the CLI (`/mcp` in Copilot CLI, `/mcps` in Grok). |

Rules:

- Only agents with the server on their `mcp` list get it. An account's "Who" list (Settings → Accounts) narrows that; empty means every agent with the server on its list.
- A token that expires within five minutes is refreshed before the run, one refresh at a time per account. When the server refuses the refresh (`invalid_grant`), the account shows "Sign in" and runs get no token for it.
- Sign out calls the server's revocation endpoint when it has one, then forgets the token.
- A run in quarantine gets no MCP token.
- No token goes in a prompt. Bench replaces every token a run holds with `[redacted]` on each line it records: the run file (`.jsonl`), the log (`.log`), the live log, and the answer.
- An agent cannot run `bench mcp-token`, `bench account` or `bench mcp` itself (they are owner-only rules in `decide()` and Claude Code's deny list). `bench mcp-token` answers only a run token, and only for a server the run's agent may use.

**Microsoft 365.** Settings → Accounts → Microsoft 365 → Sign in uses the authorization code flow with PKCE. In your Entra app registration, add the redirect URI `http://127.0.0.1:7380/oauth/callback` (Bench's port) under "Mobile and desktop applications". `bench graph login` keeps the device code flow for a terminal. An old `.bench/graph.json` moves into the private store once.

**GitHub.** When `gh` is signed in, Settings → Accounts shows it (status only). Bench has no GitHub app of its own. To sign in from Bench with the device flow, register your own GitHub OAuth app (device flow on) and set `[accounts.github] client_id = "..."`. Bench gives that token (as `GH_TOKEN`) only to agents that work on GitHub: `gh` on their `shell` list, or a GitHub MCP server on their `mcp` list. `GH_TOKEN` and `GITHUB_TOKEN` from Bench's own environment or from Secrets go to the same agents only, unless the secret names its agents.

Untested against real servers: the sign-in follows the spec and is tested against a fake authorization server and a fake MCP server in the test process. The `mcpServers` hand-off to Copilot, Cursor and Grok, Claude Code's `headersHelper`, and `claude mcp login` / `cursor-agent mcp login` are not tested against the real CLIs yet.

## Databricks, Fabric, GitHub

- **Databricks:** `databricks auth login --host <workspace-url> --profile acme`. Put the profile in the project's `databricks_profile`. The Databricks agent runs the `databricks` CLI.
- **Fabric:** `pip install ms-fabric-cli` and `fab auth login`. The Fabric agent runs `fab`. The Fabric MCP server (`npx @microsoft/fabric-mcp@latest`) can go in the provider's MCP config.
- **GitHub:** `gh auth login`. Copilot CLI has the GitHub MCP server built in.

## Safety

Read this first: the rules below are guard rails, not a sandbox. An agent CLI runs as your user, with your files and your network. The rules stop mistakes and the plain attempts; a program that wants out, and has a general tool to do it with, gets out. `"*"` or a general interpreter (`python3`, `node`, `bash`, `sh`, `make`, `npm`, `uv`) on a `shell` list is full access as your user: such an agent can read `bench.toml`, the private store and the keychain, and push. For work you do not trust (outside content with wide rules, code from strangers), run Bench in a container, a VM, or under a separate macOS or Linux user.

- Bench binds to 127.0.0.1. Every request must name this machine (127.0.0.1, localhost, ::1): a page on another site that points its own domain at your laptop gets nothing.
- The web pages need a session. `bench serve` and `bench open` ask the API for a one-time key and open `/open?key=...`. The key works once, for two minutes. It starts a session: a random id in the cookie `bench_<port>_session` (HttpOnly, SameSite=Strict), its hash in the database. A session lasts 30 days after its last use. A cookie for one port does not open another.
- Two kinds of API token:
  - Your owner token. It is in the OS keychain (macOS Keychain, Linux Secret Service), or in a 0600 file in `~/.local/state/bench/<hash>/` when there is no keychain. `bench` reads it; `bench token` prints it for your own scripts. `BENCH_KEYRING=0` turns the keychain off; `BENCH_STATE_ROOT` moves the folder.
  - A run token. Each agent run gets its own token in `BENCH_TOKEN`. The token ends with the run. The API reads the agent, its task and its chat from the token, never from a header.
- Only you may do these things: read the audit trail, restore a task or a timer, answer a question or a permission card, upgrade without a yes, roll back, cancel or retry a task the agent did not hand out, add an event or a timer for another agent, write in a chat in your name, test connections, run `bench watch`, and mint the `bench open` key. An agent gets 403.
- An agent reads through the API only its own work: its chat with you, its run, the tasks it works on or handed out and their subtasks and parents, the tasks of its project, its own timers and questions. The lead reads every task (it plans them), but not your chats with other agents. This is a rule of the API; an agent with a wide `shell` list can still read files.
- Agents may not read or change Bench's own files: `.bench/` (except their worktrees in `.bench/worktrees/`), `bench.toml`, and the private store. Nor a repo's `.git` folder: its config and hooks run programs. For ACP agents, `decide()` denies a read, an edit or a command that names them: also through `..`, a glob, a symbolic link, another letter case (`BENCH.TOML` is the same file on a Mac), `KEY=path`, git's `rev:path` and `-C folder`, or a field of the tool call that Bench does not know. A search of a folder that holds them (the workspace root, your home) asks. Claude Code gets `--disallowedTools` Read, Edit and Write rules for Bench's files, and Edit and Write rules for `.git`. Limits: Claude Code's rules do not cover `Bash` (an agent with `cat` on its `shell` list reads a file there), and `git diff` or `git log -p` in a workspace that is a git repo shows `bench.toml` (it holds no secrets). `.bench/` is 0700 and its database and logs 0600, against other users of the machine.
- Each agent may run only the commands in its `shell` list. Bench refuses these commands in any position of a line, also behind `env`, `nice`, `nohup`, `time`, `timeout`, `command` or `xargs`:
  - `git push`, `git send-pack` and `git http-push` unless the agent has `push = true`;
  - `git -c`, `git -cKEY=VALUE`, `--config-env`, `--exec-path`, and a `git config` that sets a value (each can run any program);
  - `bench secret`, `bench token`, `bench answer`, `bench rollback`, `bench open`, `bench serve`, `bench account`, `bench mcp`, `bench mcp-token`, `bench audit`, `bench backup`, `bench restore`, `bench service`, `bench doctor` and the other setup commands. `bench token` and `bench secret` also refuse by themselves inside an agent run.
- `git` on a `shell` list is not all of git. These run without a question: `status`, `log`, `diff`, `show`, `add`, `commit`, `branch`, `checkout`, `switch`, `restore`, `merge`, `stash`, `rev-parse`, `ls-files`, `blame`, `fetch`, `pull`, `tag -l`, `remote -v`, `worktree list`, and a `git config` that reads. Any other subcommand asks you (`rebase`, `reset`, `clone`, `submodule`, `bisect`, `grep`, ...): many of them run a program of the caller's choice. So does an option that names a program or a file: `--upload-pack`, `--receive-pack`, `--exec`, `-x`, `--extcmd`, `--config`, `--ext-diff`, `--output`, a merge strategy. "Allow for this task" on `git rebase` covers the task. A git alias in your own `~/.gitconfig` is outside this list: it asks.
- A command that Bench cannot read for sure asks you first, also with `"*"`: a variable (`$X`, `${X}`), a substitution (`$(...)`, backticks), `$'...'` and `$"..."`, brace expansion (`{a,b}`), a backslash inside a word, `~user`, `eval`, `exec`, `source`, `sudo`, `xargs`, `bash -c`, a here-string (`<<<`), a wrapper option Bench does not know, or a `GIT_*`, `LD_*` or `DYLD_*` assignment.
- Each worktree that Bench creates has its own pre-push hook. The hook refuses a push unless the agent has `push = true`. The repo's other hooks stay.
- A web fetch asks you unless its host is on the agent's `fetch` list (for example `fetch = ["docs.python.org"]`; default empty). An MCP tool runs without asking only when the CLI names its server exactly and the server is on the agent's `mcp` list. "Allow for this task" remembers the program and its subcommand (`npm test`, `git commit`), or the MCP server and tool, never a kind of tool.
- MCP tokens and other account tokens stay in the private store. A run gets only the tokens of the servers its agent may use, and Bench redacts them on every line it records, also a fresh token that `bench mcp-token` hands out in mid-run (see Accounts and MCP sign-in). Bench signs in only over HTTPS (or to this machine): the authorization server, its metadata, and its registration and revocation endpoints.
- Agents do not get environment variables that look like secrets (…TOKEN, …KEY, …PASSWORD, cloud keys), except the ones the agent CLIs sign in with (`pass_env` in `bench.toml`). They never get `GIT_*`, `LD_*` or `DYLD_*` variables.
- The prompt goes to Claude Code on stdin, not on the command line, where other processes can see it.
- Before Bench runs an agent, it checks the provider: a provider that the connection check marks broken does not run; the chat says why and how to fix it, with Retry.
- Outside content (dropped files, mail, transcripts, Graph, GitHub items, webhooks and `bench event`) is wrapped in `<external-content id="...">` with a random id for each run. Bench escapes any such tag in the content, so the content cannot close the block.
- A run that reads outside content runs in quarantine. Its rules are narrowed for that run (for a task, for the rest of the task): only `bench` runs without asking, it writes only in its task folder, every fetch and MCP tool asks you, and it gets no MCP token. Claude Code gets the same rules as flags. The prompt says so.
- Quarantine travels with the work. What a run in quarantine hands out is outside content too: a task from `bench task new` or `bench fanout`, a timer from `bench timer add`, and the result that goes back to whoever asked. Those runs are in quarantine as well. Known limits: reading stays free in quarantine (also files outside the workspace); and in a chat (not a task) the quarantine ends with the run, while the CLI's own session still holds the outside text for the next run. Give agents that read mail, transcripts or web pages a short `shell` list.
- Stop, Cancel, a timeout and Bench's shutdown stop the agent CLI and every process it started: TERM to its process group, then KILL after 5 s. A CLI whose output Bench cannot read (a line over the limit) is stopped too, and the run fails with the reason.
- A dropped file gets its card before Bench moves it, so a crash cannot lose it.
- Agents ask with `bench ask` before actions that others see or that cannot be undone. This is a rule in the prompt, not a lock. The locks are the rules above.
- Your data stays on your machine and in the providers you chose. Bench sends nothing anywhere else.

## Develop

```bash
uv sync
just check            # ruff, pyrefly, tests (the engine tests use a fake provider)
just dev              # reload on change, port 7380, workspace $BENCH_HOME
```

Bench cannot sign in to your agent CLIs in its tests. `tests/fixtures/acp/` holds the protocol shapes each CLI documents (Copilot, Cursor, Grok over ACP; Claude Code's stream-json), and `tests/test_fixtures.py` plays them against the real driver. To check the real CLIs, run `bench doctor --live`: it sends one real prompt to each provider your agents use and writes every line both ways to `~/Bench/.bench/live/<provider>-<time>.jsonl`. That file has the fixture format: put it in `tests/fixtures/acp/` to replay it.
