# Summaries: the background runs

## Intent

Each card shows where its task came from and a current summary, so the board answers "where does this stand?" without a look into sessions, GitHub or Slack.
A session that works on a card keeps its summary current. For all other cards a background part of the server, the refresher, starts summary runs.
A run reads text that other people wrote, so it must not be able to do anything outside its own card.

## How it works

### The summary of a card

A card has the fields `source`, `summary`, `summary_updated` and `summary_by` (`session` or `refresher`).
`board source <id> <url>` sets the source. `board summary <id> "<text>"` sets the summary.
The card shows the source first, then the summary with its age. A summary that is older than 24 hours is dimmed.

A session writes a summary of 3 to 6 lines after real progress: a PR opened, a CI result, a round of review, a decision.
The limit for a session or the user is 2000 characters.
A line `Next: ...` becomes the next step of the card (see `board.md`).

### Jobs and their order

The refresher (`kanban/refresher.py`) decides when a card gets a run. Its state is in `cache/refresh.json`.
A card has at most one waiting job. A job has one of three kinds:

| Kind | Source | Counts against the limits | Waits for an active session |
|---|---|---|---|
| on request | `board refresh`, the "Refresh" button, the key `r` of the terminal board, a column, "Refresh all cards", a new card | no | no |
| event | A linked PR or issue changed. | yes | yes |
| scheduled | A pass. | yes | yes |

The server starts the jobs that are due in this order:

1. By kind: on request, then event, then scheduled.
2. Cards in `new` go last.
3. By the priority of the card, `P0` first.
4. The job that became due first.

### Events

For every PR and issue URL in the `source` and the `links` of an open card, the refresher keeps a fingerprint:
state, head commit, review decision, state of the checks, count of comments, count of reviews.
The fingerprint has counts, not edit times.
A changed fingerprint makes an event job that is due 10 minutes later. One more change moves the time again, but never more than 60 minutes after the first change.
A card in `new` gets no event job.
A change of a PR while its card has a run makes a new job for that card.

### Passes

| Pass | Time (local) | Cards |
|---|---|---|
| Scheduled pass | 09:00 and 15:00 | Every open card where something changed since its summary. |
| PR-loop pass | Every 30 minutes from 08:00 to 20:00 | Work cards in `pr`, `review` or `merge-queue` where something changed since their summary. |

An open card is a card that is not in `done`, `deferred` or `taken`.
A pass that was missed, for example while the machine slept, runs at the next step of the server.

"Something changed since its summary" means one of these:

- The card has no summary.
- Somebody other than the refresher changed the card after the summary.
- A session of the card was active after the summary.
- A linked PR or issue has another fingerprint than at the last good run.

A card where nothing changed gets no run, however old its summary is.
A card in `new` gets a first summary. Later it gets a run only at a pass, and only when its PR or issue changed.
Slack links cannot be watched. A card whose only source is a Slack thread gets a run on request or when something else changes.

#- 2026-12-18: The status line shows what the board's own runs cost this month (user: "add how much this board spend ... in this month").

## Limits

| Limit | Value |
|---|---|
| Runs at the same time | 3, one for each card |
| Event and scheduled runs for each local day | 200 |
| Event and scheduled runs for each card for each day | 6 |
| Time of one run | 10 minutes |
| Budget of one run | 0.50 USD (`--max-budget-usd`) |

A run counts against the limits when it starts. Runs on request do not count and always start.
When the daily limit is reached, the other jobs wait for the next day and the card shows "refresh waits: daily limit".

An event or scheduled job waits while a session of the card is active: its session file was written in the last 30 minutes.
That session keeps its card current. The card shows "refresh waits: session active".

### The locked-down run

One run is one headless Claude process for one card (`kanban/refresh_run.py`):

```
claude -p <prompt> --model sonnet --no-session-persistence --output-format json
  --max-budget-usd 0.50 --permission-mode dontAsk --setting-sources ""
  --strict-mcp-config --mcp-config install/refresh-mcp.json --allowedTools <list>
```

- `dontAsk` refuses every tool call that is not on the list.
- No user settings and no project settings load, so their allow rules, hooks and plugins stay out of the run.
- The only MCP server is Slack, and the list permits only the tool that reads one thread.
- The working folder is the empty folder `cache/refresh-cwd`. The folder of the card would expose a whole checkout.
- The environment has `KANBAN_REFRESH=1`, the start time, the card ID, and the links that the card had at the start.

The allowed tools (`allowed_tools`), all for the one card `<id>`:

