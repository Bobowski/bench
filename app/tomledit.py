"""Small edits to bench.toml that keep your comments and layout: add a table, set one key.

Every edit is checked before it is written: the new text must parse and pass the same checks
as a hand edit (`parse_settings`). A bad edit raises WorkspaceError and changes nothing.
"""

import re
import tomllib
from pathlib import Path

from stario.json import dumps

from app.workspace import WorkspaceError, parse_settings


def value(v: object) -> str:
    """A Python value as TOML: strings, booleans, numbers, lists of strings."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(value(x) for x in v) + "]"
    return dumps(str(v))  # a JSON string is a valid TOML basic string


def _header(name: str) -> re.Pattern[str]:
    return re.compile(rf"^\s*\[{re.escape(name)}\]\s*(#.*)?$", re.M)


def has_table(text: str, name: str) -> bool:
    return bool(_header(name).search(text))


def add_table(text: str, name: str, values: dict[str, object], comment: str = "") -> str:
    if has_table(text, name):
        raise WorkspaceError(f"[{name}] is already in bench.toml")
    lines = [f"# {comment}"] if comment else []
    lines += [f"[{name}]", *[f"{k} = {value(v)}" for k, v in values.items()]]
    return text.rstrip("\n") + "\n\n" + "\n".join(lines) + "\n"


def set_key(text: str, table: str, key: str, new: object) -> str:
    """Set `key` in `[table]`: replace its line, or add it under the header."""
    m = _header(table).search(text)
    if m is None:
        raise WorkspaceError(f"no [{table}] in bench.toml")
    start = m.end()
    nxt = re.search(r"^\s*\[", text[start:], re.M)
    end = start + nxt.start() if nxt else len(text)
    body = text[start:end]
    line = re.compile(rf"^(\s*){re.escape(key)}\s*=.*?(\s+#.*)?$", re.M)
    if line.search(body):
        body = line.sub(lambda x: f"{x[1]}{key} = {value(new)}{x[2] or ''}", body, count=1)
    else:
        body = f"\n{key} = {value(new)}" + body
    return text[:start] + body + text[end:]


def check(text: str) -> None:
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise WorkspaceError(f"bench.toml: {e}") from e
    parse_settings(raw)


def write(path: Path, text: str) -> None:
    """Check, then write in one step (a half-written file never exists)."""
    check(text)
    tmp = path.with_suffix(".toml.tmp")
    tmp.write_text(text)
    tmp.replace(path)
