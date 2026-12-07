# Bench design system

This file is the rule book for every Bench page. The code is the source of truth:
tokens and components are in `static/css/style.css`, the helpers are in `app/layout.py`.
Open `/design` (Settings → Bench or Settings → CLI) to see every part live.
Check new work against that page.

## Principles

1. **Bench is a conversation with your agents.** An agent says things to you in speech
   bubbles from its headgear avatar. Its face (the eyes) shows how it is doing. You answer
   with reply chips on your side. A task is a conversation about one piece of work.
2. **The fill says who must act.** A yellow bubble waits for you. A paper bubble is
   information. A blue bubble is what you said. Nothing else carries meaning in a fill.
3. **No edge stripes, no left borders.** No coloured bar on a card, no coloured side
   border, no gradient wash, no red box. A failure is the agent's own words, its worried
   face, and the red word "failed" in the meta line. Colour sits on a word or a symbol.
4. **Ink and paper.** Warm paper page, lighter paper (`--surface`) for what sits on it,
   dark ink, flat fills. Ink outlines on bubbles and on what you press. Passive things get
   a 1 px hairline. No gradients for depth, no glass, no glow, no pseudo-3D light.
5. **Yellow means act now.** A bubble that waits for you, the "need you" pill and count,
   and the one primary button of a view. The B mark is the only exception: it is the brand.
6. **Outside the chat, the same family.** Settings, Files, Schedule, Search and Runs use the
   same tokens, outlines, rows and chips. Nothing chat-like is forced on them.
7. **One class per component, tokens only.** A variant is a second class. A rule uses
   `var(--token)`, never a raw colour, size or time.

## Tokens

All tokens are CSS custom properties at the top of `static/css/style.css`.
Each colour has a light and a dark value (dark comes from `prefers-color-scheme`).

### Colour roles

| Token | Use |
|---|---|
| `--paper` | The page (warm, `#f7f2e7`). |
| `--surface` | What sits on the page: bubbles, cards, fields, buttons, chips. |
| `--bubble` | An information bubble (`--surface`). |
| `--bubble-ask` | A bubble that waits for you (`#fbe6a2`, the same in dark: a lit note with ink text). |
| `--bubble-you` | Your own bubble (pale blue; dark: deep blue). |
| `--r-bubble` / `--r-tail` | 18 px corners / 4 px at the tail, the corner next to the speaker. |
| `--line-dash` | The dashed outline of "Write an answer…". |
| `--bw-sm` | 1.5 px ink outline of small things: an icon tile, a code slip. |
| `--paper-2` | Sunken: hover, code, side panels, a chip button at rest. |
| `--paper-3` | Selected: the active nav item, a pressed ghost button, a neutral count. |
| `--ink` | Text. In light mode, also the outline of what you press. Same as the avatars' ink (`#2b2622`). |
| `--muted` | Secondary text. AA on `--paper` and `--paper-2`. |
| `--line` | Hairline rows and dividers. |
| `--line-strong` | Passive outlines: chips, badges, panels, fields at rest. |
| `--edge` | The ink outline of a pressable (in dark: 18 % white, quiet). |
| `--chip-main` / `--chip-main-ink` | The main reply chip: ink with paper text (dark: warm off-white with ink text). |
| `--lift` | A soft drop shadow under bubbles, cards and log rows (dark only; `none` in light). |
| `--av-disc` | A lighter disc behind every avatar (dark only; transparent in light). |
| `--shadow` | The colour of the offset shadow. |
| `--accent` / `--accent-ink` | Act now: Needs you, the primary button, the "need you" pill. |
| `--accent-soft` | The fill of a question card. |
| `--ok-soft` `--info-soft` `--warn-soft` `--bad-soft` | Status fills: badges, callouts, rail cards. |
| `--ok` `--info` `--warn` `--bad` | Status text and icons: `+12`, `−3`, a danger button. |
| `--violet-soft` | Meetings in the log. |
| `--focus` / `--focus-ring` | Keyboard focus. Blue, so it never reads as "act now". |

