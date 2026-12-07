"""Connect an agent CLI: the sign-in runs in a terminal Bench reads; the link and the code
show on the page, Enter is pressed for the CLI, and a test prompt decides."""

import stat

from app import catalog, connect
from app.catalog import Known
from app.workspace import Workspace

LOGIN = """#!/bin/sh
if [ "$1" = "--version" ]; then echo "GitHub Copilot CLI 1.0.0"; exit 0; fi
echo "To sign in, open https://github.com/login/device and enter the code ABCD-1234"
printf "Press Enter to open the browser..."
read answer
echo "Signed in."
"""


async def test_connect_signs_in_and_tests(home, monkeypatch, tmp_path):
    cli = tmp_path / "copilot"
    cli.write_text(LOGIN)
    cli.chmod(cli.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setitem(
        catalog.CATALOG,
        "copilot",
        Known("copilot", "GitHub Copilot CLI", str(cli), "false", ("login",)),
    )
    tests = iter([("error", "not signed in"), ("ok", "answered a test prompt")])

    async def test(name: str) -> tuple[str, str]:
        return next(tests)

    ws = Workspace(home)
    job = connect.Job("copilot")
    await connect.connect(ws, "copilot", job, test, lambda: None)
    assert job.step == "done", (job.step, job.detail, list(job.lines))
    assert job.url == "https://github.com/login/device" and job.code == "ABCD-1234"
    assert "Signed in." in job.lines  # Bench pressed Enter for it
    assert ws.settings().providers["copilot"].command == str(cli)
    assert job.version == "GitHub Copilot CLI 1.0.0" and job.version in job.detail


async def test_a_missing_cli_that_will_not_install_fails_with_the_command(home, monkeypatch):
    monkeypatch.setitem(
        catalog.CATALOG,
        "grok",
        Known("grok", "Grok Build", "no-such-grok-cli", "exit 1", ("login",)),
    )
    job = connect.Job("grok")

    async def never(name: str) -> tuple[str, str]:
        raise AssertionError("no test without a CLI")

    # nothing runs before your yes: the page shows the exact installer line
    await connect.connect(Workspace(home), "grok", job, never, lambda: None)
    assert job.step == "confirm" and job.install == "exit 1" and not job.running
    await connect.connect(Workspace(home), "grok", job, never, lambda: None, confirmed=True)
    assert job.step == "failed" and "Install it by hand: exit 1" in job.detail
