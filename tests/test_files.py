"""Files in (paste, drop, attach) and rich answers out."""

import io
import zipfile

from app import data
from app.files import docx_text, eml_text, public, to_docx, workspace_rel
from app.guard import HOME
from app.layout import markdown
from app.pages.output import attached_note
from app.urls import FILES, MESSAGE_DOCX, MESSAGE_MD, MESSAGE_SAVE, UPLOAD, VIEW


async def test_an_upload_lands_in_the_inbox_and_the_browser_can_load_it(client, home):
    r = await client.post(
        UPLOAD.href(query={"name": "trace shot.png", "project": "acme"}),
        content=b"\x89PNG\r\n\x1a\nfake",
    )
    out = r.json()
    assert (
        r.status_code == 201
        and out["image"]
        and out["url"].startswith("/files/projects/acme/inbox/")
    )
    assert (home / out["url"].removeprefix("/files/")).read_bytes().startswith(b"\x89PNG")
    got = await client.get(out["url"])
    assert got.status_code == 200 and got.headers.get("content-type") == "image/png"
    assert (await client.get(VIEW.href(out["url"].removeprefix("/files/")))).status_code == 200
    # the token and the database are never served
    assert (await client.get(FILES.href(".bench/token"))).status_code == 404
    assert public(home, "../etc/passwd") is None
    note = attached_note(home, f"look ![x]({out['url']})")
    assert str(home / "projects/acme/inbox") in note


async def test_an_svg_cannot_run_code(client, home):
    (home / "memory" / "x.svg").write_text("<svg onload='alert(1)'/>")
    r = await client.get(FILES.href("memory/x.svg"))
    assert "sandbox" in r.headers.get("content-security-policy", "")


def test_answers_render_code_diagrams_and_workspace_links(home):
    (home / "projects" / "acme" / "out").mkdir(parents=True)
    (home / "projects" / "acme" / "out" / "chart.png").write_bytes(b"png")
    (home / "memory" / "notes").mkdir(parents=True, exist_ok=True)
    (home / "memory" / "notes" / "adr.md").write_text("# ADR")
    HOME.set(home)
    html = str(
        markdown(
            "```python\nprint('hi')\n```\n\n```mermaid\ngraph TD; A-->B\n```\n\n"
            "![chart](projects/acme/out/chart.png) see `memory/notes/adr.md`\n\n"
            "| a | b |\n|---|---|\n| 1 | 2 |\n\nhttps://example.com\n\nline one\nline two"
        )
    )
    assert 'class="copy"' in html and "hl-" in html  # coloured, with a Copy button
    assert '<pre class="mermaid">' in html
    assert 'src="/files/projects/acme/out/chart.png"' in html
    assert (
        "/memory?path=memory%2Fnotes%2Fadr.md" in html or "/memory?path=memory/notes/adr.md" in html
    )
    assert 'class="table-wrap"' in html
    assert 'href="https://example.com"' in html and 'target="_blank"' in html
    assert "line one<br" in html
    assert (
        workspace_rel(home, str(home / "projects/acme/out/chart.png"))
        == "projects/acme/out/chart.png"
    )


def test_word_and_mail_read_as_text():
    doc = to_docx("# Report\n\nHello **world**\n\n- one\n\n| a | b |\n|---|---|\n| 1 | 2 |", "T")
    with zipfile.ZipFile(io.BytesIO(doc)) as z:
        assert "word/document.xml" in z.namelist()
    text = docx_text(io.BytesIO(doc))
    assert "Hello world" in text and "Report" in text
    mail = b"From: ana@acme.com\r\nSubject: Budget\r\n\r\nWe agreed 40k.\r\n"
    assert "Subject: Budget" in eml_text(mail) and "40k" in eml_text(mail)


async def test_an_answer_can_be_copied_saved_and_exported(client, home):
    async with _db(home) as db:
        mid = await db.write(
            data.add_message, "dm:acme", "agent", "# Weekly report\n\nAll green.", "lead"
        )
    assert (await client.get(MESSAGE_MD.href(mid))).text.startswith("# Weekly report")
    await client.post(MESSAGE_SAVE.href(mid), json={})
    saved = list((home / "projects" / "acme" / "reports").glob("*weekly-report*.md"))
    assert saved and "All green." in saved[0].read_text()
    r = await client.get(MESSAGE_DOCX.href(mid))
    assert r.status_code == 200 and r.content[:2] == b"PK"


def _db(home):
    from litewriter import LiteWriter

    return LiteWriter(home / ".bench" / "bench.sqlite3", schema=data.schema)
