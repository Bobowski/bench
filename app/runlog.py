"""A run as steps you can check: what the agent said, each tool it ran with its output and
exit status, the edits it made, and what it cost.

Read from the raw lines Bench keeps for every run (`.bench/runs/<id>.jsonl`): Claude Code's
stream-json, or the ACP messages of Copilot, Cursor and Grok (`session/update`, with tool calls,
their diffs and output, and Bench's answers to permission requests).
"""

import difflib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from stario.json import dumps, loads

MAX_OUTPUT = 20_000


@dataclass(slots=True)
class Step:
    kind: str  # text | tool
    name: str = ""
    summary: str = ""  # the command, the file, the search
    detail: str = ""  # the input, or a diff for an edit
    output: str = ""
    is_error: bool = False
    done: bool = False
    id: str = ""


@dataclass(slots=True)
class RunView:
    steps: list[Step] = field(default_factory=list)
    cost: float | None = None
    turns: int | None = None
    tokens: int | None = None
    duration_ms: int | None = None
    files: list[str] = field(default_factory=list)  # files the agent edited or wrote

    @property
    def text(self) -> str:
        return "\n".join(f"{s.summary}\n{s.output}" for s in self.steps)

    @property
    def errors(self) -> int:
        return sum(1 for s in self.steps if s.kind == "tool" and s.is_error)


def _text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(cast(dict[str, Any], p).get("text", ""))
            for p in cast(list[object], content)
            if isinstance(p, dict)
        )
    return "" if content is None else str(content)


def _summary(name: str, arg: dict[str, Any]) -> str:
    for key in ("command", "file_path", "path", "pattern", "url", "query", "description"):
        if value := arg.get(key):
            return str(value)[:400]
    return dumps(arg)[:200] if arg else ""


def _edit_diff(name: str, arg: dict[str, Any]) -> str:
    """An Edit or Write call as a unified diff, so you see what changed."""
    path = str(arg.get("file_path", arg.get("path", "")))
    if "old_string" in arg or "new_string" in arg:
        old, new = str(arg.get("old_string", "")), str(arg.get("new_string", ""))
    elif "content" in arg and name.lower() in ("write", "create", "write_file"):
        old, new = "", str(arg.get("content", ""))
    else:
        return ""
    lines = difflib.unified_diff(
        old.splitlines(), new.splitlines(), f"a/{path}", f"b/{path}", lineterm="", n=2
    )
    return "\n".join(lines)[:MAX_OUTPUT]


def read_run(path: Path) -> RunView:
    view = RunView()
    if not path.exists():
        return view
    by_id: dict[str, Step] = {}
    for raw in path.read_text(errors="replace").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            obj = loads(raw)
        except ValueError:
            view.steps.append(Step("text", summary=raw[:400]))
            continue
        if not isinstance(obj, dict):
            continue
        _event(cast(dict[str, Any], obj), view, by_id)
    return view


