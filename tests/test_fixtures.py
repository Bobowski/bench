"""The ACP shapes each agent CLI documents (tests/fixtures/acp/), played against Bench's real
driver. `bench doctor --live` writes transcripts in the same format: put one in the folder
to replay what a real CLI sent."""

import stat
import sys
from pathlib import Path

import pytest
from stario import Relay

from app.connectors import Connections
from app.runlog import read_run
from app.workspace import Workspace
from tests.conftest import FAKE_TOML

FIXTURES = Path(__file__).parent / "fixtures" / "acp"
KIND = {"copilot": "copilot", "cursor": "cursor", "grok": "grok", "claude": "claude"}


def _provider(home: Path, tmp: Path, kind: str) -> None:
    wrapper = tmp / kind
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FIXTURES / "replay.py"}" "$@"\n')
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
    table = f'[providers.{kind}]\nkind = "{kind}"\ncommand = "{wrapper}"\n\n[agents.lead]'
    (home / "bench.toml").write_text(FAKE_TOML.replace("[agents.lead]", table, 1))


@pytest.mark.parametrize("name", ["copilot", "cursor", "grok", "claude"])
async def test_each_cli_answers_the_test_prompt(name, home, tmp_path, monkeypatch):
    monkeypatch.setenv("BENCH_REPLAY", str(FIXTURES / f"{name}.jsonl"))
    _provider(home, tmp_path, KIND[name])
    out = tmp_path / "transcript.jsonl"
    status, detail = await Connections(Workspace(home), Relay(), auto_smoke=False).smoke(name, out)
    assert (status, detail) == ("ok", "answered a test prompt")
    assert '"way":"in"' in out.read_text()


async def test_cursor_without_a_login_says_how_to_sign_in(home, tmp_path, monkeypatch):
    monkeypatch.setenv("BENCH_REPLAY", str(FIXTURES / "cursor-not-signed-in.jsonl"))
    _provider(home, tmp_path, "cursor")
    status, detail = await Connections(Workspace(home), Relay(), auto_smoke=False).smoke("cursor")
    assert status == "error" and "not signed in" in detail and "login" in detail


def test_the_run_page_reads_the_recorded_shapes(tmp_path):
    """A run file holds the `in` lines: the run page finds the tool call and the cost."""
    import json

    for name, want_tool in (("copilot", True), ("claude", False)):
        lines = [json.loads(x) for x in (FIXTURES / f"{name}.jsonl").read_text().splitlines()]
        run = tmp_path / f"{name}.jsonl"
        run.write_text("\n".join(e["line"] for e in lines if e["way"] == "in") + "\n")
        view = read_run(run)
        assert any(s.kind == "tool" for s in view.steps) is want_tool, name
    assert read_run(tmp_path / "claude.jsonl").cost == 0.0031
