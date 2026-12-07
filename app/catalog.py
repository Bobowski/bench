"""The agent CLIs Bench knows how to install and sign in: one place for their commands.

Each comes from the CLI's own docs (December 2026). `bench connect <kind>` and the Connect
button in Settings → Connections use them: find the CLI (or install it), add it to bench.toml,
sign in (the CLI opens the browser), then send one test prompt.
"""

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Known:
    kind: str
    title: str
    command: str  # the command once installed
    install: str  # a shell line: the official installer
    login: tuple[str, ...]  # arguments after the command; the CLI opens the browser
    paths: tuple[str, ...] = ()  # where the installer puts it, when that is not on PATH
    docs: str = ""


CATALOG: dict[str, Known] = {
    k.kind: k
    for k in (
        Known(
            "copilot",
            "GitHub Copilot CLI",
            "copilot",
            # Its own folder: on a Mac `copilot` on PATH is often AWS Copilot.
            'curl -fsSL https://gh.io/copilot-install | PREFIX="$HOME/.copilot-bin" bash',
            ("login",),
            ("~/.copilot-bin/bin/copilot",),
            "https://docs.github.com/en/copilot/how-tos/copilot-cli",
        ),
        Known(
            "grok",
            "Grok Build",
            "grok",
            "curl -fsSL https://x.ai/cli/unified/install.sh | bash",
            ("login",),
            ("~/.grok/bin/grok", "~/.local/bin/grok"),
            "https://docs.x.ai/build/overview",
        ),
        Known(
            "claude",
            "Claude Code",
            "claude",
            "curl -fsSL https://claude.ai/install.sh | bash",
            ("auth", "login"),
            ("~/.local/bin/claude", "~/.claude/local/claude"),
            "https://code.claude.com/docs/en/setup",
        ),
        Known(
            "cursor",
            "Cursor CLI",
            "cursor-agent",
            "curl https://cursor.com/install -fsS | bash",
            ("login",),
            ("~/.local/bin/cursor-agent",),
            "https://cursor.com/docs/cli",
        ),
    )
}


def version(path: str) -> str:
    try:
        out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=15)
    except OSError, subprocess.TimeoutExpired:
        return ""
    return ((out.stdout or out.stderr).strip().splitlines() or [""])[0][:80]


def is_aws_copilot(path: str) -> bool:
    return version(path).startswith("copilot version:")


def find(kind: str) -> str | None:
    """The installed CLI of this kind, as a path, or None. AWS Copilot does not count."""
    known = CATALOG[kind]
    for cand in (*known.paths, known.command):
        path = shutil.which(str(Path(cand).expanduser()))
        if path and not (kind == "copilot" and is_aws_copilot(path)):
            return path
    return None
