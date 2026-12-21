# The board: cards, stages, views

## Intent

The user works on many tasks at the same time: PRs, security issues, escalations, reviews.
Each task has one or more Claude Code sessions.
The board shows every task with its stage, and it opens the right session for a task with one action.
The board is local and personal. Task text does not leave the machine.

## How it works

### Files

The board home is `~/.orch/brain/board/`. The environment variable `KANBAN_BOARD_HOME` changes it.
`kanban/paths.py` holds every file location.

| Path in the board home | Content |
|---|---|
| `cards/<card-id>.md` | One file for each card on the board. |
| `archive/<card-id>.md` | Archived cards. |
| `live/<session-id>.json` | One record for each open Claude Code session (see `iterm.md`). |
| `cache/` | Caches and states of the background work. All of it can be built again. |
| `journal.jsonl` | The journal of card changes. |
| `config.json`, `review-interests.json`, `intake-identity.json` | Local configuration (optional). |
| `server.log`, `hook.log` | Logs of the server and of the hook. |

The card files are the single source of truth. The web page, the terminal board, the command line and Claude read and write only these files.
Session details (title, folder, last activity, PRs) come from the session files of Claude Code in `~/.claude/projects/`. The board does not copy them into cards.

### The card file

A card file has a TOML header between two `+++` lines, then a Markdown body (`kanban/cardfile.py`).
The file name is the card ID: lower-case letters, digits and `-`, at most 64 characters.

```
+++
title = "Limit the retries of a merge"
kind = "fix"
stage = "pr"
priority = "P2"
dir = "/path/to/app"
links = [
  "https://github.com/example-org/app/pull/101",
]
created = "2026-12-14T09:00:00Z"
updated = "2026-12-15T10:30:00Z"
source = "https://github.com/example-org/app/issues/100"

[[sessions]]
id = "0b6f6c1e-5a43-4c0e-9a55-3d1c2f7e8a10"
title = "Retry limit of merges"
role = "fix PR"
current = true
linked = "2026-12-14T09:05:00Z"
+++
Open the PR for the retry limit

- [ ] add a test
```

The first line of the body that has text is the next step of the card. The rest of the body holds notes and a checklist.

| Field | Meaning |
|---|---|
| `title` | One line. Required. |
| `kind` | One of the kinds below. Required. |
| `stage` | One of the stages below. Required. |
| `priority` | `P0` to `P4`. Required. |
| `dir` | The folder where new sessions of the card start. Required. |
| `links` | A list of http(s) URLs: PRs, issues, CI reports. Required (can be empty). |
| `created`, `updated` | UTC times, `YYYY-MM-DDTHH:MM:SSZ`. Required. |
| `updated_by` | Who wrote the card last: `session`, `refresher` or `web`. |
| `source` | The page the task came from: an issue, an incident, an escalation or a Slack thread. |
| `summary`, `summary_updated`, `summary_by` | The summary, its time and its writer (see `summaries.md`). |
| `waiting_for`, `waiting_since` | What the task waits for while it moves at its normal pace, and since which date. |
| `blocked_by` | What blocks the card. The stage `blocked` needs it. |
| `deferred_until`, `deferred_reason` | An optional date and reason of a `deferred` card. |
| `resume_stage` | The stage that a `blocked` or `deferred` card returns to. |
| `deadline` | An optional date: a security SLA, a promise in an escalation. |
| `memory` | The file name of the memory note of the task. |
| `ci_verdict`, `ci_note`, `ci_head` | A judgment of the current CI failure (see `prs.md`). |
| `origin` | `suggested`: the review search found the card (see `intake.md`). |
| `fit`, `fit_why` | Review cards: how well the review fits the user (see `intake.md`). |
| `archived`, `outcome` | The date and the outcome line of an archived card. |
| `[[sessions]]` | The linked sessions: `id`, `title` (at link time), `role`, `current`, `linked` (the time of the link). |

The board checks every card when it reads and when it writes it (`validate` in `kanban/model.py`).
A card with an unknown field, a missing required field, a bad date or a link that is not http(s) is an error.
The views show the error. They do not skip the card silently.

