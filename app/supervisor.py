"""The supervisor: `bench serve` runs it, and it runs the Bench server as a child process.

The server runs from a release: a commit of Bench's own source, unpacked into
`.bench/releases/<sha>` with its own virtualenv. "installed" is the code `bench` was installed
from. An upgrade goes through five steps, and any failure keeps or restores the old release:

1. build: `git archive` the commit, `uv sync --frozen`;
2. check: run the `[self] checks` (lint, types, tests) in the release folder;
3. drain: write `.bench/supervisor/drain`; the server starts no new run; wait for the runs to end;
4. swap: stop the old server, start the new one;
5. probe: the new server must answer `/api/health` within `start_timeout` and stay up for
   `probation`. If not, the old release starts again.

Each step writes a note that the server turns into a message and, for an agent's upgrade, an
event for that agent: a failure comes back with the log, so the agent can fix it and try again.
The supervisor also restarts a server that crashes, and rolls back after three crashes in five
minutes of a release that has a previous one.

A request file alone does nothing: an agent could write one. The supervisor runs an upgrade or
a rollback only when its row in the database says so (`approved`): an upgrade you asked for,
or one an agent asked for that you answered yes; a rollback you asked for. Each row runs once.
"""

import io
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from stario.json import loads

from app.supervisor_files import load_release, save_release, take_requests, write_note
from app.workspace import Workspace, WorkspaceError

KEEP_RELEASES = 5
ROLLBACK = "(rollback)"  # the ref of an upgrades row that stands for your rollback


def short(release: str) -> str:
    """A commit as 8 characters; 'installed' stays whole."""
    return release[:8] if len(release) == 40 else release


LOG_TAIL = 60


class StepFailed(Exception):
    """A step of an upgrade failed; the message is what the agent needs to fix it."""


