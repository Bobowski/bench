---
name: morning-brief
description: The user's morning brief - open tasks, questions that wait, new meeting notes, and what each project needs today. Use for a scheduled brief or when the user asks "what's on today".
---

# Morning brief

1. Run `bench task ls --all` and keep the tasks of the last day and the open ones.
2. Run `bench approvals`: the questions come first in the brief.
3. Read today's and yesterday's `memory/journal/` files and the meeting notes from the last day in `memory/notes/meetings/`.
4. For each project with something new, hand one task to the right agent only when the brief needs fresh data (failed CI, a failed job). Do not wait for the result: say it is coming.
5. Write the brief:
   - **Needs you**: questions and decisions, with the task number.
   - **Today**, for each project: one to three lines.
   - **Done since yesterday**: one line each.

Keep it under 20 lines. If nothing is new, answer NO_REPLY.