### Stages

A card is in one of two rows. A card of kind `review` is in the review row. Every other card is in the work row.

Work row:

| Stage | Meaning |
|---|---|
| `new` | The intake found the task. The user did not look at it yet. |
| `backlog` | Not started. |
| `investigate` | Reproduce the problem. Find the root cause. |
| `design` | A spec or a plan that the user agreed to. |
| `code` | Implement. Run the local tests. |
| `pr` | The user's move on an open PR: CI to fix or to judge, bot or review threads to answer, changes requested. The sync PR counts as CI. |
| `review` | The reviewers' move. Nothing is left for the user. The PR waits for approval. |
| `merge-queue` | Approved and in the merge queue of GitHub. Nobody's move: the queue merges the PR. |
| `backports` | Merged. Backports or the sync PR are left. |
| `watch` | Shipped. The task waits for the deploy or for proof that the fix works. |
| `done` | Finished. |

Review row:

| Stage | Meaning |
|---|---|
| `new` | A suggested review that the user did not look at yet. |
| `to-review` | A review that is the user's: requested from the user, or taken by the user. |
| `reviewing` | The review is in work. |
| `findings-drafted` | The findings are written but not posted. |
| `posted` | The review is posted. |
| `merge-queue` | The review is posted and the PR is in the merge queue. |
| `done` | The PR is merged or closed. |
| `taken` | A suggested review that a colleague reviewed first. |

Side stages, in both rows:

| Stage | Meaning |
|---|---|
| `blocked` | The task cannot move until something else occurs. It needs `blocked_by`. |
| `deferred` | The user put the task off on purpose. A date and a reason are optional. |

A card that goes to a side stage remembers its stage in `resume_stage`. `board resume` returns it there.
The waiting flag is different from `blocked`. Waiting is the normal pace of a stage: CI runs, a reviewer has the PR. Blocked means that the task is stuck.
The board refuses a stage of the other row.

### Kinds and priorities

Kinds: `fix`, `feature`, `crash`, `review`, `incident`, `escalation`, `security`.
`feature` is all work that is not a bug fix: new functions, performance work, refactoring, tools.
`crash` is a crash, a segmentation fault or an abort.
`review` is a review of the PR of another person.

| Priority | Meaning |
|---|---|
| `P0` | Most urgent. Every urgent security issue. |
| `P1` | Security issues of low emergency, crashes, issues that need more attention. |
| `P2` | The default. |
| `P3` | Better to do. |
| `P4` | Maybe some time. |

A review card can have a security marker. Then its kind badge reads "security review".
A review card gets the marker when its PR has a security label of the configuration, or when its PR or issue is also on a security card.
A work card shows only its own kind. The kind filter `security` shows security cards and marked reviews.

### The store and write conflicts

`kanban/store.py` reads and writes the card files.

- A write replaces the whole file: the store writes a temporary file and renames it.
- All writers take one lock file (`cards/.lock`).
- A writer gives the modification time of the file that it read. When the file changed since then, the store refuses the write with a conflict.
- A new card cannot take the ID of a card on the board or in the archive.
- Every write records who wrote: `session` (the command line), `web` (the page) or `refresher` (a background run, the intake, the review search).
- After every write the store adds a line to the journal.

The web page answers a conflict with a reload. On the card page the text that the user typed stays, and a second "Save" applies it to the new version.
The hook reads the card again one time when its write has a conflict.

### Actions

`App.act` in `kanban/app.py` is the single entry for changes. The command line, the web page, the terminal board and the Chrome extension use it.

| Action | Effect |
|---|---|
| `new` | Create a card from a title, or from a source alone (see `intake.md`). |
| `move`, `resume` | Move a card to a stage; return a `blocked` or `deferred` card to its stage. |
| `wait`, `unwait` | Set or clear the waiting flag. |
| `set`, `source`, `add-link` | Set fields (`title`, `kind`, `priority`, `deadline`, `links`, `dir`, `memory`, `body`), the source, or one more link. |
| `summary` | Set the summary. A line `Next: ...` in it becomes the next step. |
| `ci`, `fit` | Judge a CI failure; record the fit of a review. |
| `link`, `unlink`, `role`, `retire`, `restore` | Link or unlink a session; set its role; mark it not current or current again. |
| `open`, `start` | Open a linked session; start a new session for a card (see `iterm.md`). |
| `refresh`, `summaries` | Ask for summary runs; pause, resume or clear them (see `summaries.md`). |
| `prs`, `intake`, `reviews` | Ask the server to read the PR states, or to look for new tasks or reviews now. |
| `archive` | Take a `done` card off the board. |