@dataclass
class Supervisor:
    ws: Workspace
    port: str
    env: dict[str, str]
    say: Any = print
    child: subprocess.Popen[bytes] | None = None
    child_release: str = ""
    log_offset: int = 0
    crashes: deque[float] = field(default_factory=lambda: deque(maxlen=10))
    stopping: bool = False
    handled: set[int] = field(default_factory=set)  # upgrade rows already run

    # Paths -------------------------------------------------------------------------

    @property
    def root(self) -> Path:
        return self.ws.supervisor_dir

    @property
    def releases(self) -> Path:
        return self.ws.state / "releases"

    @property
    def log_path(self) -> Path:
        return self.ws.state / "logs" / "server.log"

    def source(self) -> Path | None:
        try:
            return self.ws.settings().self_.source
        except WorkspaceError:
            return None

    # The child ---------------------------------------------------------------------

    def python_for(self, release: str) -> tuple[str, Path | None]:
        if release in ("", "installed"):
            return sys.executable, None
        folder = self.releases / release
        python = folder / ".venv" / "bin" / "python"
        if not python.exists():
            raise StepFailed(f"release {short(release)} is not built")
        return str(python), folder

    def start(self, release: str) -> None:
        python, folder = self.python_for(release)
        env = dict(self.env)
        env.update(
            STARIO_PORT=self.port,
            BENCH_HOME=str(self.ws.home),
            BENCH_RELEASE=release or "installed",
            BENCH_SUPERVISED="1",
        )
        env.pop("VIRTUAL_ENV", None)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        log = self.log_path.open("ab")
        self.log_offset = log.tell()
        log.write(
            f"\n--- supervisor: start release {release or 'installed'} at {time.ctime()}\n".encode()
        )
        log.flush()
        self.child = subprocess.Popen(
            [python, "-m", "app.main"],
            cwd=folder or self.ws.home,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
        )
        log.close()
        self.child_release = release or "installed"
        self.say(f"server: release {short(self.child_release)} (pid {self.child.pid})")

    def stop_child(self, grace: float = 15.0) -> None:
        if self.child is None or self.child.poll() is not None:
            self.child = None
            return
        self.child.send_signal(signal.SIGTERM)
        try:
            self.child.wait(grace)
        except subprocess.TimeoutExpired:
            self.child.kill()
            self.child.wait(5)
        self.child = None

    def log_tail(self, lines: int = LOG_TAIL) -> str:
        if not self.log_path.exists():
            return ""
        with self.log_path.open("rb") as f:
            f.seek(self.log_offset)
            text = f.read().decode(errors="replace")
        return "\n".join(text.splitlines()[-lines:])

    def health(self) -> dict[str, Any] | None:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/health",
            headers={"Authorization": f"Bearer {self.ws.token()}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=3) as r:
                value = loads(r.read())
        except urllib.error.URLError, OSError, ValueError:
            return None
        return cast(dict[str, Any], value) if isinstance(value, dict) else None

    def wait_healthy(self, timeout: float, probation: float) -> str:
        """'' when the child answers in time and stays up; else why it did not."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.child is None or self.child.poll() is not None:
                return f"the server exited with code {self.child.returncode if self.child else '?'}"
            if (h := self.health()) and h.get("ok"):
                break
            time.sleep(0.5)
        else:
            return f"the server did not answer /api/health within {int(timeout)} s"
        end = time.time() + probation
        while time.time() < end:
            if self.child is None or self.child.poll() is not None:
                return "the server exited during probation"
            time.sleep(0.5)
        if not (h := self.health()) or not h.get("ok"):
            return "the server stopped answering /api/health during probation"
        return ""

    # Releases ------------------------------------------------------------------------

    def build(self, source: Path, sha: str) -> Path:
        folder = self.releases / sha
        if (folder / ".venv" / "bin" / "python").exists() and (folder / ".built").exists():
            return folder
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)
        archive = subprocess.run(
            ["git", "-C", str(source), "archive", "--format=tar", sha],
            capture_output=True,
            timeout=120,
        )
        if archive.returncode != 0:
            raise StepFailed(
                f"git archive {short(sha)} failed: {archive.stderr.decode(errors='replace')[:500]}"
            )
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            tar.extractall(folder, filter="data")
        self.run_step(["uv", "sync", "--frozen"], folder, "uv sync --frozen", 900)
        (folder / ".built").write_text(sha)
        return folder

    def run_step(self, argv: list[str] | str, cwd: Path, name: str, timeout: float) -> None:
        env = {
            k: v
            for k, v in self.env.items()
            if not k.startswith(("BENCH_", "VIRTUAL_ENV", "STARIO_"))
        }
        env["BENCH_HOME"] = str(cwd / ".check-home")
        try:
            done = subprocess.run(
                argv,
                cwd=cwd,
                env=env,
                shell=isinstance(argv, str),
                capture_output=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as e:
            raise StepFailed(f"`{name}` took longer than {int(timeout)} s") from e
        if done.returncode != 0:
            out = (done.stdout + done.stderr).decode(errors="replace")
            tail = "\n".join(out.splitlines()[-LOG_TAIL:])
            raise StepFailed(f"`{name}` failed (exit {done.returncode}):\n\n```\n{tail}\n```")

    def prune(self, keep: set[str]) -> None:
        if not self.releases.is_dir():
            return
        folders = sorted(self.releases.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in folders[KEEP_RELEASES:]:
            if old.name not in keep:
                shutil.rmtree(old, ignore_errors=True)

    # Requests ---------------------------------------------------------------------------

    @property
    def db_path(self) -> Path:
        if path := self.env.get("DATABASE_PATH", ""):
            return Path(path)
        data_dir = self.env.get("PROJECT_DATA_DIR", "")
        return (Path(data_dir) if data_dir not in ("", ".") else self.ws.state) / "bench.sqlite3"

    def approved(self, req: dict[str, Any]) -> str:
        """'' when a row in the database stands behind this request; else why not."""
        upgrade = req.get("upgrade")
        if not isinstance(upgrade, int) or isinstance(upgrade, bool):
            return "no upgrade row"
        if upgrade in self.handled:
            return f"upgrade {upgrade} already ran"
        try:
            con = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=5)
            try:
                row = con.execute(
                    "SELECT u.ref, u.sha, u.status, u.requested_by, u.approval_id,"
                    " a.status, a.answer FROM upgrades u"
                    " LEFT JOIN approvals a ON a.id = u.approval_id WHERE u.id = ?",
                    (upgrade,),
                ).fetchone()
            finally:
                con.close()
        except sqlite3.Error as e:
            return f"cannot read the database: {e}"
        if row is None:
            return f"no upgrade {upgrade}"
        ref, sha, status, by, approval_id, asked, answer = row
        if status != "requested":
            return f"upgrade {upgrade} is {status}"
        if req.get("kind") == "rollback":
            ok = ref == ROLLBACK and by == "you" and approval_id is None
            return "" if ok else f"upgrade {upgrade} is not your rollback"
        if ref == ROLLBACK or sha != str(req.get("sha", "")):
            return f"upgrade {upgrade} is for another commit"
        if approval_id is None:
            return "" if by == "you" else f"upgrade {upgrade} has no yes"
        yes = asked == "answered" and str(answer or "").strip().lower().split(" ", 1)[0].rstrip(
            ".,!"
        ) in ("yes", "y", "ok", "approve", "approved", "go")
        return "" if yes else f"upgrade {upgrade} has no yes"

    def note(self, upgrade: int | None, status: str, sha: str = "", detail: str = "") -> None:
        payload: dict[str, Any] = {"status": status, "sha": sha, "detail": detail}
        if upgrade is not None:
            payload["upgrade"] = upgrade
        write_note(self.root, payload)
        what = f"upgrade {upgrade}" if upgrade is not None else "supervisor"
        first = detail.splitlines()[0][:120] if detail else ""
        self.say(f"{what}: {status} {short(sha)} {first}")

    def drain(self, timeout: float) -> None:
        flag = self.root / "drain"
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text(str(time.time()))
        deadline = time.time() + timeout
        while time.time() < deadline:
            h = self.health()
            if h is None or int(h.get("running", 0)) == 0:
                return
            time.sleep(1)
        self.say("drain timed out: running runs stop now and go back to the inbox")

    def undrain(self) -> None:
        (self.root / "drain").unlink(missing_ok=True)

    def swap(self, release: str, timeout: float, probation: float) -> str:
        """Stop the server, start `release`; on failure start the old one again. '' when live."""
        old = self.child_release
        self.stop_child()
        try:
            self.start(release)
        except StepFailed as e:
            self.start(old)
            return str(e)
        why = self.wait_healthy(timeout, probation)
        if why:
            tail = self.log_tail()
            self.stop_child()
            self.start(old)
            return f"{why}.\n\nServer log:\n\n```\n{tail}\n```"
        return ""

    def handle_upgrade(self, req: dict[str, Any]) -> None:
        upgrade = req.get("upgrade") if isinstance(req.get("upgrade"), int) else None
        sha = str(req.get("sha", ""))
        settings = self.ws.settings().self_
        source = settings.source
        if source is None or not sha:
            self.note(
                upgrade, "failed", sha, "self-upgrade is off: set [self] source in bench.toml"
            )
            return
        state = load_release(self.root)
        self.note(upgrade, "checking", sha)
        try:
            folder = self.build(source, sha)
            for check in settings.checks:
                self.run_step(check, folder, check, 900)
        except StepFailed as e:
            self.note(upgrade, "failed", sha, f"The new release did not pass its checks.\n\n{e}")
            return
        self.note(upgrade, "draining", sha)
        try:
            self.drain(settings.drain_timeout)
            self.note(upgrade, "starting", sha)
            why = self.swap(sha, settings.start_timeout, settings.probation)
        finally:
            self.undrain()
        if why:
            self.note(
                upgrade,
                "failed",
                sha,
                f"The new release did not start; the old one runs again.\n\n{why}",
            )
            return
        history = [*cast(list[str], state.get("history", [])), sha][-20:]
        save_release(
            self.root,
            {"current": sha, "previous": state.get("current", "installed"), "history": history},
        )
        self.prune({sha, str(state.get("current", ""))})
        self.note(upgrade, "live", sha)

    def handle_rollback(self) -> None:
        state = load_release(self.root)
        previous = str(state.get("previous", ""))
        if not previous or previous == self.child_release:
            self.note(None, "rollback", "", "Rollback: there is no previous release.")
            return
        self.drain(60)
        try:
            why = self.swap(previous, 60, 5)
        finally:
            self.undrain()
        if why:
            self.note(None, "rollback", previous, f"Rollback to {short(previous)} failed: {why}")
            return
        save_release(
            self.root, {**state, "current": previous, "previous": state.get("current", "")}
        )
        self.note(
            None, "rollback", previous, f"Rolled back: Bench runs release {short(previous)} again."
        )

    # Main loop ----------------------------------------------------------------------------

    def on_crash(self) -> None:
        code = self.child.returncode if self.child else None
        self.child = None
        now = time.time()
        self.crashes.append(now)
        recent = [t for t in self.crashes if now - t < 300]
        state = load_release(self.root)
        previous = str(state.get("previous", ""))
        tail = self.log_tail(30)
        if len(recent) >= 3 and previous and previous != self.child_release:
            bad = self.child_release
            self.start(previous)
            save_release(self.root, {**state, "current": previous, "previous": bad})
            self.crashes.clear()
            self.note(
                None,
                "rollback",
                previous,
                f"Release {short(bad)} crashed {len(recent)} times in 5 minutes; Bench runs {short(previous)} again.\n\n```\n{tail}\n```",
            )
            return
        self.say(f"server exited with code {code}; restarting")
        time.sleep(min(2 * len(recent), 10))
        self.start(self.child_release)

    def run(self) -> None:
        def stop(signum: int, frame: object) -> None:
            self.stopping = True

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        state = load_release(self.root)
        self.undrain()
        try:
            self.start(str(state.get("current", "installed")))
        except StepFailed:
            self.start("installed")
        while not self.stopping:
            if self.child is not None and self.child.poll() is not None:
                self.on_crash()
            for req in take_requests(self.root):
                kind = req.get("kind")
                if why := self.approved(req):
                    self.say(f"request refused: {why}")
                    continue
                self.handled.add(int(req["upgrade"]))
                try:
                    if kind == "upgrade":
                        self.handle_upgrade(req)
                    elif kind == "rollback":
                        self.handle_rollback()
                        self.note(int(req["upgrade"]), "rolled back")
                except (WorkspaceError, OSError, subprocess.SubprocessError) as e:
                    self.undrain()
                    upgrade = req.get("upgrade") if isinstance(req.get("upgrade"), int) else None
                    self.note(
                        upgrade, "failed", str(req.get("sha", "")), f"The supervisor failed: {e}"
                    )
                    if self.child is None:
                        self.start(str(load_release(self.root).get("current", "installed")))
            time.sleep(1)
        self.say("stopping")
        self.stop_child()
