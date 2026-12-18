# Board

A local kanban board for tasks and the Claude Code sessions of each task.

This is a personal tool, published as it is. It is built around one person's setup: macOS, iTerm2, Claude Code,
the `gh` command line, and one GitHub organisation. The paths under `~/.orch` are in the code; what is specific to an organisation is in a local
configuration file (see below). It is not a product of any company, and nobody
promises support.

- All data stays on your machine: cards, the journal and the caches are local files, and the web board listens on
  127.0.0.1 only.
- The background agent runs (card summaries, the daily intake) are locked-down `claude -p` runs with an explicit
  list of allowed tools; see `docs/specs`.

## Requirements

- macOS with iTerm2 (for opening and naming session tabs), Python 3.12 or newer (standard library only).
- Claude Code, for the hooks, `/task` and the background runs.
- `gh`, signed in, for PR and issue states.

## Local configuration (not in this repository)

These files live in the board's home folder (`~/.orch/brain/board/`); the board works without them, with less:

- `intake-identity.json`: `{"slack_user": "<your Slack member ID>", "name": "<your first name>"}`, for the daily intake from Slack.
- `review-interests.json`: your GitHub login and the component labels of the reviews you want suggested.
- `config.json`: what is specific to your organisation: the GitHub owner, the default repository, the repository table (card id prefix, short reference, kind), security and crash labels, the branch patterns of sync PRs and backports, the CI report pages, the default folder. `kanban/config.py` lists the keys. Without it the board uses generic defaults.

- Cards: one file per task in `~/.orch/brain/board/cards/<card-id>.md` (TOML header between `+++` lines, then Markdown).
- Web board: http://127.0.0.1:4747 (launchd agent `com.orch.kanban`, log `~/.orch/brain/board/server.log`).
- Card page: http://127.0.0.1:4747/card/<id>, opened by a click on a card. It shows the move (or what the card waits for) with the next step, the summary, the PRs and issues with their state, the body as Markdown, the fields, the sessions and the card's recent runs; each section saves on its own.
- Summaries: background runs write them. The Activity log on the web board pauses and resumes them, clears the queue and refreshes all cards; a column header refreshes the cards of its column; a card page refreshes one card.
- Tracks: a work card shows one line per PR with its steps (CI, Bot, Human, Merge, Sync, Backports), each coloured by whose move it is: red yours, amber somebody else's, green done, grey not started. A review card that you posted says "look again" when the author answered or pushed.
- PR families: link only the PR on a card. The board finds its sync PR and the backports of both on GitHub and shows them as a tree on the card page (`config.json`: `sync_head`, `sync_repo`, `backport_head`).
- Terminal board: `board tui` in an iTerm2 pane.
- Command line: `board --help` (`list`, `show`, `new`, `move`, `resume`, `wait`, `unwait`, `link`, `unlink`, `role`, `retire`, `restore`, `set`, `open`, `start`, `archive`).
- In a Claude session: `/task <card-id>` links the session to the card. After `/clear` the new session keeps the links.
- A linked session is named `<card-id>: <role>`, for example `sec1005-example: investigate + fix PR 1006`. The name shows in the Claude prompt box, the `/resume` list, the iTerm2 tab title and on the board. The hook sets it when the session starts or resumes, and at the next prompt after a link or role change. A name you set with `/rename` stays until the link or role changes.
- The row above the chat in iTerm2 (the workgroup of the session's tab) has a Terminal (a shell in the session's folder) and shows the card's pages: Card, Source, PR, Files, CI, and Browser (the source, else the PR, else the card page). The hook sets them when a linked session starts or resumes and after `/task`; at every prompt it sends only the pages that changed, so a new PR reaches its tabs and a tab you moved stays where it is. A tab with nothing to show says so ("This card has no PR yet"), takes the link you paste, and goes to the page by itself when the card gets it. A member the workgroup does not have is skipped. When a tab is blank, type `/task <card-id>` in that session: the hook sends every page again. `install/iterm_workgroup.py` adds the members.
- My move: the strip at the top of the web page and the TUI `mine` filter show the cards whose next action is yours, each with the action as a command. The strip sorts by weight (priority P0 100 .. P4 20, plus kind: security 30, crash and incident 25, escalation 20, fix and review 10, feature 0), then by the kind of move (finish a PR, someone waits for you, triage, work); columns sort by priority, then kind. The moves: triage of `new` work cards, requested reviews, reviews in `to-review`/`reviewing`/`findings-drafted`, work in `investigate`/`design`/`code`/`backports` (its next step), and `pr` cards with a CI failure not judged unrelated, changes requested, all PRs merged, or approved with green CI. Waiting, blocked, deferred, `backlog`, `watch`, work `review`, `posted`, `done`, `taken` and suggested reviews in `new` are not your move.
- Review priorities: requested from you P1; suggested `pr-critical-bugfix` P2; suggested expert bugfix or performance P3; other suggested P4.
- Hourly review search (`board reviews`, also run by "Check new"): open PRs with the component labels of `review-interests.json` in the board home (`expert`: any size; `interested`: at most `interested_max_lines` changed lines in `interested_max_files` files, tests not counted) become review cards in `new` with `origin = "suggested"`. PRs by the user or robots, and PRs another person already reviewed, are skipped; bot reviews do not count. A suggested card still in `new` or `to-review` moves to `taken` when another person reviews the PR or the PR merges or closes.
- `board archive <card> "<outcome>"` takes a `done` card off the board: the card file moves to `archive/`, and a dated line with the outcome goes to the brain's `archive.md`. `board show` still prints it, `board list --archived` lists archived cards, and a new card cannot take an archived id.

Design: `docs/specs/`.

## Install

1. `install/install.sh` — creates the data folders, starts the web board at login, installs `/task`.
2. `install/merge_settings.py` — adds the hooks of `install/hooks.json` and `cleanupPeriodDays` to `~/.claude/settings.json` (keeps existing hooks, writes a backup). New Claude sessions use the hooks.

## Chrome extension

The folder `extension/` is a Chrome extension that brings the board to the browser tab you look at.

Install: Chrome, `chrome://extensions`, turn on "Developer mode", "Load unpacked", choose the folder `extension`. Pin the "Board" button to the toolbar.

- The toolbar button has a dot when the page of the tab (a GitHub issue or PR, also its sub-pages such as `/files`) has a card. The dot is red when the next move on that card is yours.
- A click opens a popup with the card: stage, next step, the status rows (CI, review, merge, backports), what is left, and the summary. The buttons: "Open card" (the card page; a tab that already shows it comes to the front), "Refresh" (a new summary), "Open session" or "New session", a stage list to move the card, and the suggested stage when the board has one.
- A page of an issue, a PR or a Slack thread link (`.../archives/...`) without a card gets "Create card": the board reads the page and fills in the title, kind and priority.
- When several cards have the page, the card with the page as its source wins; the popup names the others under "Also on".
- Any other page shows the "My move" list.

The extension talks only to `http://127.0.0.1:4747`. The board accepts actions from this extension only: its ID is fixed by the `key` in `extension/manifest.json`, and `config.json` can replace the list with `"extension_ids": [...]`.

## Tests

`/opt/homebrew/bin/python3 -m unittest discover -s tests -v` (standard library only; Python 3.12+).

## License

MIT, see `LICENSE`.