A status is a symbol and a word in a colour, never a fill or an edge:
Done/OK → `--ok`, Running/Checking → `--info`, Waiting/Check → `--warn`,
Failed/Broken → `--bad`, Queued/Off/Cancelled → `--muted`, Needs you → ink with a
yellow dot (`s-act`). The soft fills (`--ok-soft` …) are for icon tiles and the mic only.

### Type

Fonts: IBM Plex Sans (`--sans`, UI), IBM Plex Mono (`--mono`, code), Newsreader
(`--serif`, page and task titles). All are in `static/fonts`.

| Token | Size | Use |
|---|---|---|
| `--t-3xl` | 32 | Page title (serif). 28 on a phone. |
| `--t-2xl` | 24 | Conversation title (serif). |
| `--t-xl` | 20 | Task and timer titles in lists (serif). Hero empty state. |
| `--t-lg` | 17 | Card titles, lede (serif). |
| `--t-base` | 15 | Body. |
| `--t-md` | 14 | Secondary text, buttons, nav, rail. |
| `--t-sm` | 13 | Meta, chips, small buttons. |
| `--t-xs` | 12 | Badges, counts, eyebrows, hints. |

Weights: `--w-regular` 400, `--w-medium` 500, `--w-bold` 600. Do not use 700.
Use tabular numbers on times and counts only (`.when`, `.date`, `.count`, `.badge`).
The `.eyebrow` style (12 px, 600, upper case, wide letter spacing, muted) is for group
labels: sidebar groups, picker labels, table heads, day dividers.

### Dark mode: paper notes on a dark desk

Dark mode is not light mode inverted. The rule: **depth from lightness, outlines quiet,
the yellow note stays bright.**

- The desk (`--paper`) is a calm blue-charcoal, oklch(20% 0.012 260). Things lift off it
  in lightness steps: `--paper-2` 17.5 % (sunken: agent list, code), `--surface` 24.5 %
  (cards, fields, chips), `--bubble` 28 % (an information bubble), `--paper-3` 32 %
  (selected). A soft drop shadow (`--lift`) adds depth; the offset ink shadow becomes a soft
  shadow (`--pop-*`).
- Outlines go quiet: `--bw` is 1.5 px and `--edge` is 18 % white. The strong ink outline is
  a light-mode look. The focus ring stays bright blue.
- The yellow note (`.msg.ask .bubble`) keeps the light yellow, ink text and the ink outline:
  it is a light-mode island (it sets light tokens inside itself). It is the one bright thing
  on the screen, which is what "act now" means. The "need you" pill and the yellow count do
  the same.
- Your bubbles are deep blue (`--bubble-you` oklch(31% 0.04 255)). The main reply chip is a
  warm off-white with ink text: calmer than a second yellow next to the note.
- Every avatar sits on a lighter disc (`--av-disc`), so dark bodies and ink outlines stay
  readable.
- Text: `--ink` oklch(92% 0.012 85), `--muted` oklch(71% 0.012 260). Status words are tuned
  for AA on the desk without neon: ok 79 %, info 78 %, warn 81 %, bad 74 % lightness.
- Only the dark values of tokens change. Do not write dark-only component rules unless a
  token cannot say it.

### Space, shape, size

| Token | Value | Use |
|---|---|---|
| `--s0` … `--s8` | 2, 4, 8, 12, 16, 24, 32, 40, 64 px | All margins, paddings and gaps. |
| `--r1` | 6 px | Small: inline code, ticks, menu items, tags. |
| `--r2` | 10 px | Controls: buttons, fields, nav items, selectable rows. |
| `--r3` | 16 px | Containers: cards, panels, popovers, code blocks. |
| `--pill` | 999 px | Badges, chips, counts. |
| `--hair` / `--bw` | 1 px / 2 px | Passive outline / ink outline. |
| `--pop-sm` `--pop` `--pop-lg` | 2, 3, 4 px offset | At rest / hover / floating. |
| `--control` / `--control-sm` | 40 / 32 px | Button and field heights. |
| `--bar` | 60 px | Top bar. |
| `--page` / `--col` / `--read` | 1200 px / 760 px / 68ch | Page width / conversation and document column / prose line. |
| `--side` / `--rail` | 248 px / 320 px | Agent list and files sidebar / Needs you rail. |
| `--av-xs` … `--av-hero` | 18, 24, 32, 40, 72, 92 px | Avatar sizes (also `AV` in Python). |
| `--z-bar` `--z-pop` `--z-menu` `--z-skip` `--z-toast` | 10, 20, 25, 30, 40 | Layers. |

