"""`bench service install|uninstall|status`: run Bench in the background at login.

- macOS: a launchd agent, `~/Library/LaunchAgents/dev.bench.<id>.plist`.
- Linux (and WSL with systemd): a systemd user unit, `~/.config/systemd/user/bench-<id>.service`.

Both run `bench serve --no-open` for one workspace (`<id>` is a short hash of its path), start
it again when it fails, and write its output to `<workspace>/.bench/logs/service.log`. The
Settings page shows the server's own log in `.bench/logs/server.log`.

The unit carries what the server needs from your shell when you install it: the proxy and
certificate variables (README "Behind a corporate proxy") and where the private store is
(`KEEP_ENV`). A proxy URL may hold a password, so the file is written 0600. `BENCH_SERVICE=1`
makes `bench serve` exit 0 when another Bench already holds the workspace, so launchd and
systemd do not start it again in a loop.
"""

import hashlib
import os
import plistlib
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from app import system
from app.config import child_env
from app.keys import write_private

# Variables of your shell that the service needs too, when they are set.
KEEP_ENV = (
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "https_proxy",
    "http_proxy",
    "no_proxy",
    "NODE_EXTRA_CA_CERTS",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "UV_NATIVE_TLS",
    "BENCH_KEYRING",
    "BENCH_STATE_ROOT",
    "XDG_STATE_HOME",
)


class ServiceError(Exception):
    """Why the service cannot be installed here; the text says what to do."""


@dataclass(frozen=True, slots=True)
class Service:
    home: Path  # the workspace
    port: str
    user_home: Path
    os_kind: str  # macos | linux | wsl
    bench: tuple[str, ...]  # the command that runs `bench`
    path_env: str = ""
    keep_env: tuple[tuple[str, str], ...] = ()  # (name, value) of KEEP_ENV that are set

    @classmethod
    def here(cls, home: Path, port: str) -> Service:
        found = shutil.which("bench")
        bench = (found,) if found else (sys.executable, "-m", "app.cli")
        env = child_env()
        return cls(
            home.expanduser().resolve(),
            port,
            Path.home(),
            system.kind(),
            bench,
            env.get("PATH", "/usr/bin:/bin"),
            tuple((k, env[k]) for k in KEEP_ENV if env.get(k)),
        )

    @property
    def id(self) -> str:
        return hashlib.sha256(str(self.home).encode()).hexdigest()[:8]

    @property
    def label(self) -> str:
        return f"dev.bench.{self.id}"

    @property
    def unit(self) -> str:
        return f"bench-{self.id}.service"

    @property
    def log(self) -> Path:
        return self.home / ".bench" / "logs" / "service.log"

    @property
    def file(self) -> Path:
        if self.os_kind == "macos":
            return self.user_home / "Library" / "LaunchAgents" / f"{self.label}.plist"
        if self.os_kind in ("linux", "wsl"):
            return self.user_home / ".config" / "systemd" / "user" / self.unit
        raise ServiceError("bench service needs macOS (launchd) or Linux (systemd)")

    @property
    def argv(self) -> list[str]:
        return [*self.bench, "serve", "--no-open", "--port", self.port]

    def content(self) -> str:
        """The launchd plist or the systemd unit, as text."""
        env = {
            "BENCH_HOME": str(self.home),
            "BENCH_PORT": self.port,
            "PATH": self.path_env,
            "BENCH_SERVICE": "1",
            **dict(self.keep_env),
        }
        if self.os_kind == "macos":
            plist = {
                "Label": self.label,
                "ProgramArguments": self.argv,
                "EnvironmentVariables": env,
                "WorkingDirectory": str(self.home),
                "RunAtLoad": True,
                "KeepAlive": {"SuccessfulExit": False},
                "ThrottleInterval": 60,
                "StandardOutPath": str(self.log),
                "StandardErrorPath": str(self.log),
                "ProcessType": "Interactive",
            }
            return plistlib.dumps(plist).decode()
        command = " ".join(_quote(_unit(a)) for a in self.argv)
        home, log = _unit(str(self.home)), _unit(str(self.log))
        lines = [
            "[Unit]",
            f"Description=Bench for {home}",
            "After=network-online.target",
            "",
            "[Service]",
            "Type=simple",
            f"ExecStart={command}",
            f"WorkingDirectory={home}",
            *[f'Environment="{k}={_unit(v)}"' for k, v in env.items()],
            "Restart=on-failure",
            "RestartSec=60",
            f"StandardOutput=append:{log}",
            f"StandardError=append:{log}",
            "",
            "[Install]",
            "WantedBy=default.target",
            "",
        ]
        return "\n".join(lines)

    def commands(self, action: str) -> list[list[str]]:
        """What install, uninstall and status run, after the file is written (or before it
        is removed)."""
        if self.os_kind == "macos":
            domain = f"gui/{os.getuid()}"
            return {
                "install": [["launchctl", "bootstrap", domain, str(self.file)]],
                "uninstall": [["launchctl", "bootout", f"{domain}/{self.label}"]],
                "status": [["launchctl", "print", f"{domain}/{self.label}"]],
            }[action]
        return {
            "install": [
                ["systemctl", "--user", "daemon-reload"],
                ["systemctl", "--user", "enable", "--now", self.unit],
            ],
            "uninstall": [["systemctl", "--user", "disable", "--now", self.unit]],
            "status": [["systemctl", "--user", "is-active", self.unit]],
        }[action]


