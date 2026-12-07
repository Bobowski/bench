---
name: pr-review
description: Review a GitHub pull request for correctness and project conventions and report findings with file and line. Use when a task asks to review a PR.
---

# Pull request review

1. `gh pr view <n> --json title,body,files,baseRefName,headRefName,author` and `gh pr diff <n>`.
2. Read the files around each change, not only the diff.
3. Check, in this order: wrong results and crashes, data loss and security, missing tests for new behaviour, the project's conventions (AGENTS.md, CONTRIBUTING.md).
4. Check CI: `gh pr checks <n>`. For a failed check, read the log: `gh run view <id> --log-failed`.
5. The result:
   - One line: approve, approve with comments, or changes needed.
   - Each finding: `path:line` - what is wrong - the fix.
   - Failed checks and their cause.

Post nothing on the pull request. If the user wants the review posted, ask with `bench ask` and post it only after a yes.