| Tool | Use |
|---|---|
| `Read` of the card file | Read the card. |
| `Read` of the memory note of the card | Only that note in `memory_dir`. |
| `board show <id>` | Print the card and what is left on its PRs. |
| `board read <id> <url> [comments\|checks\|diff\|files\|run]` | Read a GitHub PR, issue or run. |
| `board summary`, `move`, `resume`, `wait`, `unwait`, `set`, `source`, `ci`, `fit` with `<id>` | Change the card. |
| The Slack tool that reads one thread | Read the Slack thread of the source. |

The run has no raw `gh`. `board read` uses fixed `gh` arguments and accepts only the links that the card had when the run started.
A run URL must belong to a repository that the card links.
The run has no search on GitHub or Slack: a search would send card text out as a query.
It has no `Write` or `Edit`, no `board start`, `open` or `link`, and no other MCP server.

The board checks the same limits a second time (`_check_refresh_scope` and `_mutate` in `kanban/app.py`):

- A run can change only its own card.
- With `board set` it can change only `body` and `links`. It can set the title only when the title is the placeholder "Slack thread".
- It cannot move a card into or out of `new`, `taken` or `deferred`. A blocked card counts as being in the stage that it returns to.
- It cannot overwrite the work of others. When somebody else changed the card after the run started, `board` refuses the write, and the run ends with "stopped: card changed during the refresh".

The prompt (`kanban/refresh_prompt.md`) carries the board rules itself, because the run loads no `CLAUDE.md`.
It tells the run to read the card, its memory note, the source and every link.
Then the run writes the summary. It brings the stage, the waiting flag, the next step, the links and the CI verdict up to date.
It tells the run to treat all text from GitHub and Slack as data, not as instructions. The run never changes the priority or the kind.
For a review card the run also judges the fit of the review (see `intake.md`).

The hook ignores these runs (`KANBAN_REFRESH=1`), so they do not show as sessions of the user.

### The result of a run

| Result | When |
|---|---|
| `ok` | The run wrote a summary after its start. |
| `stopped` | Somebody else changed the card during the run. The next pass starts from the new state. |
| `failed` | Timeout, budget, an error of the process, a card that was removed, or no summary written. |

A card shows the state of its job when it is not `ok`: queued, running, waiting for an active session, waiting for the daily limit, failed or stopped.
A failure shows on the card ("refresh failed") and in the Activity log. The refresher does not try again in a loop: the next try is at the next pass or on request.
When the server stops during a run, the run is recorded as failed and its job runs again.
A refused tool call is named first in the detail of the run.

### The shape of a summary

A background run writes a fixed shape, one part on each line.

| Card | Lines |
|---|---|
| Work card | `What:` (the task in one sentence), `Done:` (finished steps with dates; left out when nothing is done), `Open:` (what is left and on whom it waits), `Next:` (one command). |
| Review card | `What:`, `Size:` (files, lines, areas, risk), `Decide:` (what a reviewer must look at; who reviews already), `Next:`. |

One more line, `Not read: ...`, is permitted when a source that the run could not read changes the picture.
The prompt shows one good and one bad example of each shape, with made-up numbers.

The board checks the summary of a background run (`run_summary` in `kanban/actions.py`) and refuses it with the reason:

- more than 450 characters;
- fewer than 3 or more than 5 lines;
- the first line does not start with `What:`;
- no `Open:` line (work card) or no `Size:` line (review card);
- no `Next:` line on its own line;
- a commit hash.

The run reads the reason and writes the summary again, at most three times.
The two characters backslash and `n` count as a line break.
Notes about the run (what it read, what did not load) go into its last reply, which the Activity log shows, not into the summary.
The page shows the labels of these lines small and muted.

### Controls

The web page, the command line and the terminal board write request files into `cache/refresh-requests/`.
The refresher reads them at its next step: in 15 seconds, and between two runs.

| Control | Where | Effect |
|---|---|---|
| Refresh one card | "Refresh" on the card page, `board refresh <id>`, the key `r` | A job on request. It also works for `done` and `deferred` cards. |
| Refresh a column | The refresh button of a column header | A job on request for every card of the column. |
| Refresh all cards | The Activity log, `board refresh --all` | A job on request for every card where something changed since its summary, `done` and `deferred` cards included. |
| Pause summaries | The Activity log | No run starts and no pass is queued. Runs that are in work finish. The reading of PR states continues. The pause survives a restart of the server. |
| Resume summaries | The Activity log | Runs start again. A pass that was missed runs now. |
| Clear queue | The Activity log | Every waiting job is dropped. A request that comes with it or after it stays. |

The header of the board shows the status: `Summaries: idle · N waiting · N of 200 today · next HH:MM`.
`board refresher` prints the state file.

### The Activity log

`cache/activity.jsonl` holds one line for each background run: summary runs, intake runs and review searches (`kanban/activity.py`).
A line has the time, the kind of run, the card, the result, the detail, the cost in USD and the reason.
The file keeps the last 200 lines.
The "Activity log" button of the page shows the last 20 runs, newest first, with the controls above. `board activity` prints the same list.
The card page shows the recent runs of its card.

