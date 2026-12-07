"""Play the agent side of a recorded conversation, for the tests.

A fixture (or a transcript from `bench doctor --live`) is one JSON object per line:
`{"way": "out" | "in", "line": "<the raw line>"}`. `out` is what Bench sent, `in` what the CLI
sent. This script waits for each `out` line from Bench and prints the `in` lines after it, as
recorded (Bench numbers its requests 1, 2, 3 in the same order every run). A Claude Code fixture starts with the prompt (a
plain string): the script reads stdin to its end, then prints the rest.

    python replay.py <fixture>   (or BENCH_REPLAY=<fixture>); other arguments are ignored
"""

import json
import os
import sys


def main() -> None:
    path = os.environ.get("BENCH_REPLAY") or sys.argv[1]
    entries = [json.loads(x) for x in open(path) if x.strip()]
    if entries and entries[0]["way"] == "out" and not entries[0]["line"].startswith("{"):
        sys.stdin.read()
        for e in entries[1:]:
            if e["way"] == "in":
                print(e["line"], flush=True)
        return
    i = 0
    while i < len(entries):
        if entries[i]["way"] == "out":
            if not sys.stdin.readline():
                return
            i += 1
            while i < len(entries) and entries[i]["way"] == "in":
                print(entries[i]["line"], flush=True)
                i += 1
        else:
            print(entries[i]["line"], flush=True)
            i += 1


if __name__ == "__main__":
    main()
