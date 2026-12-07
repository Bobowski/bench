"""Dictation: speech to text for every message box.

- `mac` (default): the Mac's own on-device speech engine. `app/native/hear.swift` is built once
  with `swiftc` into `.bench/bin/hear`; the browser records, sends a WAV to Bench on 127.0.0.1,
  and the helper turns it into text. Audio never leaves the laptop.
- `browser`: the browser's speech service (Web Speech API). It shows words as you speak, but
  Chrome sends the audio to Google and Safari to Apple: not for client work.
- `off`: no microphone button.
"""

import asyncio
import platform
import secrets
from dataclasses import dataclass
from pathlib import Path

from app import connectors
from app.workspace import Workspace

NATIVE = Path(__file__).parent / "native"
MAX_AUDIO = 9_000_000  # bytes: about 4 minutes of 16 kHz mono WAV


class DictationError(Exception):
    """A message for the person who dictated."""


@dataclass(slots=True)
class Dictation:
    ws: Workspace
    _lock: asyncio.Lock | None = None

    @property
    def helper(self) -> Path:
        return self.ws.state / "bin" / "hear"

    def _stale(self) -> bool:
        src = NATIVE / "hear.swift"
        return not self.helper.exists() or self.helper.stat().st_mtime < src.stat().st_mtime

    async def build(self) -> None:
        """Compile the helper when it is missing or older than its source."""
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            if not self._stale():
                return
            if platform.system() != "Darwin":
                raise DictationError("the Mac speech engine needs macOS: pick `browser` instead")
            if connectors.real_tool("swiftc") is None:
                raise DictationError(
                    "the Mac speech engine needs the Xcode command line tools:"
                    " run `xcode-select --install` once"
                )
            self.helper.parent.mkdir(parents=True, exist_ok=True)
            code, out = await connectors.run(
                [
                    "swiftc",
                    "-O",
                    str(NATIVE / "hear.swift"),
                    "-o",
                    str(self.helper),
                    "-Xlinker",
                    "-sectcreate",
                    "-Xlinker",
                    "__TEXT",
                    "-Xlinker",
                    "__info_plist",
                    "-Xlinker",
                    str(NATIVE / "Info.plist"),
                ],
                timeout=180,
            )
            if code != 0:
                raise DictationError(f"could not build the speech helper: {out[-400:]}")

    async def transcribe(self, audio: bytes, language: str = "") -> str:
        """WAV (or m4a, aiff) bytes -> text, on this Mac."""
        if not audio:
            raise DictationError("no sound was recorded")
        if len(audio) > MAX_AUDIO:
            raise DictationError("that recording is too long: keep it under 4 minutes")
        await self.build()
        folder = self.ws.state / "dictation"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{secrets.token_hex(6)}.wav"
        path.write_bytes(audio)
        try:
            code, out = await connectors.run(
                [str(self.helper), str(path), language.replace("-", "_")], timeout=120
            )
        finally:
            path.unlink(missing_ok=True)
        if code != 0:
            raise DictationError(out.strip()[-300:] or "the speech engine failed")
        return out.strip()

    def status(self, engine: str) -> tuple[str, str]:
        """(status, detail) for Settings → Connections."""
        if engine == "off":
            return "off", "off in bench.toml"
        if engine == "browser":
            return "warn", "the browser's speech service: audio goes to Google or Apple"
        if platform.system() != "Darwin":
            return "off", 'not on this system (macOS only): set engine = "browser" or "off"'
        if not self._stale():
            return "ok", "the Mac's on-device speech engine; audio stays on this Mac"
        if connectors.real_tool("swiftc") is None:
            return "error", "needs the Xcode command line tools: `xcode-select --install`"
        return "ok", "the Mac's on-device speech engine (built on first use)"
