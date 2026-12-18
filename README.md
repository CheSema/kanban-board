# Board

A local kanban board for tasks and the Claude Code sessions of each task.

## What it is

This is a personal tool, published as it is. It is built around the setup of one person:
macOS, iTerm2, Claude Code, the `gh` command line, and one GitHub organisation.
The paths under `~/.orch` are in the code. What is specific to an organisation is in a local configuration file (see below).
It is not a product of any company, and nobody promises support.

- All data stays on your machine: cards, the journal and the caches are local files, and the web board listens on 127.0.0.1 only.
- The background agent runs (card summaries, the daily intake) are locked-down `claude -p` runs with an explicit list of allowed tools. See `docs/design/summaries.md` and `docs/design/intake.md`.

The design is in [`docs/design/`](docs/design/README.md).

## What you get

- One card for each task, as a file: stage, priority, next step, links, summary, sessions.
- A web board with a work row and a review row, and a page for each card.
- A terminal board for an iTerm2 pane.
- "My move": the cards whose next action is yours, each with the action as a command.
- Sessions that know their card: one click opens or starts the Claude Code session of a task.
- Sessions run in the background: a session goes on when you close its tab, and the card shows if it works or waits for you.
- Tracks: for each PR of a card, where it stands with CI, the review bot, the reviewers, the merge queue, the sync PR and the backports.
- PR families: the board finds the sync PR and the backports of a PR.
- Summaries that background runs keep current.
- A daily intake of new tasks from GitHub, Slack and Linear, and an hourly search for reviews to suggest.
- The pages of the card in the row above the chat in iTerm2.
- A Chrome extension that shows the card of the browser tab.
- A journal of card changes and a week report.

## Requirements

- macOS with iTerm2 (for opening and naming session tabs).
- Python 3.12 or newer (standard library only). The scripts start `/opt/homebrew/bin/python3`.
- Claude Code, for the hooks, `/task` and the background runs.
- `gh`, signed in, for PR and issue states.

## Install

1. Run `install/install.sh`. It creates the data folders, starts the web board at login (launchd agent `com.orch.kanban`), and installs `/task`.
2. Run `install/merge_settings.py`. It adds the hooks of `install/hooks.json` and `cleanupPeriodDays` to `~/.claude/settings.json`. It keeps the existing hooks and writes a backup. New Claude sessions use the hooks.
3. Put the repository folder on your `PATH`, so that `board` works in a shell and in sessions. The install scripts do not do this.
4. Optional: run `install/iterm_workgroup.py` for the iTerm2 upper bar (see below).
5. Optional: load the Chrome extension (see below).

## Local configuration

These files are not in this repository. They live in the board home (`~/.orch/brain/board/`). The board works without them, with less.

- `config.json`: what is specific to your organisation. `kanban/config.py` lists the keys. Without the file the board uses general defaults. The file holds:
  - the GitHub owner and the default repository;
  - the repository table (card ID prefix, short reference, kind);
  - the security labels and the crash labels;
  - the branch patterns of sync PRs and backports (`sync_head`, `sync_repo`, `backport_head`);
  - the CI report pages and the default folder.
- `review-interests.json`: your GitHub login and the component labels of the reviews that you want suggested.
- `review-prompt.md`: the first prompt of a new session of a review card; `{pr}` is the link of the pull request. Without the file the board uses `kanban/review_prompt.md`.
- `intake-identity.json`: `{"slack_user": "<your Slack member ID>", "name": "<your first name>"}`, for the daily intake from Slack.

## Daily use

Cards are files: one file for each task in `~/.orch/brain/board/cards/<card-id>.md` (a TOML header between `+++` lines, then Markdown).

### Web board

Open http://127.0.0.1:4747. The log of the server is `~/.orch/brain/board/server.log`.

The page has a work row and a review row, with one column for each stage. Columns sort by priority, then kind.

The header buttons are "+ New card", "Find new tasks", "Read PR states", "Week report" and "Activity log".
"+ New card" takes the link of an issue, a PR or a Slack thread, or a title.

My move: the list at the top shows the cards whose next action is yours, each with the action as a command.

- The list sorts by weight, then by the kind of move: finish a PR, someone waits for you, triage, work.
- The weight is the priority (`P0` 100 to `P4` 20) plus the kind: security 30, crash and incident 25, escalation 20, fix and review 10, feature 0.
- Your moves on work cards: triage in `new`; the next step in `investigate`, `design`, `code` and `backports`.
- Your moves on `pr` cards: a CI failure that is not judged unrelated, threads to answer, changes requested, all PRs merged, or approved with green CI.
- Your moves on review cards: requested reviews, and reviews in `to-review`, `reviewing` and `findings-drafted`.
- Not your move: waiting, blocked and deferred cards; `backlog`, `watch`, work `review`, `merge-queue`, `posted`, `done`, `taken`; suggested reviews in `new`.

Tracks: a work card shows one line for each PR with its steps (CI, Bot, Human, Merge, Sync, Backports).
Each step has the colour of whose move it is: red yours, amber somebody else's, green done, grey not started.
A review card that you posted says "look again" when the author answered or pushed. "Looked" on its page ends that until the next answer or push.

PR families: link only the PR on a card.
The board finds its sync PR and the backports of both on GitHub. The card page shows them as a tree.

### Card page

http://127.0.0.1:4747/card/<id> opens with a click on a card. It shows:

- the move (or what the card waits for) with the next step;
- the summary;
- the PRs and issues with their state;
- the body as Markdown;
- the fields, the sessions and the recent runs of the card.

Each section saves on its own.

### Command line

