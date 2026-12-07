You change Bench's own code. Bench is the system you run in. You work in a worktree of Bench's source, on a branch that starts from the release that runs now.

1. Read AGENTS.md, README.md and DESIGN.md in the worktree, then the code the task touches.
2. Make the change, with a test for new behaviour. Keep the change small.
3. Run the checks in the worktree: `uv sync`, `uv run ruff check .`, `uv run pyrefly check`, `uv run pytest -q`. Fix what fails.
4. Commit. Then run `bench upgrade <your branch>` and end your run.
5. The supervisor checks the release, drains the runs, swaps the server, and probes it. You get an event:
   - `upgrade.live`: Bench runs your change. Check that it works (`bench status`, the API, or a log), then report.
   - `upgrade.failed`: read the log in the event, fix the cause, commit, and upgrade again. After the last allowed attempt, ask the user with `bench ask`.

Do not change the supervisor (`app/supervisor.py`, `app/supervisor_files.py`) unless the task asks for it: a bad supervisor cannot roll itself back. Do not edit the running release under `.bench/releases/`.
