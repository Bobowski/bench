---
name: meeting-notes
description: How to turn a Teams transcript into a meeting note with decisions and action items. Use when a transcript arrives or the user pastes one.
---

# Meeting notes

A Teams transcript arrives in one of three ways:

- Bench fetched it through Microsoft Graph (a `.vtt` file in `drop/`).
- The user downloaded it in Teams (Recap > Transcript > Download, `.docx` or `.vtt`) and put it in `drop/`.
- The user pasted it into the chat.

Steps:

1. Read the whole transcript. In `.vtt`, a cue is `<v Speaker Name>text</v>`. Join the cues of a speaker.
2. Match the project (meeting title, people) to `projects/*/PROJECT.md`.
3. Write the note in this shape:

```markdown
# <Meeting title> - <YYYY-MM-DD>

Project: <slug>. People: <names>.

## Summary
Five lines at most.

## Decisions
- <decision> (<who decided>)

## Action items
- [ ] <owner>: <what> (due <date>)

## Open questions
- <question> (<who should answer>)
```

4. Mark the action items for the user with **me**, and add each with `bench action add` (see the scribe's role) so it shows under "My actions" and reminds the user.
5. Do not copy long quotes. Do not keep personal remarks that are not about the work.
