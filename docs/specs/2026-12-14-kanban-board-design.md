# Kanban board for tasks and Claude Code sessions — design

Date: 2026-12-14. Status: approved by the user on 2026-12-14.

## Intent

The user works on many tasks in parallel: PRs, security issues, escalations, reviews. Each task has one or more Claude Code sessions. Today the tasks are a Markdown list (`~/.orch/brain/tasks.md`, about 40 items), and nothing records which session belongs to which task. The user wants one board that shows every task with its stage, and that opens the right session for a task with one action.

The user rejected a cloud agent platform for this. The board is local and personal.

## Decided by the user

- A kanban board. A card is one task: a description and a stage.
- A card links the Claude Code sessions opened for its task.
- Two views of the same board:
  1. A local web page on the Mac, served by a small local server.
  2. A terminal board in an iTerm2 pane, used with the keyboard.

## Goals

- One task list. The board replaces `tasks.md`, and also the status part of the "Active Projects" list in Claude's memory index (the project's `MEMORY.md`). *(User decision.)*
- See all tasks by stage at a glance, in both views.
- From a card: open a linked session, or start a new session that is linked automatically.
- Link a session that is already open to a card with one short command in that session.
- Claude keeps the cards current (stage, next step, links), as it keeps `tasks.md` current today.

## Non-goals

- Access from a phone or another computer.
- More than one user.
- Sync with Linear, GitHub Projects or any other service.
- Time tracking, estimates, reports.
- Claude sessions that run on other hosts. All sessions run on the Mac.

## Anti-goals (failure even if it works)

- The board becomes a second list that drifts from another list.
- Task text leaves the Mac. Cards include security issues and escalations.
- Every session needs manual bookkeeping to show up on the right card.
- A click starts a second process on a session that is already open.
- A web page from the internet can make the local server start processes.
- The page or the terminal board is slow to open (target: under 1 second with 100 cards).

## Constraints