def _event(d: dict[str, Any], view: RunView, by_id: dict[str, Step]) -> None:
    kind = str(d.get("type", d.get("event", "")))
    if kind == "result" or kind.endswith(".result"):
        cost = d.get("total_cost_usd", d.get("cost_usd"))
        view.cost = float(cost) if isinstance(cost, (int, float)) else view.cost
        turns = d.get("num_turns")
        view.turns = turns if isinstance(turns, int) else view.turns
        ms = d.get("duration_ms")
        view.duration_ms = ms if isinstance(ms, int) else view.duration_ms
        usage = d.get("usage")
        if isinstance(usage, dict):
            u = cast(dict[str, Any], usage)
            view.tokens = sum(
                int(u.get(k) or 0)
                for k in (
                    "input_tokens",
                    "output_tokens",
                    "cache_read_input_tokens",
                    "cache_creation_input_tokens",
                )
            )
        if d.get("is_error"):
            view.steps.append(
                Step("text", summary=str(d.get("result", "error"))[:400], is_error=True)
            )
        return
    message = d.get("message")
    if isinstance(message, dict):
        m = cast(dict[str, Any], message)
        for part in cast(list[object], m.get("content") or []):
            if not isinstance(part, dict):
                continue
            p = cast(dict[str, Any], part)
            if p.get("type") == "text" and str(p.get("text", "")).strip():
                view.steps.append(Step("text", summary=str(p["text"]).strip()))
            elif p.get("type") == "tool_use":
                arg = cast(dict[str, Any], p.get("input") or {})
                name = str(p.get("name", "tool"))
                step = Step(
                    "tool",
                    name,
                    _summary(name, arg),
                    _edit_diff(name, arg),
                    id=str(p.get("id", "")),
                )
                if step.detail and (fp := arg.get("file_path") or arg.get("path")):
                    if str(fp) not in view.files:
                        view.files.append(str(fp))
                view.steps.append(step)
                by_id[step.id] = step
            elif p.get("type") == "tool_result":
                step = by_id.get(str(p.get("tool_use_id", "")))
                if step is not None:
                    step.output = _text(p.get("content"))[:MAX_OUTPUT]
                    step.is_error = bool(p.get("is_error"))
                    step.done = True
        return
    if d.get("method") == "session/update":
        _acp_update(cast(dict[str, Any], d.get("params") or {}).get("update") or {}, view, by_id)
    elif d.get("bench") == "permission" and not d.get("allowed"):
        call = cast(dict[str, Any], d.get("toolCall") or {})
        view.steps.append(
            Step("text", summary=f"Not allowed: {call.get('title', '')}", is_error=True)
        )
    elif isinstance(d.get("result"), dict) and "stopReason" in d["result"]:
        usage = cast(dict[str, Any], d["result"].get("usage") or {})
        total = usage.get("totalTokens")
        if isinstance(total, int):
            view.tokens = total
        elif usage:
            view.tokens = sum(int(usage.get(k) or 0) for k in ("inputTokens", "outputTokens"))


def _acp_update(u: dict[str, Any], view: RunView, by_id: dict[str, Step]) -> None:
    """One ACP `session/update`: a chunk of text, a tool call, or news of a tool call."""
    kind = u.get("sessionUpdate")
    if kind == "agent_message_chunk":
        text = str(cast(dict[str, Any], u.get("content") or {}).get("text", ""))
        last = view.steps[-1] if view.steps else None
        if last is not None and last.kind == "text" and last.id == "acp":
            last.summary += text
        elif text.strip():
            view.steps.append(Step("text", summary=text, id="acp"))
        return
    if kind not in ("tool_call", "tool_call_update"):
        return
    cid = str(u.get("toolCallId", ""))
    step = by_id.get(cid)
    if step is None:
        raw = u.get("rawInput")
        arg = cast(dict[str, Any], raw) if isinstance(raw, dict) else {}
        step = Step(
            "tool",
            str(u.get("kind") or "tool"),
            _summary("", arg) or str(u.get("title", "")),
            id=cid,
        )
        view.steps.append(step)
        by_id[cid] = step
    texts: list[str] = []
    for c in cast(list[object], u.get("content") or []):
        item = cast(dict[str, Any], c) if isinstance(c, dict) else {}
        if item.get("type") == "diff":
            path = str(item.get("path", ""))
            old = str(item.get("oldText") or "")
            new = str(item.get("newText") or "")
            diff = difflib.unified_diff(
                old.splitlines(), new.splitlines(), f"a/{path}", f"b/{path}", lineterm="", n=2
            )
            step.detail = "\n".join(diff)[:MAX_OUTPUT]
            if path and path not in view.files:
                view.files.append(path)
        elif item.get("type") == "content":
            texts.append(_text([item.get("content")]))
    if texts:
        step.output = "\n".join(texts)[:MAX_OUTPUT]
    if u.get("status") in ("completed", "failed"):
        step.done = True
        step.is_error = u["status"] == "failed"