The next step has one place: the first line of the body.
A line `Next: ...` in a summary moves to the first line of the body, and the stored summary does not repeat it.
When the first line of the body is a list item or a heading, that line stays and the step goes above it.

`board archive <card> "<outcome>"` moves the file of a `done` card to `archive/`.
It adds a dated line with the outcome to `archive.md` in the folder above the board home.
`board show` still prints an archived card, and `board list --archived` lists the archived cards.

The command line is `board` (`kanban/cli.py`). `board --help` lists the commands:
`list`, `show`, `new`, `move`, `resume`, `wait`, `unwait`, `set`, `source`, `summary`, `ci`, `fit`, `read`, `link`, `unlink`, `role`, `retire`, `restore`, `open`, `start`, `archive`, `refresh`, `refresher`, `activity`, `prs`, `report`, `intake`, `reviews`, `forget-stale`, `serve`, `tui`, `hook`.

### The web board

The server (`kanban/server.py`) serves the page at `http://127.0.0.1:4747`. A launchd user agent, `com.orch.kanban`, starts it at login.
The page is plain HTML, CSS and JavaScript without a build step: `web/index.html`, `web/common.js` (shared helpers), `web/board.js` (the board page), `web/style.css`.

The header has these controls:

- The filters: kind, priority, text. "Clear filters" removes them. The filters are in the address of the page.
- "+ New card": asks for the link of a source, or for a title.
- "Find new tasks": runs the intake and the review search now.
- "Read PR states": reads every open PR and issue from GitHub now. It writes no summary.
- The status of the summaries: `Summaries: idle · N waiting · N of 200 today · next HH:MM`, then the time and the result of the last task search. `paused` shows in amber.
- "Week report" and "Activity log".

An element with a `data-help` text shows that text in a box below it after 0.3 seconds. Times are in 24-hour form.

Below the header are the error bar, the "My move" list, the two rows, and the list of unlinked sessions.

- Each row has one column for each stage. `blocked` and `deferred` are at the right. `deferred` is collapsed until the user opens it. An empty column is narrow.
- A column sorts its cards by priority, then by kind (see the weights below), then by the last update. The `new` column of the review row sorts by fit first.
- `done` and `taken` show the cards of the last 14 days. Older cards stay as files.
- A column header has a refresh button for the summaries of its cards, a switch "summary" that hides the summaries of the column, a switch "status" that hides the PR status rows of its cards (the track of each PR, CI, Review, Merge), and the count. The "status" switch is off in the two `done` columns until the user changes it: a finished card needs no CI line. The browser keeps both choices. With a filter the count reads "matching / all".
- A drag moves a card to another column of its row. The quick moves on the card do the same with one click.

A card on the board shows, from the top:

1. The badges: priority, kind, deadline (red when 3 days or fewer remain), fit, "suggested".
2. The source, and the PRs with their families (see `prs.md`).
3. The current sessions: role, a dot when the session is open now, the last activity. A session without activity for 14 days is dimmed. Sessions that are not current are folded under "Old sessions".
4. The title.
5. The status block: a label column and a value column. "Next" is the next step. Then "Blocked", one track for each PR of a work card, and "Waiting". Red: the user must act. Amber: wait. Green: done. Grey: not started.
6. The summary: 4 lines, with "more".
7. The related links: links that are not PRs.
8. The state of the summary run, when it is not `ok`.
9. "moved from <stage> by the board: <reason>" with "undo", for 24 hours after the board moved the card by itself (see "Stage suggestions" in `prs.md`).
10. A suggested stage as a button, when the board does not make the move by itself: the move is the user's decision, or the user moved the card back.

