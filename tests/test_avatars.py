from stario.markup import render

from app.avatars import HATS, PALETTE, STATES, Avatars, default_look, draw, state_of
from app.urls import AVATAR, HOME, SETUP
from tests.test_pages import check


def test_the_name_and_description_pick_the_hat():
    assert default_look("lead").hat in HATS
    assert default_look("github").hat == default_look("gh").hat  # an alias
    looks = {default_look(n).hat for n in ("lead", "engineer", "researcher", "scribe", "github")}
    assert len(looks) == 5  # five jobs, five hats
    assert default_look("bob", "odd jobs").role == "agent"  # no match: the default hat
    mailer = default_look("mailer", "sends the weekly digest by email")
    assert mailer.role == "mail" and mailer == default_look(
        "mailer", "sends the weekly digest by email"
    )


def test_every_hat_draws_in_every_state():
    look = default_look("lead")
    for hat in HATS:
        for state in STATES:
            out = render(draw(look.__class__(look.role, hat, "teal", "capsule"), state, 26))
            assert out.startswith("<svg") and "av-hat" in out and f"av-{state}" in out, (hat, state)
    big = render(draw(look, "idle", 92, label="lead", track=True))
    assert 'aria-label="lead"' in big and "av-track" in big and "av-eye" in big


def test_the_face_follows_the_state():
    assert (
        state_of("running") == "running"
        and state_of("queued") == "idle"
        and state_of("ok") == "done"
    )
    plain = render(draw(default_look("lead")))
    assert 'aria-hidden="true"' in plain


def test_hat_colour_and_eyes_are_kept_in_avatars_json(tmp_path):
    av = Avatars(tmp_path, lambda name: "")
    first = av.look("engineer")
    assert av.set_part("engineer", "color", "teal").color == "teal"
    assert av.set_part("engineer", "eyes", "capsule").eyes == "capsule"
    other = next(h for h in HATS if h != first.hat)
    assert av.set_part("engineer", "hat", other).hat == other
    assert av.set_part("engineer", "hat", "fedora-9000").hat == other  # not a hat: ignored
    assert Avatars(tmp_path).look("engineer").color == "teal"  # read back from the file
    assert av.reset("engineer") == first


async def test_the_agents_tab_edits_an_avatar(client, home):
    page = await client.get(SETUP.href(query={"tab": "agents"}))
    assert 'id="agent-github"' in page.text and "Change hat and colour" in page.text
    assert not await check(client, SETUP.href(query={"tab": "agents"}))
    r = await client.post(
        AVATAR.href("github"), json={"action": "set", "part": "color", "value": "violet"}
    )
    assert 'id="agent-github"' in r.text and PALETTE["violet"] in r.text
    assert "violet" in (home / "avatars.json").read_text()
    hat = list(HATS)[-1]
    await client.post(AVATAR.href("github"), json={"action": "set", "part": "hat", "value": hat})
    assert hat in (home / "avatars.json").read_text()
    r = await client.post(AVATAR.href("nobody"), json={"action": "reset"})
    assert "No such agent" in r.text


async def test_fonts_are_served_locally(client):
    page = await client.get(HOME.href())
    assert "fonts.googleapis.com" not in page.text and "/fonts/fonts.css" in page.text
    css = await client.get("/fonts/fonts.css")
    assert css.status_code == 200 and "IBM Plex Sans" in css.text
