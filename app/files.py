"""Files in and out of the workspace: attachments you add, files agents write, and previews.

- `store_upload` keeps a file you paste, drop or attach in `projects/<p>/inbox/<day>/` (or
  `inbox/<day>/` with no project) and returns its path; the agent gets that path and reads it
  (the CLIs read images and documents themselves).
- `public` decides which workspace files the browser may load through `/files/...`: anything
  inside the workspace except hidden folders (`.bench` holds the token and the database).
- `preview` turns a file into something to show: an image, text, a Word document or a mail as
  text, or "binary".
- `to_docx` writes a Markdown answer as a Word document for people outside Bench.
"""

import email
import email.policy
import html
import io
import re
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.text import is_binary, size

MAX_UPLOAD = 25 * 1024 * 1024
MAX_PREVIEW = 400_000
IMAGES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}
TYPES = {
    **IMAGES,
    ".pdf": "application/pdf",
    ".md": "text/plain; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".csv": "text/plain; charset=utf-8",
    ".json": "text/plain; charset=utf-8",
    ".log": "text/plain; charset=utf-8",
    ".vtt": "text/plain; charset=utf-8",
    ".html": "text/plain; charset=utf-8",  # shown as text: an agent's HTML never runs here
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
CODE = {
    ".py": "python",
    ".js": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".sql": "sql",
    ".sh": "bash",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".cs": "csharp",
    ".java": "java",
    ".go": "go",
    ".rs": "rust",
    ".kt": "kotlin",
    ".tf": "terraform",
    ".ipynb": "json",
    ".scala": "scala",
    ".r": "r",
    ".diff": "diff",
    ".patch": "diff",
}
SAFE_NAME = re.compile(r"[^\w.\-]+")


def safe_name(name: str) -> str:
    """A file name without folders or odd characters: 'Screenshot 12:30.png' -> 'Screenshot-12-30.png' (no spaces: it goes in a link)."""
    base = Path(name.replace("\\", "/")).name.strip() or "file"
    return SAFE_NAME.sub("-", base)[:120].lstrip(".") or "file"


def store_upload(home: Path, name: str, body: bytes, project: str = "") -> Path:
    """Keep an attachment; never overwrite. Returns the absolute path."""
    day = datetime.now().strftime("%Y-%m-%d")
    folder = home / ("projects/" + project if project else "") / "inbox" / day
    folder.mkdir(parents=True, exist_ok=True)
    clean = safe_name(name)
    dest = folder / clean
    stem, suffix = Path(clean).stem, Path(clean).suffix
    n = 1
    while dest.exists():
        dest = folder / f"{stem}-{n}{suffix}"
        n += 1
    dest.write_bytes(body)
    return dest


def public(home: Path, rel: str) -> Path | None:
    """A workspace file the browser may load, or None: no hidden parts, nothing outside."""
    rel = rel.strip().lstrip("/")
    parts = Path(rel).parts
    if not rel or ".." in parts or any(p.startswith(".") for p in parts):
        return None
    path = (home / rel).resolve()
    if not path.is_relative_to(home.resolve()) or not path.is_file():
        return None
    return path


def content_type(path: Path) -> str:
    return TYPES.get(path.suffix.lower(), "application/octet-stream")


def workspace_rel(home: Path, target: str) -> str | None:
    """'/Users/me/Bench/projects/a/out/x.png', '~/Bench/...' or 'projects/a/out/x.png' -> the
    path inside the workspace, when the file exists there."""
    target = target.strip().strip("`'\"<>").split("#")[0].split("?")[0]
    if not target or "://" in target or target.startswith(("mailto:", "#", "/files/", "/memory")):
        return None
    home = home.resolve()
    candidate = Path(target).expanduser()
    path = candidate if candidate.is_absolute() else home / target
    try:
        path = path.resolve()
    except OSError:
        return None
    if not path.is_relative_to(home) or not path.exists():
        return None
    rel = path.relative_to(home).as_posix()
    if any(p.startswith(".") for p in Path(rel).parts):
        return None
    return rel


@dataclass(frozen=True, slots=True)
class Preview:
    kind: str  # image | text | markdown | code | pdf | binary | missing
    text: str = ""
    lang: str = ""
    note: str = ""  # e.g. "PNG · 120 KB"


def preview(path: Path) -> Preview:
    """What to show for a file on its page."""
    if not path.is_file():
        return Preview("missing", note="The file is gone.")
    suffix = path.suffix.lower()
    note = f"{suffix.lstrip('.').upper() or 'File'} · {size(path.stat().st_size)}"
    if suffix in IMAGES:
        return Preview("image", note=note)
    if suffix == ".pdf":
        return Preview("pdf", note=note)
    if suffix == ".docx":
        return Preview("text", docx_text(path), note=note)
    if suffix in (".eml",):
        return Preview("text", eml_text(path.read_bytes()), note=note)
    with path.open("rb") as f:
        head = f.read(MAX_PREVIEW)
    if is_binary(head):
        return Preview("binary", note=note)
    text = head.decode(errors="replace")
    if suffix in (".md", ".markdown"):
        return Preview("markdown", text, note=note)
    if suffix in CODE:
        return Preview("code", text, CODE[suffix], note=note)
    return Preview("text", text, note=note)


_W_PARA = re.compile(r"<w:p[ >].*?</w:p>", re.S)
_W_TEXT = re.compile(r"<w:t[^>]*>(.*?)</w:t>", re.S)


def docx_text(path: Path | io.BytesIO) -> str:
    """The paragraphs of a Word document as plain text (no dependency: it is zipped XML)."""
    try:
        with zipfile.ZipFile(path) as z:
            xml = z.read("word/document.xml").decode(errors="replace")
    except KeyError, zipfile.BadZipFile, OSError:
        return "This Word file could not be read."
    lines = ["".join(_W_TEXT.findall(p)) for p in _W_PARA.findall(xml)]
    return html.unescape("\n".join(lines)).strip()


def eml_text(raw: bytes) -> str:
    """A saved mail: the main headers, then the plain-text body."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    head = "\n".join(f"{k}: {msg[k]}" for k in ("From", "To", "Cc", "Date", "Subject") if msg[k])
    part = msg.get_body(preferencelist=("plain", "html"))
    body = part.get_content() if part is not None else ""
    if part is not None and part.get_content_type() == "text/html":
        body = re.sub(r"<[^>]+>", " ", body)
    return f"{head}\n\n{html.unescape(str(body)).strip()}"


# Markdown -> .docx ---------------------------------------------------------------------

_DOCX_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
    "</Types>"
)
_DOCX_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
    "</Relationships>"
)
_DOC_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    "</Relationships>"
)
_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _style(sid: str, name: str, size_half_pt: int, bold: bool = False, font: str = "") -> str:
    rpr = f'<w:sz w:val="{size_half_pt}"/>' + ("<w:b/>" if bold else "")
    if font:
        rpr += f'<w:rFonts w:ascii="{font}" w:hAnsi="{font}"/>'
    return (
        f'<w:style w:type="paragraph" w:styleId="{sid}"><w:name w:val="{name}"/>'
        f'<w:pPr><w:spacing w:after="120"/></w:pPr><w:rPr>{rpr}</w:rPr></w:style>'
    )


_DOCX_STYLES = (
    f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles {_W}>'
    '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri"/>'
    '<w:sz w:val="22"/></w:rPr></w:rPrDefault></w:docDefaults>'
    + _style("Normal", "Normal", 22)
    + _style("Heading1", "heading 1", 36, True)
    + _style("Heading2", "heading 2", 30, True)
    + _style("Heading3", "heading 3", 26, True)
    + _style("Code", "Code", 19, False, "Consolas")
    + "</w:styles>"
)


def _runs(text: str) -> str:
    """Inline Markdown (**bold**, `code`, links) as Word runs."""
    out = []
    for token in re.split(r"(\*\*[^*]+\*\*|`[^`]+`)", text):
        if not token:
            continue
        rpr = ""
        if token.startswith("**") and token.endswith("**"):
            token, rpr = token[2:-2], "<w:b/>"
        elif token.startswith("`") and token.endswith("`"):
            token, rpr = token[1:-1], '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/>'
        token = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", token)
        out.append(
            f'<w:r><w:rPr>{rpr}</w:rPr><w:t xml:space="preserve">{html.escape(token)}</w:t></w:r>'
        )
    return "".join(out)


def _para(text: str, style: str = "Normal", prefix: str = "") -> str:
    return f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>{_runs(prefix + text)}</w:p>'


def _table(rows: list[list[str]]) -> str:
    cells = []
    for i, row in enumerate(rows):
        tcs = "".join(
            f"<w:tc><w:p>{_runs(f'**{c}**' if i == 0 and c else c)}</w:p></w:tc>" for c in row
        )
        cells.append(f"<w:tr>{tcs}</w:tr>")
    borders = "".join(
        f'<w:{side} w:val="single" w:sz="4" w:color="999999"/>'
        for side in ("top", "left", "bottom", "right", "insideH", "insideV")
    )
    return (
        f'<w:tbl><w:tblPr><w:tblW w:w="0" w:type="auto"/><w:tblBorders>{borders}'
        f"</w:tblBorders></w:tblPr>{''.join(cells)}</w:tbl>"
    )


def to_docx(markdown: str, title: str = "") -> bytes:
    """A Markdown answer as a .docx: headings, paragraphs, lists, code and tables."""
    body: list[str] = [_para(title, "Heading1")] if title else []
    lines = markdown.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("```"):
            i += 1
            while i < len(lines) and not lines[i].startswith("```"):
                body.append(_para(lines[i] or " ", "Code"))
                i += 1
        elif m := re.match(r"^(#{1,3})\s+(.*)", line):
            body.append(_para(m[2], f"Heading{len(m[1])}"))
        elif (
            line.lstrip().startswith("|")
            and i + 1 < len(lines)
            and set(lines[i + 1]) <= set("|-: ")
        ):
            rows = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                if not set(lines[i]) <= set("|-: "):
                    rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            body.append(_table(rows))
            continue
        elif m := re.match(r"^\s*(?:[-*]|\d+[.)])\s+(.*)", line):
            body.append(_para(m[1], prefix="• "))
        elif line.strip():
            body.append(_para(line))
        i += 1
    document = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {_W}><w:body>'
        f"{''.join(body)}<w:sectPr/></w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", _DOCX_TYPES)
        z.writestr("_rels/.rels", _DOCX_RELS)
        z.writestr("word/_rels/document.xml.rels", _DOC_RELS)
        z.writestr("word/document.xml", document)
        z.writestr("word/styles.xml", _DOCX_STYLES)
    return buf.getvalue()
