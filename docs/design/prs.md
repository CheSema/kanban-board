# PRs: states, families, tracks, rounds

## Intent

A task often needs several PRs, and each PR goes its own way: CI, a review bot, human reviewers, the merge queue, a sync PR, backports.
The board reads these facts from GitHub and shows whose move each step is.
It suggests the stage of the card from the facts. The user decides the move.

## How it works

### Reading GitHub

The server reads GitHub in its own thread, the PR poller (`_pr_poller` in `kanban/server.py`). A queue of summary runs does not delay it.
The poller wakes every 15 seconds and reads the stale links every 60 seconds (`App.refresh_prs`).
It reads 8 links at the same time, with the `gh` command of the user.

For each PR link the board runs `gh pr view`. It reads the state, the review decision, the checks, the head commit and the head branch. It also reads the labels and the counts of comments and reviews.
For each issue link it runs `gh issue view` for the state and the count of comments.
For an open PR it can run one more GraphQL call (`THREADS_QUERY` in `kanban/prstatus.py`) for the review threads, the latest reviews, the draft flag and the merge queue.
The board makes this call for the PRs of work cards and for the PRs of review cards in `posted` and `merge-queue`.

The state of the checks is one word:

| State | Meaning |
|---|---|
| `fail` | A check failed, was cancelled, timed out or needs an action. |
| `pending` | No failure, and a check still runs. |
| `pass` | All checks are complete without a failure. |
| `none` | The PR has no checks. |

The answers are in `cache/prs.json` (`PRStatusCache`). A link whose read failed is not read again for 10 minutes.

### Budget and intervals

The PR poll shares the GraphQL budget of the user (5000 points an hour) with everything else that runs `gh`. So each link has an interval.

| Link | Interval |
|---|---|
| An open PR or issue on a card | 10 minutes |
| A link of a review card in `new` or `taken` | 1 hour |
| A merged or closed PR or issue | 6 hours |
| The sync PR of a PR: open | 10 minutes |
| The sync PR of a PR: none yet | 30 minutes |
| The sync PR of a PR: merged or closed | 6 hours |
| The backports of a merged PR | 10 minutes |
| The sync PR and the backports of PRs that are only on `done` or `deferred` cards | 6 hours |

"Read PR states" on the page and `board prs` read every open PR and issue at once. Merged and closed links keep their interval.
The button wakes the poller immediately. `board prs` writes a request file that the poller sees in 15 seconds.

### PR families

A family is a PR, its backports, its sync PR and, one level below the sync PR, the backports of the sync PR (`kanban/family.py`).
The board builds a family for every PR on a work card. A review card has no family: its PR belongs to another person.

- A sync PR carries a PR of `default_repo` into `sync_repo`. Its head branch is the one that `sync_head` gives for the number of the PR, for example `sync/pr/101`.
- The board finds the sync PR with one `gh pr list --head <branch>` (`SyncCache`, `cache/sync-prs.json`). When the branch was used again, the newest PR counts.
- A backport is a PR whose head branch matches `backport_head`: `cherrypick/<release>/<N>` or `backport/<release>/<N>`.
- The board finds the backports of a merged PR and of a merged sync PR with one `gh pr list` for each (`BackportCache` in `kanban/backports.py`, `cache/backports.json`).

The card file is not changed. A card needs only the PR itself in its links.
A sync PR or a backport that somebody typed on a card goes into its family, so nothing is listed two times.
A sync PR or a backport whose origin is not on the card is a family of its own.

The card page shows the tree in its table of links. The PR comes first. Below it are one line for each release of its backports, and the line of its sync PR. Below the sync PR are its backports.
The board card shows one group for each PR: the PR, a mark `bp done/all`, the sync PR, and the mark of the backports of the sync PR.
The mark has the colour of the worst state, and its tooltip lists the releases.

### Backports

For every release a bot opens a cherry-pick PR. When that PR merges, a backport PR into the release branch follows.
The board shows one state for each release, the newest release first.

| State | Tone | Meaning |
|---|---|---|
| "merged" | done | The backport PR is merged. |
| "declined" | done | The backport or cherry-pick PR is closed without a merge. |
| "resolve conflicts" | todo | The cherry-pick PR is open. Without conflicts the bot merges it immediately. |
| "backport PR not created yet" | wait | The cherry-pick PR is merged, and the backport PR is not there yet. |
| "N failed" | todo | Checks of the backport PR failed. |
| "CI running, N of M left" | wait | Checks of the backport PR run. |
| "green: merge it" | todo | All checks of the backport PR passed. |
| "open" | wait | The backport PR has no checks yet. |

