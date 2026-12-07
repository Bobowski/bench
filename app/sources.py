"""What comes in for you, as cards in your log: files from drop/ and GitHub notifications.

Graph (Teams transcripts, Teams chats, mail) writes files into drop/, so a fetched transcript
and one you saved by hand take the same path. GitHub needs no setup: `gh` is already signed in.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from stario.json import loads

SNIPPET = 600


def kind_of(name: str) -> str:
    """The kind of a dropped file, from its name: Graph names its files by what they hold."""
    low = name.lower()
    if low.startswith("transcript") or low.endswith((".vtt", ".srt")):
        return "meeting"
    if low.startswith("mail") or low.endswith((".eml", ".msg")):
        return "mail"
    if low.startswith(("teams", "chat")):
        return "teams"
    return "file"


def title_of(name: str) -> str:
    """'transcript-acme-standup.vtt' -> 'acme standup': the card already shows the kind."""
    stem = Path(name).stem
    for word in ("transcript-", "mail-", "teams-", "chat-"):
        stem = stem.removeprefix(word) or stem
    return stem.replace("_", " ").replace("-", " ") if stem else name


def snippet(path: Path) -> str:
    """The start of a text file without VTT timing lines, for the card."""
    from app.text import is_binary, size

    try:
        head = path.open("rb").read(20_000)
    except OSError:
        return ""
    if is_binary(head):
        return f"{path.suffix.lstrip('.').upper() or 'Binary'} file · {size(path.stat().st_size)}"
    text = head.decode(errors="replace")
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line == "WEBVTT" or "-->" in line or line.isdecimal():
            continue
        lines.append(line.replace("<v ", "").replace("</v>", "").replace(">", ": ", 1))
        if sum(len(x) for x in lines) > SNIPPET:
            break
    return "\n".join(lines)[:SNIPPET]


def transcript(text: str) -> list[tuple[str, str, str]]:
    """A WebVTT transcript as (time, speaker, words): lines in a row by one speaker join."""
    out: list[tuple[str, str, str]] = []
    clock = ""
    for line in text.splitlines():
        line = line.strip()
        if "-->" in line:
            clock = line.split("-->")[0].strip().split(".")[0]
            clock = clock[3:] if clock.count(":") == 2 and clock.startswith("00:") else clock
            continue
        if not line or line == "WEBVTT" or line.isdecimal():
            continue
        who, words = "", line
        if line.startswith("<v ") and ">" in line:
            who, words = line[3:].split(">", 1)
            words = words.replace("</v>", "")
        if out and out[-1][1] == who:
            out[-1] = (out[-1][0], who, f"{out[-1][2]} {words}")
        else:
            out.append((clock, who, words))
    return out


@dataclass(frozen=True, slots=True)
class GithubNote:
    key: str
    title: str
    body: str
    url: str
    repo: str = ""  # owner/name


def repo_name(remote: str) -> str:
    """'git@github.com:acme/api.git' or 'https://github.com/acme/api' -> 'acme/api'."""
    tail = remote.strip().removesuffix(".git").replace(":", "/")
    parts = [p for p in tail.split("/") if p]
    return "/".join(parts[-2:]).lower() if len(parts) >= 2 else ""


REASONS = {
    "review_requested": "review asked",
    "mention": "mentioned you",
    "team_mention": "mentioned your team",
    "assign": "assigned to you",
    "author": "your thread",
    "comment": "new comment",
    "ci_activity": "CI",
    "state_change": "state changed",
    "subscribed": "watching",
}


def _html_url(api_url: str, repo: str) -> str:
    """api.github.com/repos/o/r/pulls/12 -> github.com/o/r/pull/12."""
    if not api_url:
        return f"https://github.com/{repo}"
    path = api_url.split("/repos/", 1)[-1]
    return "https://github.com/" + path.replace("/pulls/", "/pull/").replace(
        "/commits/", "/commit/"
    )


def github_items(raw: str) -> list[GithubNote]:
    """The output of `gh api notifications` as notes; anything else gives none."""
    try:
        rows = loads(raw)
    except ValueError:
        return []
    if not isinstance(rows, list):
        return []
    found = []
    for row in cast(list[dict[str, Any]], rows):
        subject = cast(dict[str, Any], row.get("subject") or {})
        repo = str(cast(dict[str, Any], row.get("repository") or {}).get("full_name", ""))
        reason = str(row.get("reason", ""))
        kind = str(subject.get("type", "")).replace("PullRequest", "PR")
        found.append(
            GithubNote(
                key=f"{row.get('id', '')}:{row.get('updated_at', '')}",
                repo=repo.lower(),
                title=str(subject.get("title", "GitHub notification")),
                body=" · ".join(x for x in (repo, kind, REASONS.get(reason, reason)) if x),
                url=_html_url(str(subject.get("url") or ""), repo),
            )
        )
    return found