### Motion

| Token | Value | Use |
|---|---|---|
| `--dur-1` | 80 ms | A press. |
| `--dur-2` | 160 ms | Hover, colour change, a popover opens. |
| `--dur-3` | 320 ms | Something arrives: a toast, a new row. |
| `--ease` / `--ease-pop` | | Standard / a small overshoot (toast, brand mark). |

With `prefers-reduced-motion: reduce`, all durations are 0 and no animation runs.

## Components

Each component has one class. Use the Python helper when there is one.

### Bubble — `speech()` → `.msg`

The core of Bench. Anatomy, top to bottom:

1. **Meta line** (`meta()`): **name** · task #n · time, 13 px, muted. A failure adds a red
   "failed" word here. A permission says "waiting for you".
2. **Bubble** (`.bubble`): 2 px ink outline, corners `18 18 18 4` (the 4 px tail is at the
   bottom left, next to the speaker). Fill by who must act: `--bubble` (information),
   `--bubble-ask` (`.ask`, waits for you), `--bubble-you` (`.from-you`, mirrored tail
   `18 18 4 18`, on the right). `.held` (an answer you can take back) has a dashed outline.
3. **Avatar**: outside the bubble, at its bottom, on the speaker's side. Use the real
   avatar and its state face: `waiting` for a question, `running` for work, `failed` for a
   failure (worried eyes), `done` for a result. 40 px in a conversation, 32 px in the rail.
4. **After the bubble**: reply chips, a reply form, or message actions.

Code in a bubble is a paper slip with an ink hairline (`.slip`, mono). A note from Bench
about the work is not a bubble: it is a small `.msg-line`.

```python
speech(
    ui.av(a.agent, "waiting", AV.lg),
    meta(
        h.Strong(a.agent),
        h.A({"href": TASK.href(a.task_id)}, f"task #{a.task_id}"),
        "waiting for you",
    ),
    h.P("May I run this?"),
    h.Code({"class": "slip"}, "npm test"),
    after=[h.Div({"class": "replies"}, ...)],
    kind="ask",
    key=f"q{a.id}",
)
```