### Tracks

A track is one line for one PR family (`kanban/track.py`). It is a list of steps in a fixed order. Each step has a short text and a tone.

| Tone | Colour | Meaning |
|---|---|---|
| `todo` | red | The user's move. |
| `wait` | amber | The move of somebody else: CI, a bot, a reviewer, the queue. |
| `done` | green | Finished. |
| `off` | grey | Not started. |

The steps of an open PR:

| Step | Texts |
|---|---|
| `CI` | "running, N of M left" (`wait`); "N failed, not judged" or "N failed, related" (`todo`); "N failed, unrelated" (`done`); "green" (`done`); "no checks yet" (`off`). |
| `Bot` | "N to answer" (`todo`); "blocker" (`todo`); "N answered, the bot's turn" (`wait`); "approved" (`done`); "approved before the last push" (`wait`); "no open findings" (`done`); "not yet" (`off`). |
| `Human` | "N to answer" (`todo`); "changes requested by X" (`todo`); "N answered, the reviewer's turn" (`wait`); "approved; N open discussions block the merge" (`wait`); "approved" (`done`); "reviewed by X; no approval yet" (`wait`); "no reviewer yet" (`wait`). |
| `Merge` | "ready: add it to the merge queue" (`todo`); "in the queue, position N" (`wait`); "draft" (`off`). |
| `Sync` | The CI of the sync PR: "N failed" (`todo`); "CI running" (`wait`); "green" (`done`); "no checks yet" (`off`); "merged" (`done`); "closed" (`off`). |

"Merge" is ready when the PR is approved, has no unresolved thread, its CI step is done, and no other step is `todo`.
Nobody reviews a sync PR, so a red CI of a sync PR is the user's move.

A merged PR continues with these steps: "merged", `Backports` (each release that is not done, then the done releases in groups), `Sync`, `Sync backports`.

The status block of a work card shows one track row for each PR. The label of the row is the PR and links to it.
"Blocked" and "Waiting" stay as their own rows.
A review card has no tracks. It shows a "CI" row and a "Merge" row for the PR that it is about, and a "Review" row for the user's own review.
The "CI" row of a review card reads "running" with the count of checks, "failed" with the verdict, or "green" with "ready for review" or "approved — ready to merge".
A failed CI on a review card is amber: the author must fix it.

### Rounds of review

The board reads the rounds from the review threads and the latest reviews (`review_threads` in `kanban/prstatus.py`).

- A thread counts while it is unresolved.
- When the PR author did not write the last comment of the thread, the thread is "to answer": the user's move.
- When the PR author wrote the last comment, the thread is "answered": the turn of the bot or of the reviewer.
- The account that opened the thread decides between bot and human. An account is a bot when GitHub marks it as a bot, when its login ends with `[bot]`, or when it is in `bots` of the configuration.
- Every unresolved thread blocks the merge, also a thread that the author answered.

The verdict of the review bots comes from their latest reviews:

| Verdict | Meaning |
|---|---|
| changes requested | "blocker". |
| approved | The approval is on the head commit. |
| approved before the last push | The approval is on an older commit. |
| commented | The bot reviewed and has no open findings. |

The board also reads the people who reviewed the PR, the reviewers whose latest review requests changes, and whether the PR is a draft.

### The user's own reviews

The board follows the reviews that the user posted on the PRs of other people.
It needs the GitHub login of the user from `review-interests.json` (see `intake.md`).
With the login it reads the latest review of the user, whether the PR was pushed after it, the unresolved threads of the user, and how many of them somebody answered.

A review card in `posted` or `merge-queue` shows a row "Review":

| Text | Tone | When |
|---|---|---|
| "look again: the author answered N of your threads" | todo | Somebody answered threads of the user. |
| "look again: the author pushed after your review" | todo | The user did not approve, still has open threads, and the PR has a new commit. |
| "you approved" | done | The latest review of the user is an approval. |
| "you looked; waits for the next answer or push" | wait | The user marked the answers as seen ("Looked"), and nothing came after that. |
| "posted; the author's turn" | wait | All other cases. |

"Look again" is a move of the user. It is in "My move" also when the card has a waiting flag: the wait is over.