The top line of a card also has the quick moves, at its right. They show when the pointer is on the card.
"→ <next stage>" moves the card one stage further in its row. A blocked or deferred card has "↩ <stage>" in its place, which takes it back.
The "⋯" list moves the card to any stage of its row.

The page draws references in a short form and makes them links.
A GitHub URL or a long reference such as `app-private#N` becomes the short form from the configuration, for example `private#N`.
Another URL becomes its host name. A commit hash becomes its first 7 characters.
A bare `#N` links to the PR or issue of the card that has this number, else to the default repository.

The page asks the server for a version every 2 seconds and loads the board again when the version changed.
The version changes when a card, a session, a PR state, a family or the state of the summaries changes.
A redraw keeps the card that the user looks at in its place.

"Unlinked sessions" lists the sessions of the last 14 days that no card links (at most 30).
When a PR of the session is a link of a card, the list offers that card. Nothing is linked without an action of the user.

### The card page

A click on a card opens `http://127.0.0.1:4747/card/<id>` (`web/card.html`, `web/card.js`).
Cmd-click or a middle click opens the page in its own browser tab. A tab that shows the card already comes to the front.

- The header: the badges, the tracks, and the move box. The move box shows the user's move, or what the card waits for, or what blocks it, and the next step. The user edits the next step there.
- The buttons: "Open session", "New session", "Refresh", "Move to", "Resume", and "Archive" for a `done` card.
- "Summary": the full summary, its age and writer, the reason of the fit.
- "PRs and issues": a table with the source, each PR with its family as a tree, and the related links. The editor changes the source and the links.
- "Body": the body after its first line, as simple Markdown.
- "Fields": title, kind, priority, stage, waiting, deadline, folder, memory note.
- "Sessions": the role of each session, "Open", "Not current" or "Current", "Unlink", "New session", "Link session".
- "Recent activity": the last background runs of this card.

Each section saves on its own. While the user edits a section, a change of the card does not rebuild the page: the page shows a note with "Reload".

### The terminal board

`board tui` runs the terminal board in an iTerm2 pane (`kanban/tui.py`). It uses the same view model as the page (`kanban/view.py`).
It shows one row at a time and scrolls the columns sideways, so every stage can be reached.
It reads the board again every 2 seconds.

| Key | Action |
|---|---|
| Arrows | Move between columns and cards. |
| `Tab` | Change the row. |
| `Enter` | Open the first current session of the card. Without a session, offer to start one. |
| `s` | Show the card: fields, what is left on its PRs, summary, links, body, sessions. |
| `r` | Ask for a summary run of the card. |
| `n` | Start a new session for the card. |
| `m` | Move the card. |
| `l` | Link an unlinked session to the card. |
| `e` | Open the card file in `$EDITOR`. |
| `/` | Filter: `k:fix,security p:P0 mine <text>`. |
| `u` | The list of unlinked sessions. |
| `q` | Quit. |

### My move

"My move" is the list of cards whose next action is the user's, each with the action as a command (`kanban/moves.py`).
The web page shows it as a list above the rows. The terminal board has the filter `mine`.

| Card | The move |
|---|---|
| Work card in `new` | "Triage: set kind, priority and stage". |
| Work card in `investigate`, `design`, `code` | Its next step. |
| Work card in `pr` | The first thing that is left (see `prs.md`): a CI failure to check or to fix, threads to answer, requested changes, the red CI of a sync PR. Or "Create the backports" when all PRs are merged. Or "Merge" when all open PRs are approved, without open discussions, with CI green or judged unrelated. |
| Work card in `backports` | The first backport that needs the user. Or "Move the card to watch" when all backports are merged or declined. Without backports found: its next step. |
| Review card in `new` (not suggested), `to-review`, `reviewing` | "Review" the PR. |
| Review card in `findings-drafted` | "Post the findings". |
| Review card in `posted` or `merge-queue` | "Look again", when the author answered threads of the user or pushed after the review (see `prs.md`). |

These cards are not the user's move: `blocked` and `deferred` cards, cards with a waiting flag, cards in `backlog`, `watch`, work `review`, `merge-queue`, `posted`, `done`, `taken`, and suggested reviews in `new`.
One exception: "Look again" wins over the waiting flag of a posted review.