def _unit(text: str) -> str:
    """A value in a systemd unit: `%` starts a specifier there, `%%` is a plain percent."""
    return text.replace("%", "%%")


def _quote(arg: str) -> str:
    return f'"{arg}"' if any(c in arg for c in ' "\\') else arg


def run(argv: list[str]) -> tuple[int, str]:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)
    return done.returncode, (done.stdout + done.stderr).strip()


def install(s: Service, runner=run) -> list[str]:
    """Write the file and start the service. Returns what happened, a line each."""
    if s.os_kind not in ("macos", "linux", "wsl"):
        raise ServiceError("bench service needs macOS (launchd) or Linux (systemd)")
    if s.os_kind != "macos" and shutil.which("systemctl") is None and runner is run:
        raise ServiceError(
            "no systemd on this system: run `bench serve --no-open` from your own init system"
        )
    s.log.parent.mkdir(parents=True, exist_ok=True)
    s.file.parent.mkdir(parents=True, exist_ok=True)
    out = []
    if s.file.exists():
        for argv in s.commands("uninstall"):
            runner(argv)  # a reinstall replaces the old one
    write_private(s.file, s.content())  # 0600: a proxy URL may hold a password
    out.append(f"wrote {s.file}")
    for argv in s.commands("install"):
        code, text = runner(argv)
        out.append(f"{' '.join(argv)}: {'ok' if code == 0 else text or f'exit {code}'}")
    out.append(f"logs: {s.log}")
    return out


def uninstall(s: Service, runner=run) -> list[str]:
    if not s.file.exists():
        return [f"not installed ({s.file} is not there)"]
    out = []
    for argv in s.commands("uninstall"):
        code, text = runner(argv)
        out.append(f"{' '.join(argv)}: {'ok' if code == 0 else text or f'exit {code}'}")
    s.file.unlink()
    out.append(f"removed {s.file}")
    return out


def status(s: Service, runner=run) -> tuple[bool, str]:
    """(running, a line that says so)."""
    if not s.file.exists():
        return False, f"not installed. `bench service install` writes {s.file}"
    code, text = runner(s.commands("status")[0])
    if s.os_kind == "macos":
        running = code == 0 and "state = running" in text
    else:
        running = code == 0 and text.strip() == "active"
    word = "running" if running else "installed, not running"
    return running, f"{word} ({s.file}); logs: {s.log}"