"Looked" ends it without a reply on GitHub: the button on the card of the board, on the card page and in the popup of the Chrome extension, or `board looked <card>`.
The board stores on the card what the user saw (`looked`): the head commit of the PR, the time of the newest answer in the threads of the user, and the count of answered threads (`look_key` in `kanban/moves.py`).
"Look again" comes back when one of the three changes: a new answer or a new push.
For a card in `posted` the board suggests the stage `reviewing`.

### The CI verdict

A session or a summary run judges the current CI failure of a card with `board ci <card> related|unrelated|clear "<note>"`.
The verdict stores the head commit and the count of failed checks of each failing PR (`ci_head`).
A new push or a new failure drops the verdict.
A failure that is judged `unrelated` counts as done. Without a verdict the failure is "not judged", and the user must check it.
A summary run sets a verdict only when the PR makes it clear, for example when the CI bot names a known flaky test.

### What is left on a PR

`pr_left` in `kanban/prstatus.py` lists what is left for the user on the open PRs of a work card:
CI running, CI to fix or to judge, bot threads to answer, review threads to answer, changes requested.
With nothing left the line reads "nothing left for you — waiting for review", "approved — ready to merge", or the state of the merge queue.
The items of a sync PR start with "sync PR:".

- `board show` ends with this line, so the summary runs use the same rule.
- The terminal board shows it in the view of a card.
- "My move" of a card in `pr` uses the same items.

A PR also has one short state label: "merged", "closed", "in merge queue (#N)", "approved", "approved; N open discussions block merge", "N open discussions", "changes requested", "open".
The card page shows it in the "State" column, and the board card in the tooltip of the link.

### Stage suggestions

The board suggests a stage when the facts show it (`suggest` in `kanban/prstatus.py`, `stage_with_tracks` in `kanban/moves.py`).
A suggestion needs the state of every PR of the card.

The board applies a suggestion by itself, right after it reads the PR states (`App.apply_suggestions`, called by the PR poller). The move costs no AI run. One suggestion is the user's decision and stays a button: `posted` to `reviewing` for "look again".

- The card file gets `updated_by = "board"`, and the journal records the move with `by: board`. It is not the user's own work in the week report.
- The board makes a move once for each fact (`cache/auto-moves.json` holds the last move of each card). When the card is back in the stage it came from and the same suggestion holds, somebody moved it back: the board leaves it there, and the suggestion shows as a button. The fact is new again when the suggestion was gone in between.
- A card that changed since the board was read is left for the next pass. So is a card whose refresh run works now: the run reads the card and writes it back, and a move in between would look to it like a change of the user.
- Each move is written to `cache/auto-moves.json` at once, so a failure later in the pass does not lose it. The file is a cache: an unreadable file or entry counts as no record, and the record of a card that left the board is dropped.
- A move by the board is no reason for a new summary. The PR change behind the move is one already.
- For 24 hours the card says "moved from <stage> by the board: <reason>", with "undo".
- A refresh run may still move its card: it knows what facts cannot show, for example an issue that was closed as fixed.

| Card | Facts | Suggested stage |
|---|---|---|
| Work card in `pr`, `review` or `merge-queue` | All PRs are merged. | `backports` |
| Work card in `pr` or `review` | Every open PR, except a sync PR, is in the merge queue. | `merge-queue` |
| Work card in `pr` | Nothing is left: no CI that runs or fails without a verdict, no threads to answer, no requested changes. And no track has a move of the user. | `review` |
| Work card in `review` | Something needs the user: a failure, threads, requested changes, a ready merge, the red CI of a sync PR. CI that only runs does not count. | `pr` |
| Work card in `merge-queue` | A PR left the queue without a merge. | `pr` when something needs the user, else `review` |
| Work card in `backports` | Every backport is merged or declined. | `watch` |
| Review card in `posted` | The PR is in the merge queue. | `merge-queue` |
| Review card in `merge-queue` | The PR left the queue without a merge. | `posted` |
| Review card in `posted` or `merge-queue` | The PR is merged or closed. | `done` |
| Review card in `posted` | "Look again" applies. | `reviewing` |

A review card is about the PR in its source. So these rules use the source PR of a review card and also its PR links.

### PR changes in the journal

When a PR of a work card changes on GitHub, the poll writes a line to the journal with the writer `github`:
merged, closed, reopened, approved, changes requested, entered the merge queue. The week report uses these lines.

## Decisions