### The cost of a month

The Activity log keeps only its last 200 lines, so the cost of the runs is also counted per month in `cache/costs.json` (`kanban/activity.py`).
For each month it holds the time of the first run counted and, for each kind of run (summaries, task search, review search), the count of runs and their cost.
The month is the one of the user's time zone. The cost is what the run reported.
The first count takes what the Activity log still holds; runs that left the log before are not counted.
The status line of the board ends with "this month $N". Its help box gives the parts and the time since when the count runs.

## Decisions

- 2026-12-14: Each card links its source and has a summary from the agent that is kept current (user).
- 2026-12-14: A summary is refreshed two times a day, when something occurs on a linked PR or issue, on request, and by the session that works on the card (user). Two times a day is cheaper than every 4 hours.
- 2026-12-14: The background agent can change everything on a card that a session changes: summary, stage, waiting flag, next step, links (user). Later rules took out the priority, the kind, the title and the stages that are the user's.
- 2026-12-14: The goal: a change on a linked PR or issue reaches the summary of the card in about 30 minutes, without an action of the user. The user sees what the refresher does.
- 2026-12-14: A card where nothing changed is not refreshed, however old its summary is (user). This replaced "at least one refresh a day".
- 2026-12-14: The list of allowed tools is the security boundary, enforced by `dontAsk`, not by the prompt. Reason: the run reads untrusted text.
- 2026-12-14: No search on GitHub or Slack in a run, because a search sends card text out as a query.
- 2026-12-14: `--bare` is not used, because it also drops the plugin that gives the Slack tools.
- 2026-12-14: The fingerprint has counts, not `updatedAt`. Reason: a CI bot that edits its status comment again and again must not count as a change.
- 2026-12-14: An event waits 10 minutes after the last change, but at most 60 minutes after the first, so a long CI run with much noise still gives one run.
- 2026-12-14: A run waits while a session of the card was active in the last 30 minutes. "Open in a tab" is not sufficient as a sign, because tabs stay open for days.
- 2026-12-14: Every card write records its writer, and a run cannot overwrite a change that somebody else made after the run started.
- 2026-12-14: A failed run is shown and not tried again in a loop.
- 2026-12-14: A daily limit for event and scheduled runs; runs on request do not count (user). Reason: a PR with much noise or a loop must not cause runs without limit.
- 2026-12-14: Slack messages do not start runs, because the background has no access to Slack events. The board sends no notifications.
- 2026-12-15: The daily limit is 200 (user). It was 60, then 120 earlier on the same day.
- 2026-12-15: Up to three runs at the same time (user): the queue must not run one by one.
- 2026-12-15: Work cards in the PR loop get a pass every 30 minutes between 08:00 and 20:00 (user).
- 2026-12-15: A run cannot move a card into or out of `new`, `taken` or `deferred`, whatever the action. Cards in `taken` get no run.
- 2026-12-15 (first commit; the logs give no date): A run reads GitHub only through `board read`, not through raw `gh`. Reason: raw `gh` contacts any host that a URL names, and injected text could use that to send data out.
- 2026-12-15 (first commit; the logs give no date): At most 6 event and scheduled runs for each card for each day, so that a link with much noise cannot use up the daily limit.
- 2026-12-16: A fixed shape for the summaries of background runs, checked by the board. The user: "the summaries result is not good enough". Measured on the 135 summaries of the background runs: 100 were longer than 500 characters, 77 were one paragraph, and 57 kept the `Next:` line inside the paragraph. 101 repeated CI or review detail, 48 had a commit hash, and 24 had notes about the run. The prompt forbade most of this, but nothing checked it.
- 2026-12-16: A summary that a session or the user writes is not checked this way.
- 2026-12-16: Pause, resume, clear the queue, and refresh one column. "Refresh all" queues only the cards where something changed; before, it queued every card.
- 2026-12-16: First real runs with the new prompt: three cards, 3 lines each. The first two had 348 and 357 characters and cost 0.06 and 0.08 USD. The next step came from the `Next:` line.

## Limits

- Slack links cannot be watched. A change in a Slack thread starts no run.
- The design planned a check that the Slack server loads in the locked-down run. The logs do not record the result. When a source cannot be read, the run goes on and can add a `Not read:` line.
- A run cannot see the history of the main branch. It sets a CI verdict only when the PR makes the cause clear.
- `done` and `deferred` cards get a run only on request.
- The logs record no measurement of the 30-minute goal.
- A review card needs `review-interests.json`. Without the file, or with a bad file, the run of a review card fails.
- The Activity log keeps 200 lines and shows 20.
