"""The owner's API token and the agents' secrets, kept out of the workspace.

An agent works in the workspace, so a file there is a file the agent can read. Bench keeps the
two values that give power over Bench in a private store instead:

- the OS keychain through `keyring` (macOS Keychain, Linux Secret Service), when it is there;
- else a 0600 file in a 0700 folder outside the workspace:
  `~/.local/state/bench/<hash of the workspace path>/<name>`.

Accounts (app/accounts.py) keep their tokens and client registrations here too, one value per
account (`account.<id>`).

`migrate` moves an old `.bench/token` and `.bench/secrets.json` into the store once and deletes
the old files.
"""

import contextlib
import hashlib
import os
from pathlib import Path

from app.config import PrivateStore

NAMES = ("token", "secrets")
LEGACY = {"token": "token", "secrets": "secrets.json"}


def write_private(path: Path, text: str) -> None:
    """Write a file that only this user can read: created 0600, never world-readable."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, text.encode())
    finally:
        os.close(fd)


def workspace_id(home: Path) -> str:
    return hashlib.sha256(str(home.expanduser().resolve()).encode()).hexdigest()[:16]


class Keys:
    """The private store of one workspace."""

    def __init__(self, home: Path, store: PrivateStore | None = None) -> None:
        self.home = home.expanduser().resolve()
        self.store = store or PrivateStore.from_env()
        self.id = workspace_id(self.home)
        self._ring: object | None = None
        self._ring_checked = False
        self._migrated = False

    @property
    def folder(self) -> Path:
        """The fallback folder (and the place Bench names in agents' deny rules)."""
        return self.store.root / self.id

    @property
    def service(self) -> str:
        return f"bench:{self.id}"

    def _keyring(self):  # -> keyring module or None
        if self._ring_checked:
            return self._ring
        self._ring_checked = True
        if not self.store.keyring:
            return None
        try:
            import keyring
            from keyring.backends import fail

            backend = keyring.get_keyring()
            if isinstance(backend, fail.Keyring) or getattr(backend, "priority", 1) <= 0:
                return None
            self._ring = keyring
        except Exception:  # no backend, no D-Bus, a locked keychain: the file store works
            self._ring = None
        return self._ring

    def where(self) -> str:
        return "the OS keychain" if self._keyring() is not None else str(self.folder)

    def get(self, name: str) -> str | None:
        self.migrate()
        return self._get(name)

    def _get(self, name: str) -> str | None:
        ring = self._keyring()
        if ring is not None:
            with contextlib.suppress(Exception):
                value = ring.get_password(self.service, name)  # type: ignore[attr-defined]
                if value is not None:
                    return value
        path = self.folder / name
        try:
            return path.read_text()
        except OSError:
            return None

    def put(self, name: str, value: str) -> None:
        ring = self._keyring()
        if ring is not None:
            try:
                ring.set_password(self.service, name, value)  # type: ignore[attr-defined]
                (self.folder / name).unlink(missing_ok=True)
                return
            except Exception:
                pass  # the keychain refused: the file store keeps it
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.folder.chmod(0o700)
        write_private(self.folder / name, value)

    def delete(self, name: str) -> None:
        """Forget a value, in the keychain and in the file store."""
        ring = self._keyring()
        if ring is not None:
            with contextlib.suppress(Exception):
                ring.delete_password(self.service, name)  # type: ignore[attr-defined]
        (self.folder / name).unlink(missing_ok=True)

    def migrate(self) -> None:
        """Move `.bench/token` and `.bench/secrets.json` into the store, once."""
        if self._migrated:
            return
        self._migrated = True
        for name, file in LEGACY.items():
            old = self.home / ".bench" / file
            if not old.is_file():
                continue
            if self._get(name) is None:
                self.put(name, old.read_text())
            old.unlink(missing_ok=True)