The list sorts by weight, then by the kind of move, then by the last update.
The weight of a card is the sum of its priority points and its kind points.

| Priority | Points | Kind | Points |
|---|---|---|---|
| `P0` | 100 | `security` | 30 |
| `P1` | 80 | `crash`, `incident` | 25 |
| `P2` | 60 | `escalation` | 20 |
| `P3` | 40 | `fix`, `review` | 10 |
| `P4` | 20 | `feature` | 0 |

The kinds of move, the most blocking first: finish a PR, someone waits for the user, triage, work.

### The journal and the week report

The store adds one line to `journal.jsonl` for every card write that changes something a report needs (`kanban/journal.py`):
created, stage (from, to), summary (the text), links, source, waiting, priority, kind, next step, archived (the outcome).
The PR poll adds a line when a PR of a work card changes on GitHub: merged, closed, approved, changes requested, entered the merge queue.
Each line has the time, the card, its title and kind, and the writer: `session`, `web`, `refresher` or `github`.
The file is never trimmed and never leaves the machine. A line that cannot be read is an error, because the report would be wrong.

The report has two forms (`kanban/report.py`). The default period is this week from Monday.

The weekly update is the form that people post in the team thread. It is short: the aim is 10 to 20 lines.
`board report [--since D] [--until D]` prints it as Markdown. `GET /api/report` gives it as lines of text and links (`compact`).
The "Week report" button shows it with the buttons "This week", "Last week" and "2 weeks".
"Copy for Slack" puts it on the clipboard as rich text and as plain text, so the short references stay links after a paste.
Slack reads `#` with 3 or 6 hex digits as a colour and shows a colour square next to it, so a reference such as `#123456` got one. The copy puts a zero-width space after such a `#`: the reference looks the same and stays short.
The links live only in the rich text. Slack drops the rich text, and every link with it, when the plain text of the paste has a backtick: it then reads the paste as markdown. Tested on 2026-12-21 with pastes into Slack: the same lines kept their links without backticks, and lost them with backticks in the plain text only. So the copy writes a word in backticks as rich-text code and leaves no backtick in either form.
Not tested: other markdown marks in a title, such as `*` or `~`.

| Section | What it lists |
|---|---|
| `Merged:` | One line for each PR that merged in the period: the title of the PR, its short reference, and the source of its card in brackets. |
| `Ongoing:` | One line for each open PR of a card that changed in the period, with one state: `draft`, `merge queue`, `approved`, `in review`, `CI`, `waiting for review`. |
| `Escalations and incidents:` | Escalation and incident cards without a PR in the two sections above: the source, the title, the stage. |
| `Other:` | Other cards that the user or a session changed and that have no line above: the title, the source, the stage. Cards in `new`, `backlog`, `deferred` and `blocked` are left out. |
| `Reviews:` | One line: the PRs whose review the user posted in the period. |

A section without items is left out. A PR that is on two cards has one line. A period longer than 7 days starts with "For N weeks:".
A PR counts as merged in the period by its merge time on GitHub. When the board has no merge time yet, the day the board noticed the merge counts.
A card that nobody changed in the period is in the report when one of its PRs merged in the period.
The title of a line is the title of the PR on GitHub; without it, the title of the card.
Only the PRs themselves are listed. A sync PR or a backport has no line, also when its PR is on another card or on none.
A review card about one of the user's own PRs is not in "Reviews".
A card without a PR says where it stands in plain words: `investigating`, `in progress`, `watching`, `design`, `done`.
In the dialog, every line has a "×" that takes it out of the copy; a section that loses all its lines goes too. The lines come back when the report opens again.

The details are the long form: `board report --details`, the `markdown` field of `GET /api/report`, and the "Details" button.
They have one section for each card that the user, a session or GitHub changed in the period, by priority. A section has:

- the path of the stages;
- the PRs that were linked, approved and merged;
- the outcome of the archive;
- the last summary that the user or a session wrote, else the summary of the board, marked so.

The section "Also" counts what only the board did.