- 2026-12-14: The board asks `gh` for the state of every PR link at most every 10 minutes and keeps the answer. When the facts change, the card shows a suggested stage. The card moves only when the user accepts.
- 2026-12-14: A review thread counts while it is unresolved and the PR author did not write its last comment. Reason: this is what is left for the user.
- 2026-12-14: Every unresolved thread blocks the merge, also one that the author answered. So "approved" alone does not mean "ready to merge".
- 2026-12-14: A PR in the sync repository whose head branch matches `sync_head` is the sync PR of a PR of the default repository. The board shows the two as one change. Reason: some teams carry each public PR into a private repository.
- 2026-12-14: The intervals follow the GitHub budget: open links of work cards every 10 minutes, review cards that nobody took every hour, merged or closed links every 6 hours.
- 2026-12-14: The user asked for a readable CI status: running; failed, split into unrelated (a known issue) and related; all green.
- 2026-12-14: The CI verdict stores the head commits of the failing PRs, so a new push drops it. A summary run sets it only when the PR makes it clear, because the run cannot see the history of the main branch.
- 2026-12-15: The PR poller is its own thread, 8 links at a time. `board prs` and the "Read PR states" button read every open link at once.
- 2026-12-15: "My move" of a card in `pr` uses the same items as the line of what is left. A PR in the merge queue, or approved but blocked by open discussions, is not the user's move.
- 2026-12-15: The review row got the stage `merge-queue` between `posted` and `done`. A review card follows the PR in its source: the CI row, the queue, the suggestions.
- 2026-12-15: The board finds the backports of each merged PR of a card in `backports` and shows one state for each release. When every release is merged or declined, the card suggests `watch`.
- 2026-12-15: "My move" in `backports` follows the backport states: it names the first release that needs the user. When CI only runs, the card is not the user's move.
- 2026-12-17: PR families. The user: "make all links on PR + sync PR + its backports in all cards structured well, now and for the new cards and links", and "backports for sync on one level under its sync". The board finds the sync PR and the backports; the user does not type them.
- 2026-12-17: The backports are read for every work card, not only in the `backports` stage. PRs that are only on `done` or `deferred` cards are read every 6 hours.
- 2026-12-17: The card file is not changed by a family. It keeps what the user or a session linked.
- 2026-12-18: Tracks. The user: an issue can take several PRs, and each needs its own way through review; and "handle the PR's (and review) rounds better: bot approves/blocker, human questions, CI failures, merging queue, backporting".
- 2026-12-18: The user decided that the tracks are inside the card, with no card for each PR. Reason: 11 of 55 work cards had several PRs, and a card for each PR would double their summaries and split their sessions.
- 2026-12-18: One track row for each PR replaced the mixed rows "CI", "Review", "Merge" and "Backports" of a work card. A review card keeps its "CI" and "Merge" rows.
- 2026-12-18: The stage rules stay, and the tracks add what only they know: a ready merge, and the red CI of a sync PR that the board found.
- 2026-12-18: The board reads the verdict of the review bots and the threads that the author answered, with the same GraphQL call for each open PR as before.
- 2026-12-18: A posted review is the user's move again when the author answers or pushes. "Look again" wins over the waiting flag of a posted review, because the wait is over.

- 2026-12-18: "Looked" was added (user: "how I do give a hint that I looked"). Before, "look again" stayed until the user replied or resolved the thread on GitHub.

- 2026-12-18: The board reads the title and the merge time of a PR for the report. A PR entry carries the version of the read (`READ_VERSION`); an entry of an older version is read again at once, so new fields reach the old entries.
- 2026-12-21: The board applies its fact-based suggestions by itself. The user: "allow ai refresh to apply the move, like to done or merge queue or other obvious". The suggestions were never from the AI: the board derives them from GitHub, so it can apply them at every read and without a run.

## Limits

- The board reads the first 100 review threads and the latest 50 reviews of a PR.
- The board looks up a sync PR only for a PR of `default_repo`, and only when `sync_head` gives exactly one branch name for a PR number.
- The backport lookup searches the PRs that have the number of the origin PR in their title, at most 100.
- Without the login of the user in `review-interests.json`, the board cannot follow the user's own reviews. The "Review" row and "Look again" are then off.
- A review card has no family and no tracks.
- A summary run cannot see the history of the main branch, so it cannot always judge a CI failure.
- The stage `reviewing` is suggested for "Look again" only from `posted`, not from the `merge-queue` stage of the review row.
- When CI changes between failed and green, a work card moves between `pr` and `review` each time.