`board --help` lists the commands: `list`, `show`, `new`, `move`, `resume`, `wait`, `unwait`, `link`, `unlink`, `role`, `retire`, `restore`, `set`, `source`, `summary`, `open`, `start`, `archive`, and more.

- `board archive <card> "<outcome>"` takes a `done` card off the board. The card file moves to `archive/`, and a dated line with the outcome goes to `archive.md` of the brain.
- `board show` still prints an archived card. `board list --archived` lists archived cards. A new card cannot take an archived ID.
- `board report` prints the weekly update: one line per PR that merged or is open, and your reviews. `--details` prints one section per card.
- `board looked <card>` says that you saw the answers on a review you posted; the card waits for the next answer or push.

### Terminal board

Run `board tui` in an iTerm2 pane. The filter `mine` shows the cards whose next action is yours.

### `/task`

- In a Claude session, `/task <card-id>` links the session to the card. After `/clear` the new session keeps the links.
- A linked session is named `<card-id>: <role>`, for example `sec1005-example: investigate + fix PR 1006`.
- The name shows in the Claude prompt box, the `/resume` list, the iTerm2 tab title and on the board.
- The hook sets the name when the session starts or resumes, and at the next prompt after a link or role change.
- A name that you set with `/rename` stays until the link or role changes.
- A linked session gets a short brief of its card from the hook, and a reminder when the card was not updated for 45 minutes.

## The iTerm2 upper bar

The row above the chat in iTerm2 is the workgroup of the session's tab.
It has a Terminal (a shell in the session's folder) and shows the pages of the card: Card, Source, PR, Files, CI, and Browser.
Browser shows the source, else the PR, else the card page.

- `install/iterm_workgroup.py` adds the members. Run it with iTerm2 closed. With `--live` the members show after the next start of iTerm2.
- The hook sets the pages when a linked session starts or resumes and after `/task`.
- At every prompt the hook sends only the pages that changed. So a new PR reaches its tabs, and a tab that you moved stays where it is.
- A tab with nothing to show says so ("This card has no PR yet."). It takes the link that you paste. It goes to the page by itself when the card gets it.
- A member that the workgroup does not have is skipped.
- When a tab is blank, type `/task <card-id>` in that session: the hook sends every page again.

## The Chrome extension

The folder `extension/` is a Chrome extension that brings the board to the browser tab that you look at.

Install: in Chrome open `chrome://extensions`, turn on "Developer mode", choose "Load unpacked", and select the folder `extension`. Pin the "Board" button to the toolbar.

- The toolbar button has a dot when the page of the tab has a card. The page is a GitHub issue or PR, also its sub-pages such as `/files`. The dot is red when the next move on that card is yours.
- A click opens a popup with the card: stage, source, next step, the status rows (the tracks of its PRs), your move, and the summary. The source, each PR, its sync PR and its backports are links.
- The buttons of the popup:
  - "Looked", on a review of yours that says "look again".
  - "Open card": the card page. A tab that shows it already comes to the front.
  - "Refresh": a new summary.
  - "Open session" or "New session".
  - A stage list to move the card, and the suggested stage when the board has one.
- A page without a card gets "Create card" when it is an issue, a PR or a Slack thread link (`.../archives/...`). The board reads the page and fills in the title, kind and priority.
- When several cards have the page, the card with the page as its source wins. The popup names the others under "Also on".
- Any other page shows the "My move" list.

The extension talks only to `http://127.0.0.1:4747`. The board accepts actions from this extension only: its ID is fixed by the `key` in `extension/manifest.json`, and `config.json` can replace the list with `"extension_ids": [...]`.

## Background runs

- Summaries: background runs write them. The Activity log on the web board pauses and resumes them, clears the queue and refreshes all cards. A column header refreshes the cards of its column. A card page refreshes one card.
- Daily intake: tasks that are assigned to you on GitHub, Slack and Linear become cards in `new`. A review that is requested from you becomes a review card in `to-review`.
- Hourly review search (`board reviews`, also run by "Find new tasks"): open PRs with the component labels of `review-interests.json` become review cards in `new` with `origin = "suggested"`.
  - `expert` labels: PRs of any size.
  - `interested` labels: at most `interested_max_lines` changed lines in `interested_max_files` files, tests not counted.
  - PRs by you or robots, and PRs that another person reviewed already, are skipped. Bot reviews do not count.
  - A suggested card still in `new` or `to-review` moves to `taken` when another person reviews the PR.
  - A review card in `new` or `to-review` moves to `done` when its PR merges or closes.
- Review priorities: requested from you `P1`; suggested `pr-critical-bugfix` `P2`; suggested expert bugfix or performance `P3`; other suggested `P4`.
- PR states: the server reads PR and issue states from GitHub every 10 minutes. "Read PR states" reads them now.

## Tests

`/opt/homebrew/bin/python3 -m unittest discover -s tests -v` (standard library only; Python 3.12+).

GitHub Actions runs them on every push, on Python 3.12 and the newest Python, on macOS (`.github/workflows/tests.yml`).
One test fails when a module imports a name that it does not use.

## Layout of the repository

- `board`: the entry of the command line.
- `kanban/`: the Python package: cards and the store, the server, the hook, the PR states, the summary runs, the intake.
- `web/`: the board page and the card page: HTML, CSS and JavaScript without a build step.
- `extension/`: the Chrome extension.
- `install/`: the install scripts, the launchd agent, the hooks, `/task`, the MCP settings of the background runs, the iTerm2 workgroup script.
- `tests/`: the unit tests.
- `docs/design/`: the design documents.

## License

MIT, see `LICENSE`.