### Local configuration

Everything that is specific to an organisation is in the local file `config.json` in the board home, not in the code (`kanban/config.py`).
All keys are optional. An unknown key is an error.

| Key | Meaning |
|---|---|
| `owner` | The GitHub owner that the intake and the review search look in. |
| `default_repo` | `owner/name`: a bare `#N` in a text is a PR or issue of this repository. |
| `repos` | For each repository: the prefix of card IDs, the short reference (with `{n}`), the kind of the cards from its issues, and whether its issues can be security issues. |
| `security_title` | A pattern for the title of a security issue. |
| `security_labels`, `not_security_label` | The labels of security issues and PRs, and a label that takes the mark back. |
| `crash_labels` | The labels of crash issues. |
| `sync_head`, `sync_repo` | The pattern of the head branch of a sync PR, for example `^sync/pr/(\d+)$`, and its repository. |
| `backport_head` | The pattern of the head branches of backports. |
| `bots` | Accounts that review as bots but that GitHub does not mark as bots. |
| `ci_reports` | For each repository: the page of its CI reports. |
| `default_dir`, `memory_dir` | The folder of new sessions, and the folder of the memory notes. |
| `extension_ids` | The Chrome extensions that can send actions (see `extension.md`). |

Without the file the board uses general defaults: no owner filter, references as `name#N`, the label `security`, the label `crash`, no sync PRs.
The page gets the default repository and the reference forms together with the board data.
The tests use a made-up organisation (`example-org/app`, `example-org/app-private`).

Two more local files are optional: `review-interests.json` and `intake-identity.json` (see `intake.md`).

### Security of the local server

- The server listens on `127.0.0.1` only. `make_server` refuses another address.
- Every request must name the board in its `Host` header: `127.0.0.1:<port>` or `localhost:<port>`. This stops DNS rebinding.
- The only request that changes data or starts a process is `POST /api/action`. It must carry the token of the page in `X-Board-Token` and an `Origin` that the board accepts.
- The token is random and new at each start of the server. The server puts it into the pages that it serves.
- The accepted origins are the board itself and `chrome-extension://<id>` for the IDs in `extension_ids`. The default is the ID of the board's own extension.
- The server sends no CORS headers, so a page of another site cannot read the board page or its token.
- The pages have a strict content security policy: scripts, styles and connections only from the board itself.
- A request body is at most 1 MiB. The server writes a refused action to `server.log`.
- A link on a card must be an http(s) URL, so a `javascript:` link cannot run in the page.
- The pages put card text into the document as text, never as HTML. Card text can come from GitHub and Slack.

## Decisions

