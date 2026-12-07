"""What this computer has: macOS, Linux or WSL, and the optional programs Bench uses.

Bench runs on macOS and Linux (WSL counts as Linux). Native Windows is not supported. A part
that needs a program this system lacks degrades: it says "not on this system" in Settings →
Connections and in `bench doctor`, and it raises no error.
"""

import platform
import shutil
from dataclasses import dataclass
from pathlib import Path


def kind(system: str = "", release: str = "") -> str:
    """'macos', 'wsl', 'linux', or 'other'."""
    system = system or platform.system()
    release = (release or platform.release()).lower()
    if system == "Darwin":
        return "macos"
    if system == "Linux":
        return "wsl" if "microsoft" in release or "wsl" in release else "linux"
    return "other"


def is_mac() -> bool:
    return kind() == "macos"


NAMES = {"macos": "macOS", "linux": "Linux", "wsl": "Linux on Windows (WSL)", "other": "other"}


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    status: str  # ok | off (not on this system, optional) | warn
    detail: str
    fix: str = ""


def _has(program: str) -> str | None:
    return shutil.which(program)


def checks(os_kind: str = "") -> list[Check]:
    """The optional parts of Bench on this system, each with what it needs."""
    k = os_kind or kind()
    out: list[Check] = []
    mac = k == "macos"
    # Desktop notifications
    if mac:
        out.append(Check("Desktop notifications", "ok", "osascript (Notification Center)"))
    elif _has("notify-send"):
        out.append(Check("Desktop notifications", "ok", "notify-send"))
    else:
        out.append(
            Check(
                "Desktop notifications",
                "off",
                "not on this system",
                "install libnotify (`sudo apt install libnotify-bin`), or use the browser tab or ntfy",
            )
        )
    # Dictation with the on-device engine
    if mac:
        swiftc = _has("swiftc")
        out.append(
            Check(
                "Dictation (on-device)",
                "ok" if swiftc else "warn",
                "swiftc builds the speech helper"
                if swiftc
                else "needs the Xcode command line tools",
                "" if swiftc else "xcode-select --install",
            )
        )
    else:
        out.append(
            Check(
                "Dictation (on-device)",
                "off",
                "not on this system (macOS only)",
                'set [dictation] engine = "browser" or "off"',
            )
        )
    # Reading .docx for the scribe
    if mac:
        out.append(Check("Read .docx (textutil)", "ok", "textutil"))
    else:
        reader = _has("pandoc") or _has("python3")
        out.append(
            Check(
                "Read .docx (textutil)",
                "off",
                "not on this system (macOS only)"
                + (f"; the scribe can use {Path(reader).name}" if reader else ""),
                "" if reader else "install pandoc",
            )
        )
    # A keychain for the owner token and the secrets
    try:
        import keyring

        backend = type(keyring.get_keyring()).__name__
        works = "fail" not in backend.lower() and "null" not in backend.lower()
    except Exception:  # keyring may not import or may have no backend
        backend, works = "none", False
    out.append(
        Check(
            "Keychain",
            "ok" if works else "off",
            backend if works else "no keychain: Bench keeps 0600 files in ~/.local/state/bench",
        )
    )
    # The background service
    if mac:
        out.append(Check("Background service", "ok", "launchd (`bench service install`)"))
    elif _has("systemctl"):
        out.append(Check("Background service", "ok", "systemd user unit (`bench service install`)"))
    else:
        out.append(
            Check(
                "Background service",
                "off",
                "no systemd on this system",
                "run `bench serve --no-open` in a terminal or in your own init system",
            )
        )
    # git and gh are common to every agent
    for program, why in (("git", "worktrees and branches"), ("gh", "GitHub notifications")):
        found = _has(program)
        out.append(
            Check(program, "ok" if found else "warn", found or f"not installed: needed for {why}")
        )
    return out
