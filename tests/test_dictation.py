"""Dictation: the microphone in the message boxes and the /dictate route."""

import os
import time

from app.urls import CHAT, DICTATE, HOME


def fake_helper(home, script: str) -> None:
    """A stand-in for the Mac's speech helper, newer than its source, so Bench uses it."""
    helper = home / ".bench" / "bin" / "hear"
    helper.parent.mkdir(parents=True, exist_ok=True)
    helper.write_text("#!/bin/sh\n" + script + "\n")
    helper.chmod(0o755)
    later = time.time() + 60
    os.utime(helper, (later, later))


async def test_every_message_box_has_a_microphone(client):
    for url in (HOME.href(), CHAT.href()):
        page = (await client.get(url)).text
        assert 'class="mic"' in page and 'dictate="mac|' in page, url
        assert "app.dictate.key(evt.target)" in page  # the shortcut while typing


async def test_dictation_turns_audio_into_text(client, home):
    fake_helper(home, 'echo "  ship it on Friday ($2)  "')
    r = await client.post(
        DICTATE.href(), content=b"RIFF....WAVE", headers={"content-type": "audio/wav"}
    )
    assert r.status_code == 200 and r.json() == {"text": "ship it on Friday ()"}
    assert not list((home / ".bench" / "dictation").iterdir())  # the audio is not kept


async def test_dictation_reports_what_went_wrong(client, home):
    fake_helper(home, 'echo "no model for xx" >&2; exit 1')
    r = await client.post(DICTATE.href(), content=b"RIFF")
    assert r.status_code == 422 and "no model" in r.json()["error"]
    r = await client.post(DICTATE.href(), content=b"")
    assert r.status_code == 422 and "no sound" in r.json()["error"]


async def test_the_settings_pick_the_languages_or_turn_it_off(client, home):
    toml = home / "bench.toml"
    base = toml.read_text()
    toml.write_text(base + '\n[dictation]\nlanguages = ["en-US", "pl-PL"]\n')
    page = (await client.get(CHAT.href())).text
    assert 'dictate="mac|en-US,pl-PL"' in page and "mic-lang" in page
    fake_helper(home, 'echo "$2"')
    r = await client.post(DICTATE.href(query={"lang": "pl-PL"}), content=b"RIFF")
    assert r.json() == {"text": "pl_PL"}
    r = await client.post(DICTATE.href(query={"lang": "de-DE"}), content=b"RIFF")
    assert r.json() == {"text": "en_US"}  # not a configured language: the first one
    toml.write_text(base + '\n[dictation]\nengine = "off"\n')
    assert 'class="mic"' not in (await client.get(CHAT.href())).text
    assert (await client.post(DICTATE.href(), content=b"RIFF")).status_code == 400