- 2026-12-14: The user decided on a kanban board. A card is one task: a description and a stage. A card links the Claude Code sessions of its task.
- 2026-12-14: The user decided on two views of one board: a local web page and a terminal board in an iTerm2 pane. The terminal board is good next to the sessions and weak for many cards, so it adds to the page and does not replace it.
- 2026-12-14: A local web page, not Linear and not a cloud agent platform. Reasons: task text stays local, a browser link cannot resume a local session without one more application, and Claude can change card files directly.
- 2026-12-14: The board replaces the Markdown task list (`~/.orch/brain/tasks.md`) and the status part of "Active Projects" in the memory index of Claude (user). Reason: one task list. A second list that drifts from the first is a failure.
- 2026-12-14: Claude keeps the cards current. A short rule in the global `CLAUDE.md` of the user tells Claude to keep the card of its task current, to create a card for new work, and to move a card when the work of a stage is done. The "Active Projects" lines of the memory index hold only the link to the note and the card ID, never a status. The user approved both edits.
- 2026-12-14: A one-time pass built the cards from the task list and from the "Active Projects" lines. The user reviewed the result. Projects that were finished went to the archive note, not to cards.
- 2026-12-14: Not in scope: use from a phone or another computer, more than one user, sync with Linear or GitHub Projects, time records, estimates, sessions on other hosts.
- 2026-12-14: Task text must not leave the machine, because cards include security issues and escalations.
- 2026-12-14: The card files are the single source of truth. Session details are read from the session files and not copied. One exception: the title of a session at link time, so that a session whose file expired still shows a name.
- 2026-12-14: A malformed card file is an error that the view shows, never a silent skip. A linked session whose file Claude Code removed is "expired": a normal state, not an error.
- 2026-12-14: The user decided the stages of the work row and of the review row. `pr` is the user's move and `review` is the reviewers' move.
- 2026-12-14: `blocked` and `deferred` remember the stage that the card left. The waiting flag is separate from `blocked`: waiting is the normal pace, blocked is stuck.
- 2026-12-14: The kinds `feature` and `crash` were added. The stage `new` was added for tasks that the intake finds (user). The stage `taken` was added for suggested reviews that a colleague did (user, also 2026-12-15).
- 2026-12-14: The priorities are `P0` to `P4` (user).
- 2026-12-14: The weight of a card is priority points plus kind points, so that a `P1` security card goes above a `P0` feature (user). Columns sort by priority first.
- 2026-12-14: "My move" is one list across all columns: what to advance now, by priority, with the reason (user).
- 2026-12-14: A card opens on its own page, and "Back" returns to the board (user).
- 2026-12-14: A session on a card has a role and a "current" flag, because a card often has several sessions that do different work (user). One session can be linked to more than one card, because some sessions cover several PRs.
- 2026-12-14: The user sets `"cleanupPeriodDays": 365` in `~/.claude/settings.json`. Reason: Claude Code deletes session files after 30 days without activity, and cards live longer.
- 2026-12-14: A write replaces the whole file and is refused when the file changed since it was read.
- 2026-12-14: `done` shows the last 14 days.
- 2026-12-14: Python 3 with the standard library, and a page without a build step, so that nothing needs an install.
- 2026-12-14: Every request that changes data or starts a process must prove that it comes from the board page. Reason: a page from the internet must not make the local server start processes.
- 2026-12-14: The code is in `~/.orch/kanban/`, a git repository.
- 2026-12-15: The user added the stage `merge-queue`: approved and in the merge queue, nobody's move.
- 2026-12-15: The layout of a card: badges, source and PRs, sessions, title, status block, summary, other links. The status block has fixed labels and colours by whose move it is.
- 2026-12-15: The next step has one place, the first line of the body. The summary runs and the sessions set it with the `Next:` line of a summary.
- 2026-12-15: The page shortens references, because long references waste the narrow card (user).
- 2026-12-15: Only review cards get the security marker, as part of the kind badge. A work card keeps its own kind (user).
- 2026-12-15: The journal and the week report were added. The journal starts on 2026-12-15; earlier changes are not recorded. This replaced the first decision that reports are not in scope.
- 2026-12-15: Everything that is specific to the user's organisation moved to the local file `config.json`. The tests use a made-up organisation.
- 2026-12-18: The report got the form of the weekly update (user: "format it with the best practice and compact"). The form follows how the team posts its updates: own work and reviews only, one line per PR with its title and one link, related items in sections, the state in one word, no plans and no greeting. The long report stays as "Details".
- 2026-12-18: The PR status rows can be turned off per column, and are off in `done` (user: "for the cards in done, lets do not write CI and Pr status, or make this configurable like summary check box").
- 2026-12-16: The header buttons got clear names ("Find new tasks", "Read PR states", "Week report", "Activity log"), and help boxes replaced the tooltips of the browser.
- 2026-12-18: The status block of a work card shows one track for each PR (see `prs.md`).
- 2026-12-18: The "My move" rules moved from the view module to `kanban/moves.py`. The page script `web/app.js` became `web/common.js` and `web/board.js`.

## Limits

- One user, one machine. The server has no accounts and no remote access.
- macOS only: launchd starts the server, and iTerm2 holds the sessions.
- The target for the page and the terminal board is under 1 second with 100 cards. The design logs record no measurement.
- The page has no control for the "My move" filter. It shows the "My move" list. The terminal board has the filter `mine`.
- The journal has no entries before 2026-12-15.
- Some paths under `~/.orch` are fixed in the install scripts and in the text that the hook gives to sessions. `KANBAN_BOARD_HOME` does not change them.