- macOS, iTerm2. The iTerm2 command-line tool is `~/.config/iterm2/it2`. `it2 tab new --command <cmd>` opens a tab that runs a command; `it2 session focus <id>` brings a session to the front.
- Claude Code keeps one file per running process, `~/.claude/sessions/<pid>.json` (`pid`, `sessionId`, `cwd`, `name`, `status`), but without `ITERM_SESSION_ID`.
- Claude Code deletes session `.jsonl` files after `cleanupPeriodDays` (default 30) without activity. Cards can live longer than that, so the user sets `"cleanupPeriodDays": 365` in `~/.claude/settings.json`. *(User decision.)*
- `/clear` keeps the same Claude process and tab but gives it a new session ID. The user uses `/clear` often (185 times in the history).
- Claude Code CLI flags that exist today: `--session-id <uuid>` (start a session with a given ID), `--resume <id>`, `-n/--name <name>` (display name), `--append-system-prompt <text>`.
- Session files: `~/.claude/projects/<encoded-dir>/<session-id>.jsonl`. Records carry `cwd`, `sessionId`, an `ai-title` record (`aiTitle`), and `pr-link` records (`prUrl`, `prNumber`, `prRepository`). Use these for titles, directories and PR matches.
- `~/.claude/settings.json` already has hooks on `SessionStart`, `SessionEnd` and `UserPromptSubmit` (another tool's status hook). New hooks are added beside them; the existing ones keep working.
- Claude cannot edit `~/.claude/settings.json` in auto mode. The builder prepares the hook entries, and the user applies them.
- The user's global `CLAUDE.md` tells Claude to keep `tasks.md` current ("Brain System"). That text changes to point at the board. The user approves that edit.
- Fail fast: a malformed card file is an error shown in the view, never skipped silently.
- The server listens on `127.0.0.1` only.

## Approaches considered

1. **Local web page on the Mac** — picked. Task text stays local; opening a session needs local code anyway; Claude edits card files directly.
2. **Linear** — rejected. Task text goes to the company Linear. A browser link cannot resume a local session without an extra URL-handler app. Updates go through API calls.
3. **Terminal board in an iTerm2 pane** — picked as the second view. Good next to the sessions; weak for reading many cards, so it complements the web page and does not replace it.

## Design

### Data

Location: `~/.orch/brain/board/` (inside the existing knowledge base, next to `tasks.md`, which it replaces).

- `cards/<card-id>.md` — one file per card. `<card-id>` is a short slug, for example `inc1001-example`. Front matter fields:
  - `title` — one line.
  - `kind` — `fix`, `feature`, `crash`, `review`, `incident`, `escalation` or `security`. Used for filters. `feature` is any work that is not a bug fix: new functionality, performance work, refactoring, tooling (added 2026-12-14). `crash` is a crash, segfault or abort; the intake gives it to issues with a crash label of the config, with priority P1 (added 2026-12-14). `review` means a review of another person's PR, and it puts the card in the review row.
  - `stage` — where the task is in its life *(user decision, 2026-12-14)*:
    - Work row (every kind except `review`): `backlog`, `investigate` (reproduce, root cause), `design` (spec or plan agreed with the user), `code` (implement, local tests), `pr` (the user's move on an open PR: CI to fix or to judge, bot or review threads to answer, changes requested; the sync PR counts as CI), `review` (the reviewers' move: nothing is left for the user, the PR waits for approval; user, 2026-12-14), `merge-queue` (approved and in GitHub's merge queue: nobody's move, the queue merges it; user, 2026-12-15; the board suggests it when every open PR of the card except a sync PR is in the queue, suggests `backports` when all are merged, and `pr` or `review` when a PR left the queue without a merge), `backports` (merged; backports or sync PR left), `watch` (shipped; waiting for the deploy or for proof that the fix works), `done`.
    - Review row (`kind: review`): `to-review`, `reviewing`, `findings-drafted` (written, not posted), `posted`, `done`.
    - Both rows also have `blocked` and `deferred`:
      - `blocked` — the task cannot move until something else happens (another PR merges, a decision, an access). Requires `blocked_by`.
      - `deferred` — the user put the task off on purpose. Optional `deferred_until` (a date) and a reason.
      - Both remember `resume_stage`, the stage the card left; unblocking or resuming returns the card there. *(My call.)*
  - `waiting_for`, `waiting_since` — optional, in any stage: what the task waits for while it still moves normally (for example "CI on #12345", since 2026-12-11). The difference from `blocked`: waiting is the normal pace of a stage (CI runs, a reviewer has the PR); blocked means the task is stuck. *(My call.)*
  - `priority` — `P0`, `P1` or `P2` (as in `tasks.md` today).
  - `deadline` — optional date (security SLA, a promise in an escalation).
  - `links` — list of URLs (PRs, issues, escalations, CI reports).
  - `memory` — optional path to the matching memory note in `~/.claude/projects/.../memory/`.
  - `dir` — the directory where new sessions for this card start (default: `default_dir` of the config; worktrees differ).
  - `sessions` — list of linked sessions. For each: the session ID, its title at link time, a `role`, and a `current` flag. *(My call: the title is the one session detail copied into the card, so that a session whose file expired still shows a name.)*
    - A card often has several sessions that do different work, and some of them are no longer current *(user, 2026-12-14)*. `role` says what the session does on this card ("backport 26.6", "sync PR", "investigation"); by default it is the title, and the user can edit it.
    - `current: false` marks a session that is not current. It shows under "Old sessions" on the card and keeps its link. The user (or Claude on the user's request) sets it; `/clear` also sets it on the cleared session *(user decision, 2026-12-14)*.
    - One session can be linked to more than one card. *(My call: some sessions cover several PRs.)*
  - `created`, `updated` — ISO timestamps.
  - Body (Markdown): the next step first, then notes and a checklist of sub-steps (the nested items of `tasks.md` become checklist lines).
- `live/<session-id>.json` — written by the `SessionStart` hook, removed by the `SessionEnd` hook: session ID, `cwd`, `ITERM_SESSION_ID`, start time, and the Claude process ID. This is the explicit record of which sessions are open now.

The card files are the single source of truth. Both views and Claude read and write only these files. Session details (title, directory, last activity, PRs) are read from the session `.jsonl` files and never copied into cards.

### Core (shared by both views)

One module that both views use, so that both behave the same:

- Load and validate cards; write a card (whole-file replace; refuse to write when the file changed since it was read).
- Session index: for each session ID, its title (`ai-title`, else the display name), `cwd`, last activity time, PR links, and whether it is live.
- Actions:
  - **Open session**: if the session is live, bring its iTerm2 tab to the front. Otherwise, open a new tab with `cd <cwd> && claude --resume <id>`. Never start a second process on a live session.
  - **New session for a card**: make a UUID, add it to the card, then open a new tab with `cd <dir> && claude --session-id <uuid> -n "<card title>" --append-system-prompt "This session works on board card <card-id>: read ~/.orch/brain/board/cards/<card-id>.md first."`
  - **Link / unlink a session** to a card.
  - **Move a card** to another stage. `blocked` asks for `blocked_by`; `deferred` asks for an optional date and reason; both store `resume_stage`. A stage of the other row is refused.
  - **Set or clear the waiting flag** of a card.
  - **Set a session's role, or mark it not current.**
- **PR status:** for every PR link on a card, the core asks `gh` for CI state, review state and merge state, at most every 10 minutes, and caches the answer. When a PR merges or gets approved, the card shows the suggested next stage. The card moves only when the user accepts. *(My call. Claude, working in a session, still updates cards by the rules below.)*
- A command-line entry point (for example `board`) for the same actions, so Claude and scripts can use them.

### Linking sessions that are already open

- In a session, the user types `/task <card-id>` (my call for the name). The link must not depend on the model knowing its own session ID: a `UserPromptSubmit` hook receives the prompt and the `session_id`, sees `/task`, and links the session to the card. The prompt then reaches Claude, which reads the card. `/task` adds a link; it does not remove links to other cards. Unlinking is done in the views.
- **After `/clear`, the tab stays on the same task** *(user decision)*. When a Claude process gets a new session ID (the `SessionStart` hook reports source `clear`), the new session inherits every card link of the previous session of the same process. The previous session stays linked as history, is no longer live, and moves to "Old sessions" (`current: false`). The hook finds the previous session ID from the explicit `live/` record of the same process (or from `~/.claude/sessions/<pid>.json`), never from a guess.
- A linked session whose `.jsonl` file no longer exists shows as **expired** with its stored title. This is a normal state, not an error. *(My call: fail-fast applies to malformed card files, not to sessions that Claude Code cleaned up.)* An expired session has no **Open** action.
- **Unlinked sessions** list (my call): both views show recent sessions that no card links. When a session's `pr-link` records match a PR in a card's `links`, the view shows that card as the suggestion, and one action links it. Nothing is linked without the user's action. This also covers the 34 existing sessions.

### Web view

- `http://localhost:4747`, started at login by a launchd user agent (my call).
- Two rows: work (9 stages) and reviews (5 stages). `blocked` and `deferred` are columns at the right of each row; `deferred` is collapsed by default. In each column, cards sort by priority, then by last update. *(My call: Done shows the last 14 days; older Done cards stay as files and are hidden.)*
- A card shows: title, kind, priority, deadline (red when 3 days or less remain), the waiting badge ("waiting 3 d: CI on #12345"), `blocked_by`, the first line of the body (the next step), PR status icons, and its current sessions (role, a live dot, last activity). A session without activity for 14 days shows dimmed. Sessions that are not current are folded under "Old sessions".
- Filters: kind, priority, "my move" (hides cards with a waiting flag, blocked and deferred cards), text.
- Card detail: full body, editable fields, move between states (drag or menu), **Open** for each session, **New session**, **Link session**.
- The page refreshes by itself when card or session files change, so Claude's edits show up without a reload.
- Security: every request that changes data or starts a process must prove it comes from the board page itself (same-origin check plus a random token that the server puts in the page). A page from another site must not be able to trigger actions on `localhost:4747`.
- Plain HTML, CSS and JavaScript served by the server; no build step. *(My call.)*

### Terminal view

- Runs in an iTerm2 pane, for example `board tui`.
- The same rows, stages, sorting, filters and unlinked-sessions list. Fourteen columns do not fit a pane, so the layout is left to the builder (for example one row at a time with horizontal scroll); every stage must be reachable.
- Keys (my call): arrows to move, `Enter` opens the card's newest session, `n` starts a new session for the card, `m` moves the card, `l` links a session, `e` opens the card file in `$EDITOR`, `/` filters, `q` quits.
- Refreshes by itself when files change.

### Claude's part

- **Rules:** a short rule replaces the `tasks.md` rules in the global `CLAUDE.md`: keep the card of the current task current (stage, waiting flag, `blocked_by`, next step, links, session roles), create a card for new work, and move a card to the next stage when its work there is done (for example `pr` → `review` when nothing is left for the user on the PR, `backports` → `watch` when the last backport merges). A matching rule for the memory index: "Active Projects" lines hold only the link to the note and the card ID, never a status or a next step. The user approves both edits.
- **Migration:** a one-time pass builds the cards from both lists: each top-level item of `tasks.md` and each line of "Active Projects" in `MEMORY.md`. The same task in both lists becomes one card. Priority comes from `[P0]`/`[P1]`/`[P2]` (memory-only items get one proposed by Claude), kind, stage, waiting flag and `blocked_by` from the text (for example "DRAFT" → `pr`, "HOLD" → `deferred`, "wait for the 26.6 deploy" → `watch`, "findings not posted" → `findings-drafted`), links from the URLs, and `memory` from the note link. The user reviews the result. Only then is `tasks.md` replaced by a one-line pointer to the board, and the "Active Projects" lines are cut down to their links. `inbox.md` and `archive.md` stay as they are. Projects that are already finished go to the archive note, not to cards.

### Code location

`~/.orch/kanban/` (my call), a local git repository. Commits only with the user's confirmation.

## Left to the builder

- Language and libraries. A preference: Python 3 with the standard library for the server and the core, so that nothing needs installing; the terminal UI library is the builder's choice.
- The front-matter format details and parser.
- How changes are detected (polling or file events).
- How to bring a live session's iTerm2 tab to the front with `it2`, using `ITERM_SESSION_ID`.
- How to detect a `live/` record left behind by a session that crashed, without a silent guess.
- Port conflict handling, launchd details, logging.
- Tests for the core: card validation, write conflicts, linking, the "never resume a live session" rule.

## What is left on a PR (added 2026-12-14)

For every open PR of a work card, the board's PR poll also reads, with one GraphQL call, the unresolved review threads and the latest reviews. A thread counts while it is unresolved and the PR author did not write its last comment; GitHub's bot flag, a `[bot]` login or a short list of known accounts makes it a bot thread. The card shows a "Left" line: CI running, CI to fix (a failure judged unrelated with `board ci` counts as done), bot threads to answer, review threads to answer, changes requested; or "nothing left for you — waiting for review" / "approved — ready to merge". The board suggests `pr` → `review` when nothing is left and `review` → `pr` when something needs the user (not for CI that only runs). `board show` ends with this line, so refresh runs use the same rule.

## Sync PRs and PR states (added 2026-12-14)

- A PR in the configured sync repository whose head branch matches `sync_head` of the config is the sync PR of PR N of the default repository (for a team that carries each public PR into a private repository). When both are on a card, they are shown as one change: on the card page the sync PR row is right under its public PR ("sync PR of PR N"), on the board card the link reads "⇄ sync private#M", and its "Left" items start with "sync PR:".
- The PR poll also reads whether a PR is in the merge queue (and its position) and how many review threads are unresolved; every unresolved thread blocks the merge, also one that the PR author answered last. A PR's state label is one of: merged, closed, in merge queue (#N), approved, approved; N open discussions block merge, N open discussions, changes requested, open. The card page shows it in the State column, the board card in the link's hover text and as a "merge queue" badge, and the "Left" line ends with it when nothing is left for the user.
- GitHub budget: the PR poll shares the user's GraphQL budget (5000 points an hour) with everything else that runs `gh`. Open links of work cards are re-read every 10 minutes, with the thread and merge-queue query; links of review cards in `new` or `taken` every hour; merged or closed PRs and issues every 6 hours. Review cards' PRs get no thread query.
- PR loop and manual reads (2026-12-15): PR-loop cards (work cards in `pr` or `review`) get a refresher pass every 30 minutes between 08:00 and 20:00 local time (see the summaries spec); their PRs are polled like other work links, every 10 minutes. `board prs` and the "Read PRs" button ask the server to re-read every open PR and issue at once (merged and closed ones keep their 6-hour interval). The server reads GitHub in its own PR poller thread (a refresh queue does not delay it), 8 links at a time; the button wakes it at once, `board prs` within 15 seconds. "My move" of a `pr` card uses the same items as its "Left" line (CI to fix or judge, threads to answer, changes requested); a PR in the merge queue, or approved but blocked by open discussions, is not the user's move.
- Card brief (2026-12-15): a session linked to a card gets, from the board hook, a brief of its card (only the checked fields: ID, kind, priority, stage, file; the title, body and summary can hold GitHub and Slack text, so the session reads them with `board show`) and how to keep it current with `board` commands: at every start (new, resumed, after /clear or a compaction) and after `/task`. When the card was not updated for 45 minutes, a prompt in that session adds one reminder line, at most once per 45 minutes per session (`kanban/brief.py`). The board launcher no longer adds its own system prompt.

## Card layout (2026-12-15)

- The board card, from the top: badges; the source and the PRs that address it (with the sync pair); sessions; title; the status block; the summary; other links.
- Status block: a label column and a value column. "Next" is the card's next step (the first line of the body), always shown. Then, when they apply: "Blocked", "CI" and "Review" (one part per fact and per open PR; the PR is named once, only when the card has several open PRs; "sync" for a sync PR), "Waiting". Red: the user must act; amber: wait; green: done. The card page shows the CI and Review rows under its header; its move box holds the next step, a wait and a block.
- The next step has one place. A line `Next: ...` in a summary written with `board summary` moves to the first line of the body (a first line that is a list item or a heading stays; the step goes above it), and the stored summary does not repeat it. The refresher and sessions set the next step this way.
- Links that are not PRs (issues, CI reports) are "related": a small row at the bottom of the board card, and after the PRs on the card page.
- Summary: the page shortens references when it draws them (a GitHub URL or a long reference such as `app-private#N` becomes its short form from the config, for example `private#N`; another URL its host name, a commit hash 7 characters) and makes them links; a bare `#N` links to the card's own PR or issue with that number, else to the public repo. The board card shows 4 lines with "more". The refresher prompt asks for short summaries: numbers not URLs, no hashes, no full test names, no repeat of the CI and review state.
- Security marker (2026-12-15): only review cards get it (their PR has a security label of the config, or their PR or issue is also on a security card). It is part of the kind badge, which then reads "security review"; a work card shows only its own kind. The `security` kind filter shows security cards and marked reviews.
- Review cards and the user (2026-12-15): a suggested review (origin `suggested`, found by the review search) stays in `new` until the user or their session takes it, or goes to `taken` when someone else reviews it or the PR closes. A refresh run may not take a card into or out of `new`, `taken` or `deferred` by any action (move or resume; checked on the stage before and after, where a blocked card counts as being in the stage it returns to), and cards in `taken` are not refreshed. So every review card in another stage is one the user was asked for or took. A suggested review shows a "suggested" badge.
- Tab names (2026-12-15): the board hook names the session's iTerm2 tab after its card ("<card-id>: <role>") through the iTerm2 API (`it2 session set-name`): at every session start (new, resumed, after /clear) and when the name changes (after /task, a new role). A tab the board opens belongs to a workgroup, and iTerm2 names it "Chat" after the command starts, so a title printed by the command does not stay; the launcher no longer prints one.
- Backports (2026-12-15): for a card in `backports`, the PR poll finds, for each merged PR of the card (in any repository), the bot's cherry-pick PRs (head `cherrypick/<release>/<N>`) and backport PRs (head `backport/<release>/<N>`; the pattern is `backport_head` of the config) with one `gh pr list` per merged PR every 10 minutes (`kanban/backports.py`, cache `backports.json`). One state per release: merged, declined (closed without merge), resolve conflicts (the cherry-pick PR is open), CI running, N failed, green: merge it, backport PR not created yet. The board card shows a "Backports" row per merged PR in the status block, each release a link to its PR, the done releases grouped at the end; the card page lists them under their PR. When every release is merged or declined, the card suggests the move to `watch`.

## Journal and work report (2026-12-15)

- Journal: the store appends one line to `<board>/journal.jsonl` for every card write that changes something a report needs: created, stage (from, to), summary (the text), links, source, waiting, priority, kind, next step, archived (the outcome). The PR poll adds a line when a PR of a work card changes on GitHub (merged, closed, approved, changes requested, entered the merge queue). Each line has the time, the card, its title and kind, and who wrote it: `session`, `web`, `refresher` (also the intake and the review search) or `github`. The file is never trimmed and never leaves the machine. It starts on 2026-12-15; earlier changes are not recorded.
- Report: `board report [--since D] [--until D]` (default: this week from Monday), `GET /api/report`, and the "Report" button print Markdown: one section per card the user, a session or GitHub changed in the period, by priority: the stage path, the PRs linked, approved and merged, the archive outcome, and the last summary written by the user or a session (else by the board, marked so). What only the board did is counted under "Also". The report is raw material for the text the user sends.
- My move in `backports` (2026-12-15): it follows the Backports rows. The first release that needs the user gives the command ("Resolve the conflicts of the 26.11 backport of #N", "Check the CI failure on ...", "Merge ..."), with "(and N more)". When every release is merged or declined, the move is "Move the card to watch". When CI only runs, the card is not the user's move. Without backports found, the card's next step is shown as before. A waiting flag still takes the card out of My move.
- Workgroup members (2026-12-15): the row above the chat in iTerm2 is the "Claude Code" workgroup. `install/iterm_workgroup.py` adds five browser members to it, copies of the existing browser member: Card, Source, PR, Files, CI, each with its own URL variable (`user.cardURL`, `user.sourceURL`, `user.prURL`, `user.filesURL`, `user.ciURL`). It also adds Board (the whole board, a fixed page) and removes the built-in Diff and Code Review members, which do not work for sessions started in the main checkout (Files shows the PR's diff; user, 2026-12-15). The script changes iTerm2's settings and refuses while iTerm2 runs unless `--live` is given (new tabs use the change at once; iTerm2 may write its own copy back when it quits, then run it again); it saves the old value in the board's cache folder. The board hook sets the variables when a session that a card links starts and after /task (`kanban/pages.py`): Card is the board's card page, Source the card's source, PR the first open PR that is not a sync PR (else the newest PR), Files and CI that PR's `/files` and `/checks`. The older "Browser" member gets the source, else the PR, else the card page. A member the workgroup does not have is skipped.
- Member pages, corrected (2026-12-16; the user: the bar "does not handle card source and other tabs well"): (1) a member with nothing to show gets the board's page `/card/<id>/none/<source|pr|files|ci>`, which says so and links the card; it no longer gets another member's page (before: Source showed the PR, and PR, Files and CI showed the card page). A review card keeps Source = its PR when the card links no issue: that PR is its source. (2) The hook also runs the comparison at every prompt of a linked session: it keeps the pages it last sent per session (`cache/session-pages/<session id>`: the tab, the page of each member) and sends only the pages that changed, so a PR or a source the card gets during the session reaches its tabs at the next prompt, and a tab the user moved by hand is not moved back. A session with no record (started before this, or after /clear) gets all pages at its next prompt. (3) When the helper gives up on a tab that is in no workgroup, it writes a line to the hook log and records it, so the prompts of that session do not try again.
- Tab setup timing (2026-12-15): iTerm2 puts a tab into its workgroup a moment after Claude starts, so at SessionStart the member page calls can fail with "This session isn't in a workgroup", and the workgroup then names the tab "Chat" over the name the hook set. In that case the hook starts a detached helper (`board tab-setup <iTerm2 session> <session>`), which tries once a second for up to 30 seconds and, once the tab is in the workgroup, sets the members' pages and the tab name. A session's live record is removed at SessionEnd only by the process that wrote it: a session resumed in a new tab starts before its old process has ended.
- CI member (2026-12-15): it shows the CI report of the PR's last commit, `<report page>?PR=<N>&sha=latest&name_0=PR`. The report page of each repository comes from `ci_reports` of the config. A repository without a report page shows GitHub's checks page.

## Local configuration (2026-12-15)

Everything that is specific to the user's organisation is in the local file `<board>/config.json`, not in the code: the GitHub owner for the searches, the default repository, the repository table (card id prefix, short reference, kind of its issues, whether its issues can be security issues), the title pattern and the labels of security issues, the crash labels, the head branch patterns of sync PRs and backports, review accounts that are bots, the CI report pages, the default folder of new sessions and the folder of the memory notes (`kanban/config.py` lists the keys). Without the file the board uses generic defaults: no owner filter, references as `name#N`, the label `security`, the label `crash`, no sync PRs. The web page gets the default repository and the reference formats with the board data. The tests use a made-up organisation.

## New card from its source (2026-12-15)

The "New card" button asks one thing: the address of the source, or a title. `board new --source <url>` does the same. For a source the board fills in the rest (`kanban/newcard.py`): a GitHub issue gets its title, kind, priority and card id by the intake's rules and goes to `backlog`; a PR by someone else becomes a review card in `to-review`; the user's own PR becomes a work card in `pr` with the PR as its link; a Slack thread, which the board cannot read itself, gets the placeholder title "Slack thread". The board then asks for a refresh: the run writes the summary, and for a placeholder title it may set the real title (the one case where a refresh run changes a title). When a card already has the address as its source or a link, the board opens that card and creates nothing. Then the card page opens, where the user revises the card.
- Reviews and the merge queue (2026-12-15): the review row has the stage `merge-queue` between `posted` and `done`: the user's review is posted and the PR is in GitHub's merge queue. The board suggests `posted` → `merge-queue` when the PR is in the queue, `merge-queue` → `posted` when it left the queue without a merge, and `posted` or `merge-queue` → `done` when the PR is merged or closed. A review card is about the PR in its source, so the board's PR rules (the CI row, a "Merge" row with the queue position, the suggestions) use the source PR of a review card as well as its PR links. The PR poll reads the merge queue for review cards in `posted` and `merge-queue`.
- Workgroup members of a review card (2026-12-15): a review card holds its PR as the source, so PR, Files and CI use that PR. Its Source member shows the issue linked on the card when it has one, else the same PR.
- Review stages and who they are for (2026-12-15): `new` holds only suggested reviews. A review requested from the user starts in `to-review` (the intake). `taken` is only for a suggested review that a colleague reviewed first. A review card in `new` or `to-review`, suggested or requested, whose PR merged or closed moves to `done` with the note "Closed <date>: the PR is merged; no review from you.": no review is needed. A requested review stays where it is when a colleague reviews the PR, because the request still stands.
- A suggested review becomes the user's (2026-12-15): when the hourly check finds that the user is an assignee of the PR of a suggested review in `new` or `to-review`, or that their review is requested on it, the card moves to `to-review`, loses its "suggested" origin (a colleague's review no longer moves it to `taken`), and gets P1 when the review is requested. The card body gets the line "Yours since <date>: ...".

## Chrome extension (2026-12-16)

Intent: actions on the board from the browser tab the user looks at, without a switch to the board page.

Approaches considered: a toolbar popup (chosen: works on every page, no code runs inside GitHub or Slack pages), a panel injected into GitHub pages (rejected: it breaks when GitHub changes its page, and it needs a content script with access to the page), a bookmarklet (no badge, and the page's own security policy can block it).

- `extension/` is a Manifest V3 extension with no content script. Permissions: `tabs` (the address of the active tab) and the host `http://127.0.0.1:4747/*`. It sends the address of the active tab to the local board only.
- `GET /api/card-for?url=<page address>` answers `{source, card, move, stages, can_create, my_move}`. `source` is the issue or PR of the page (sub-pages and comment anchors removed). `card` is the card view of the card that has `source` as its source or a link, or of the board's own page `/card/<id>`. `move` is the user's move on it. `can_create` says that "new from source" can make a card. `my_move` is the first 8 rows of "My move".
- The popup uses the same actions as the web page (`POST /api/action`): `refresh`, `move`, `new {source}`, `open`, `start`. It reads the action token from the board page and reads it again once after a 403 (the token changes when the server restarts). `blocked` and `deferred` are not in the stage list: they need a reason or a date, which the card page asks for.
- The server accepts a POST with the origin `chrome-extension://<id>` only for the IDs in `extension_ids` of the local configuration; the default is the ID that the `key` in `extension/manifest.json` gives. The token is still required. Another extension, or a web page, gets 403.
- The background worker sets the badge of a tab when the tab loads or becomes active: a dot when the page has a card, red when the move is the user's, nothing when the board does not answer.
- Card text is put into the popup as text, never as HTML: it comes from GitHub and Slack.
- Member pages and the start of a tab (2026-12-16): iTerm2 (3.7.10) makes the members of a new tab one after another, a moment after the tab enters its workgroup, and it gives no sign when all are ready. A page that is set before its member is ready is lost: the member keeps the address in its variable but loads `about:blank`, and iTerm2 does not load the same address a second time. Found with iTerm2's debug log and its browser history: the tabs whose pages the helper set in the first second in the workgroup came up blank; pages set later loaded. So: (1) a session start sets no page itself; the helper does. (2) The helper asks "is the tab in its workgroup" with a variable that no member shows (`user.boardProbe`), never with a page variable. (3) After the tab is in the workgroup, the helper waits 4 seconds (`SETTLE_SECONDS`) for the members, then sets the pages, then the tab name. The wait is a fixed time because iTerm2 has no signal for it; on a very slow iTerm2 (debug logging on) it is too short. (4) A page call that fails or gets no answer in 5 seconds is not recorded as sent, so the next prompt sends it again; after a call without an answer the hook does not try the other members in that pass.
- The page of a member with nothing to show, live (2026-12-16; the user: "better handle cases when there is no Source or PR or CI"): the page `/card/<id>/none/<what>` asks the board every 5 seconds for the card's pages (`GET /api/card-pages?card=<id>`, the same pages the hook sends) and goes to the real page when the card has it, so a tab does not wait for the next prompt. It has one field: the user pastes the link of the source (Source) or of the PR (PR, Files, CI), the page saves it on the card (actions `source` and `add-link`; `add-link` adds one link, takes the issue or PR of a pasted sub-page, and adds nothing twice) and goes there. A link that is not a PR is refused on the PR, Files and CI pages. The hook's next prompt then sends the same address; the member loads it once more.
- Faster start of the upper bar (2026-12-16): the helper asks "is the tab in its workgroup" every 0.25 seconds (before: every second). Measured before the change: about 1 s from the click to the session start, about 3 s until the tab is in its workgroup, 4 s fixed wait for the members, 0.5 s for the six pages. The fixed wait stays at 4 s: a shorter wait risks blank members on a loaded machine.
- Header and controls (2026-12-16): the header buttons are "Clear filters", "+ New card" (the one filled button), "Find new tasks" (the intake and the review search now), "Read PR states" (the cheap GitHub read of every open PR and issue now; no summary is rewritten), "Week report", "Activity log". The status reads `Summaries: idle · N waiting · N of 200 today · next HH:MM` (`paused` in amber). An element with `data-help` shows its text in a box under it after 0.3 seconds; the header, the column tools and the Activity log controls use it in place of the browser tooltip. Times are 24-hour.
- Managing the summaries (2026-12-16): the Activity log has "Pause summaries" / "Resume summaries", "Clear queue" and "Refresh all cards"; each column header has a refresh button for its cards. The page sends `summaries {do: pause|resume|clear}` and `refresh {row, stage}` or `refresh {all}`; the board writes request files (`_pause`, `_resume`, `_clear`, `_all`, or one per card) that the refresher reads at its next step (within 15 seconds, and between two runs of a batch). Paused (kept in the refresher state, so it survives a restart): no run starts, no scheduled pass is queued, runs under way finish, and the pass that was missed comes after the resume; reading PR states goes on. Clear drops every waiting job; a request made with it or after it stays. "Refresh all" (also `board refresh --all`) queues only the cards where something changed since their summary, done and deferred cards included; before, it queued every card. Runs on request do not count against the daily limit.
- Member pages, the second pass (2026-12-16, later the same day): blank members came back in a new tab although the helper had waited its 4 seconds, iTerm2 had accepted all six pages (it remembered them for the conversation) and the hook log had no error. The user had opened a member one second before the pages came. The fixed wait is a guess, so the hook no longer relies on it alone: 6 seconds after the first pass (`REPAIR_SECONDS`) the helper sends every page again, in another spelling: the same address with an empty fragment (`#`) added. A send of every page (the helper's passes, `/task`) alternates between the two spellings; the record of a tab keeps the last one (`form`). Reason: iTerm2 does not load an address that it believes it has loaded, and a different text is loaded; a member that already shows the page only gets another fragment and does not reload. An address with its own fragment is sent as it is. A prompt still compares the pages, not the spelling. The user's repair for a tab that is blank: `/task <card>` in that session.
- Member pages, quick passes (2026-12-16; the user: "why this is not instant?"): the fixed waits (4 s, then 6 s) made the pages come about 9 seconds after the click. Since a lost page can be repaired by a later pass in another spelling, an early pass is no longer a risk. The helper now sends the pages at once when the tab is in its workgroup, and again 2, 5 and 10 seconds later (`PASS_AT`), each pass in the other spelling. It sets the tab name after the first and after the last pass. Expected: pages about 4 to 6 seconds after the click. Not verified by eye: that a member which shows its page does not reload when only the fragment changes; if it does, a visible member flickers up to three times and the passes go back to two. What stays slow is iTerm2's part: about 3 seconds until the tab is in its workgroup, and the load of a hidden member only at its first click.
- Chrome extension, several cards for one page (2026-12-16; the user: "source wins in search"): `GET /api/card-for` ranks the cards that have the page. A card with the page as its source comes before a card that only links it; then an open card before a done one; then the card that changed last. The best one is `card`; the rest are `others` (id, title, stage), which the popup lists under "Also on". Before, the last card read won.
- PR families (2026-12-17; the user: "make all links on PR + sync PR + its backports in all cards structured well, now and for the new cards and links", and "backports for sync on one level under its sync"). A family is a PR, its backports, its sync PR and, one level under the sync PR, the backports of the sync PR (`kanban/family.py`). The board builds it for every PR on a work card; a review card has none (its PR is somebody else's).
  - Found, not typed: the sync PR is the PR of `sync_repo` whose head branch is the one that `sync_head` gives for the PR's number (`Config.sync_branch`; one `gh pr list --head`), kept in `cache/sync-prs.json`. Intervals: an open sync PR 10 minutes, none yet 30 minutes, merged or closed 6 hours. The backports of a merged PR and of a merged sync PR come from the backport cache as before, now for every work card, not only in the `backports` stage. PRs that are only on done or deferred cards are read every 6 hours.
  - The card file is not changed: it keeps what the user or a session linked. A sync PR or a backport that is typed on a card goes into its family (the view marks that link `member`), so nothing is listed twice. A sync PR or a backport whose origin is not on the card is a family of its own.
  - The card page shows the tree in its links table: the PR; under it one line per release of its backports and the line of its sync PR; under the sync PR its backports. The board card shows one group per PR: the PR, a mark `bp done/all` (coloured by the worst state, the releases in its tooltip), the sync PR, and the mark of the sync PR's backports.
  - The "Backports" status rows and "My move" in the `backports` stage use the families, so they also see the backports of a sync PR that the board found. `GET /api/card-for` (the Chrome extension) finds a card from the page of a sync PR or a backport of one of its PRs; such a match ranks after a source and after a typed link.
- Terminal member (2026-12-17; the user: "add on the upper iterm2 panel the tab with the terminal itself"): `install/iterm_workgroup.py` also adds a member "Terminal" right after the chat: no browser profile and no URL, so it is a terminal in the default profile, with the user's shell as its command (`$SHELL -il`; iTerm2 starts a member in the folder of the session). The hook sets nothing on it. A member named "Terminal" that is there already is kept as it is.
- Tracks and rounds (2026-12-18). The user: an issue can take several PRs and each needs its own way through review; and "handle the PR's (and review) rounds better: bot approves/blocker, human questions, CI failures, merging queue, backporting". Decided by the user: the tracks are inside the card, no card per PR (11 of 55 work cards had several PRs; a card per PR would double their summaries and split their sessions).
  - A track (`kanban/track.py`) is one line for one PR family: steps in a fixed order, each with a short text and a tone: `todo` (the user's move, red), `wait` (somebody else's, amber), `done` (green), `off` (not started, grey). The steps of an open PR: `CI` (running; N failed, not judged or related; failed, unrelated; green), `Bot` (N to answer; blocker; N answered, the bot's turn; approved; approved before the last push; no open findings; not yet), `Human` (N to answer; changes requested by X; N answered, the reviewer's turn; reviewed by X, no approval yet; approved; no reviewer yet), `Merge` (ready: add it to the merge queue; in the queue; draft), `Sync` (the CI of the sync PR; a red one is the user's move, nobody reviews a sync PR). A merged PR goes on: `merged`, `Backports` (each release that is not done, then the done ones in groups), `Sync`, `Sync backports`.
  - The status block of a work card shows one track row per PR (the label is the PR and links to it) in place of the mixed CI, Review, Merge and Backports rows; Blocked and Waiting stay. A review card keeps its CI and Merge rows.
  - New facts from GitHub, read with the review threads (one GraphQL call per open PR, as before): the verdict of the review bots from their latest reviews (approved on the head commit, approved on an older commit, changes requested, commented), the unresolved threads that the PR author answered (the bot's or the reviewer's turn), the people who reviewed, and whether the PR is a draft.
  - The column: the stage rules stay, and the tracks add what only they know. A card in `review` goes to `pr` when a track has a move of the user that the old rule does not see (the merge is ready; the CI of a sync PR that the board found is red), and a card in `pr` with such a move is not sent to `review`. "My move" in `pr` also names the red CI of a found sync PR.
  - Rounds of the user's own reviews: with the user's GitHub login (from the review interests file) the board reads the user's latest review of the PR, whether the PR was pushed after it, the user's unresolved threads and how many of them somebody answered. A review card in `posted` or `merge-queue` shows a row `Review`: "look again: the author answered N of your threads", "look again: the author pushed after your review" (only when the user did not approve and still has open threads), "you approved", or "posted; the author's turn". "Look again" is a move of the user and suggests the stage `reviewing`.