The real renderers: `render_message()`, `render_task_card()` (app/pages/chat.py),
`render_approval()`, `render_failed()`, `render_held()`, `render_person()`
(app/pages/rail.py), `render_sub()` (a subtask's result, app/pages/tasks.py).
A question looks the same in the rail, in Chat and on the task page; only the size changes
(`.thread-sm` makes it compact).

### Reply chips — `.replies` > `.reply`

Your answers, under the bubble, on your side (right-aligned). Round pills, 2 px ink outline.

- `.reply.main`: the likely answer. Filled ink. One per bubble.
- `.reply`: another answer. Ink outline on paper.
- `.reply.no`: a refusal ("No", "Deny"). Red ink outline and red text.
- `.reply.write`: "Write an answer…". Dashed, muted. It opens a `.reply-form`.
- `.reply.quiet`: a way out ("Put away", "Log"). No outline.

The chip says the option the agent gave. A permission card always has the same three:
"Allow once" (main), "Allow for this task", "Deny" (`.no`). Put `*busy(...)` on each chip
that calls the server.

A question stays where it was asked (`render_ask()`): while it waits it is the yellow card;
after, a paper bubble with the question and one `.answered` line under a hairline ("You
allowed: npm test (for this task)", "Not allowed (no answer in 15 min)"). The colour is on
its icon only.

### Log row — `.log-row`

What came in (a meeting, a mail, a file). Not a bubble: nobody said it, it arrived.
A paper card with a hairline: an icon tile (`.tile k-<kind>`: 36 px, rounded square,
pastel fill, 1.5 px ink outline), the title · kind · time, one line, quiet actions.
`render_item()` draws it.

### Task head and task row

- **Task head** (`.task-head`): the agent's avatar with its state face (72 px), a meta
  line (agent · asked by … · status word · time), the title in Newsreader, then small
  chips (project, parent, branch, PR, subtasks, cost). Actions (Cancel, Retry) on the right.
- **Task row** (`.task-row`, `render_row()`): the agent's face, the title in Newsreader,
  the last thing the agent said as a one-line quote, a meta line (agent, project, the
  stacked avatars of its subtask workers with n/m), and on the right the status word and
  the time. The list groups rows: Needs you, Running, Done.

### Button — `.btn`

Ink outline, paper fill, `--pop-sm`. Hover lifts it 1 px (`--pop`). A press moves it
2 px and flattens the shadow. Variants:

- `.primary`: yellow. One per view: Send, New task, Save, Retry on a failure.
- `.ghost`: no outline, muted text. Card actions, quiet head actions (Activity, Check now).
- `.danger`: red text. Cancel a task, Stop a run.
- `.small`: 32 px. Inside cards, rows and the rail.
- `.icon-btn`: icon only, square. Always give an `aria-label`.

```python
h.Button({"type": "button", "class": "btn primary"}, icon("plus"), "New task")
h.Button({"type": "button", "class": "btn small ghost"}, icon("bell"), "Remind me")
h.Button({"class": "btn ghost icon-btn", "aria-label": "Delete"}, icon("trash"))
```

A request in flight: put `*busy("_bname")` on the element whose `data.on` sends it.
It sets `.is-busy`, and the button shows a small spinner. On a form, its submit button spins.

```python
h.Button(
    {"type": "button", "class": "btn small primary"},
    data.on("click", at.post(TASK_RETRY.href(t.id))),
    *busy(f"_bretry{t.id}"),
    icon("refresh"),
    "Retry",
)
```

The microphone (`.mic`, from `Chrome.mic()`) has the button look. Keep its class alone.

### Badge — `badge(status)`

A status: a symbol and one word, the same on every page. No fill and no edge: the colour
is on the symbol and the word. Add a new status to `STATUS` in
`app/layout.py`. Do not write a badge by hand, except for a count summary
(`✓ 11`) where the symbol is in its own `aria-hidden` span.

```python
badge(t.status)  # ● Running, ✓ Done, ✕ Failed …
badge("conn-error")  # ✕ Broken
badge(
    "acct-needs-sign-in"
)  # ! Sign in (an account: acct-signed-in, acct-signed-out, acct-open, acct-cli, acct-api-key)
```

An account row (Settings → Accounts, and the MCP rows in Connections) is a `.status-row`:
the account badge, the name with a `.tag` for its kind, one muted detail line (signed in as,
expiry, scopes), a `.used` line ("Used by …"), then the actions: Sign in (`.primary` only
when an agent needs it and it is signed out), Sign out, Who (a `.popover` form), Test.

### Chip, tag, count, chip button

- `.chip`: a fact (provider, time, "from you"). `a.chip` is a link and gets the ink edge.
  `.chip-av` holds an avatar. `project_chip(agent)` gives a project's colour chip.
- `.tag`: a quiet label next to a name ("lead", "optional", "read every run").
- `.count`: a number. `.count.act` is yellow: only for what needs you.
- `.chip-btn`: a choice you toggle or a word you insert: log filters, @mentions, starters.
  `.active` marks the selected one.

```python
h.Div({"class": "chips"}, badge(t.status), h.Span({"class": "chip"}, "from ", t.requested_by))
h.Span({"class": "count act"}, "3")
h.A(classes("chip-btn", {"active": on}), {"href": url}, "Meetings")
```

### Card — `.card`

A passive panel on the page: `--surface`, hairline, `--r3`, `--s4` padding. Agent
cards, forms, a connect job. `.card.link` is a card you open: ink outline, shadow, lift.
A card never has a coloured edge.

```python
h.Article({"class": "card agent-card"}, ...)
h.A({"class": "card link task-card", "href": TASK.href(t.id)}, ...)
```

### Callout — `.callout`

A result or a problem outside a conversation (a run's error, a gap in the proof). A paper
slip with a hairline; the tone (`.ok` `.bad` `.warn` `.info`) colours its icon only.
Inside a conversation, use a bubble instead. For Markdown, add `.prose`.

```python
h.Div({"class": "callout bad"}, icon("alert"), run.summary)
h.Div({"class": "prose callout ok"}, markdown(t.result))
```

### Form field

A field is a `label` with the input inside it: the label text sits above.
`.fields` puts fields side by side (they wrap). `label.check` is a checkbox with its text.
A form in a panel is `.card-form` (inside a popover) or `.card card-form` (on the page).

```python
h.Form(
    {"class": "card card-form"},
    data.on("submit", at.post(SECRET_PUT.href()), prevent=True),
    *busy("_bsecret"),
    h.Div({"class": "fields"}, h.Label("Name", h.Input(data.bind("s_name")))),
    h.Label(
        {"class": "check"}, h.Input({"type": "checkbox"}, data.bind("a_write")), "It may edit files"
    ),
    h.Button({"type": "submit", "class": "btn primary"}, "Save"),
)
```

Focus: the border turns ink and a blue ring shows. Never a yellow focus.

### Tabs — `.tabs`

Links in a row; the active one has an ink underline (not yellow). A chip at the end
(a filter you can clear) goes to the right.

```python
h.Nav(
    {"class": "tabs", "aria-label": "Filter"},
    *[h.A(classes({"active": k == tab}), {"href": ...}, label) for k, label in TABS],
)
```

### List rows

A list is `ul.rows`. Pick one row type:

- `.status-row`: the status first, then the text, then the date or actions. Tasks, timers,
  connections, secrets.
- `.mini-row`: a mark first (avatar or badge), compact. The rail, subtasks, runs, actions.
- `.split-row`: text left, actions right. Add-ons, branches.
- `.row`: a plain row. Search hits.
- `.rows.dense`: a mono list of commits or changed files.

Give a live row an `id` (`t{id}`, `m{id}`): a repaint keeps it in place, and
`static/js/live.js` highlights only rows with a new id.

```python
h.Ul(
    {"class": "rows"},
    *[h.Li({"id": f"t{t.id}", "class": "status-row"}, badge(t.status), ...) for t in rows],
)
```

### Table — `.table`

Wrap it in `.table-box` (it scrolls on a phone). Heads use the eyebrow style. A row
highlights on hover. `.clip` cuts a long cell with an ellipsis.

### Empty state — `.empty`

One muted line in a list: what is not there, and what to do. `.empty.hero` opens an
empty conversation: a large avatar or icon, a sentence in Newsreader, starters.

```python
h.P({"class": "empty"}, "No tasks here.")
```

### Toast

Set `$_toast` from a handler (`SSE(w).patch_signals({"_toast": "Saved."})`) or dispatch
`bench-toast` from JS. An action that can be undone also sets `$_undo` to the URL that takes
it back: the toast shows an Undo button and stays 8 s. It is a paper card with the ink edge and `--pop-lg`, top right
(bottom on a phone), for 4 s. Write what happened, in a few words.

### Popover and menu

`details.popover` with a `summary.btn` and either `.card-form` (a small form) or `.menu`
(a list of `.menu-item` buttons). `static/js/popover.js` places it, closes others, and
closes on Esc or a click outside. Keep it open across repaints with
`data.preserve_attr("open")`.

### Code and log

- Agent Markdown: `markdown(text)` inside `.prose`. Code blocks get a Copy button and
  colours; ```` ```mermaid ```` is a diagram.
- Raw output: `h.Pre({"class": "log"}, text)`.

### Avatar sizes — `AV`

`ui.av(name, state, AV.md)`. Sizes: `xs` 18 (chips, @mentions), `sm` 24 (meta lines,
system lines, tables), `md` 32 (messages, rows, rail, agent list), `lg` 40 (conversation
title, run title), `xl` 72 (empty conversation), `hero` 92 (agent card).
Under 48 px an avatar only blinks. Do not invent a new size.

## Layout

- Every page uses `Chrome.shell(active, title, *main)`. A page that holds a conversation
  passes `wide=True`: it fills the window and only its list scrolls.
- Page head: `head(title, lede, *actions)`. One title (Newsreader, `--t-3xl`). A lede is
  optional. Actions go right; at most one primary.
- A sub-page starts with `back(href, label)` above the head.
- Sections inside a page use `h2` (sans, 15 px, 600) with a muted icon.
- Widths: a page is at most `--page`; a conversation or a document is at most `--col`;
  prose lines stop at `--read`.
- A task page: the task head, then a two-column grid: the thread (bubbles, then the
  message box) and a calm side column (proof, subtasks, branch, progress, history) of plain
  sections split by hairlines.
- The Log has the rail on the right (`--rail`), with the same bubbles, compact. Chat has the agent list on the left
  (`--side`) and the rail only above 1280 px.
- Breakpoints: 1280 (chat drops its rail), 1100 (search box folds), 960 (nav icons only),
  900 (one column; the Log rail moves on top), 760 (search becomes an icon), 700 (phone).
  Every page must work at 390 px with no sideways scroll.

## States and motion

- **Hover**: pressables lift 1 px and the shadow grows; ghost things get `--paper-2`.
- **Press**: the shadow collapses and the thing moves 2 px into it.
- **Focus**: `:focus-visible` draws a 2 px blue outline; fields draw a blue ring.
- **Disabled**: half opacity, no shadow, `not-allowed` cursor.
- **Busy**: `busy()` → `.is-busy` → a small spinner on the button.
- **New**: a row with a new id that arrives by a live stream slides in and glows for a moment.
- **Running**: the badge dot pulses; a big avatar bobs.
- **Faces**: an avatar's eyes always show the state of what it talks about.
- Motion is quick (80–320 ms) and never loops on anything but a running state.
  Nothing bounces except the toast and the brand mark, a little.

## Writing

- Labels are one or two plain words: "New task", "Retry", "Hand to…", "Check now".
- A status is one word. A time is `when()`: "14:50", "Yesterday 09:10", "5 Dec 14:50".
- No jargon in the UI: not "thread", "provider CLI", "event", "payload".
- A toast says what happened: "Saved.", "#12 → github", "Too late: the agent has your answer."
- An empty state says what is missing and what to do next.
- If a label needs a sentence, make the feature simpler.
- Icons come from `icon(name)`. No emoji.

## Making a new page

1. Add the route to `app/urls.py`, the page class to `app/pages/<area>.py`, one line in
   `app/main.py`.
2. Render with `Chrome.shell()`, then `head()` (and `back()` on a sub-page).
3. Build from the components above. Look on `/design` first. If you need a new look,
   add it as a variant of a component, with tokens, and show it on `/design`.
4. Statuses with `badge()`, times with `when()`, icons with `icon()`, avatars with `AV`.
5. At most one `.primary` button in a view. Yellow only for what needs the user now.
   No edge stripes, no left borders, no coloured boxes: put colour on a word or a symbol.
   If an agent says it, it is a bubble (`speech()`); if it arrived, it is a log row.
6. Live lists: give rows ids; put `busy()` on actions that call the server.
7. Check it at 1280 and 390 px, light and dark, with the keyboard (Tab shows the ring).
8. Run `just check`. It must be green (the page check reads every page).
