"""Text you paste keeps its shape: a traceback, a log, a diff or code gets a code fence.

Nobody types ``` around a paste, and Markdown joins the lines of a paragraph. So before a
message is stored, each run of lines that looks like code (indented lines, a traceback, a
stack, a diff, a log) is fenced. Text that already has a fence is left as it is.
"""

import re

_CODEY = re.compile(
    r"""^(
        \s{2,}\S                                  # indented
      | \t
      | Traceback\ \(most\ recent\ call\ last\)
      | \s*File\ ".+",\ line\ \d+
      | \s*at\ [\w$.<>]+\(.*\)                    # Java, JS, .NET stack
      | [\w.]*(Error|Exception)(:|$)              # the last line of a traceback
      | (diff\ --git|index\ [0-9a-f]+\.\.|@@\ |\+\+\+\ |---\ )
      | [+-](?![+-]\s)\S.*                        # a diff line
      | \d{4}-\d\d-\d\d[ T]\d\d:\d\d              # a log line
      | (\$|>>>|PS>|❯)\ \S                        # a prompt
      | .*[;{}]\s*$                               # a line of C-like code
      | (def|class|import|from|function|const|let|var|public|private|SELECT|FROM|WHERE)\b.*
    )""",
    re.VERBOSE,
)
_STRONG = re.compile(r"Traceback \(most recent call last\)|^\s+at |^\s*File \"|^diff --git", re.M)


def fence_pastes(text: str) -> str:
    """Fence each run of 3 or more code-like lines (2 for a traceback or a stack)."""
    if "```" in text or "\n" not in text.strip():
        return text
    lines = text.split("\n")
    out: list[str] = []
    run: list[str] = []

    def flush() -> None:
        tail: list[str] = []
        while run and not run[-1].strip():
            tail.append(run.pop())
        need = 2 if _STRONG.search("\n".join(run)) else 3
        if sum(1 for x in run if x.strip()) >= need:
            out.extend(["```", *run, "```"])
        else:
            out.extend(run)
        out.extend(tail)
        run.clear()

    for line in lines:
        if _CODEY.match(line) or (run and not line.strip()):
            run.append(line)
            continue
        if run:
            flush()
        out.append(line)
    if run:
        flush()
    return "\n".join(out)


def is_binary(head: bytes) -> bool:
    """True for a file that is not text: a NUL byte, or many bytes that are not UTF-8."""
    if b"\0" in head[:8000]:
        return True
    try:
        head[:8000].decode("utf-8")
    except UnicodeDecodeError as e:
        return e.start < len(head[:8000]) - 4  # a cut multi-byte character at the end is fine
    return False


def size(n: int) -> str:
    """'812 B', '14 KB', '3.2 MB'."""
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n // 1024} KB"
    return f"{n / 1024 / 1024:.1f} MB"
