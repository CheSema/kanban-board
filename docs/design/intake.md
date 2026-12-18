# Intake: new tasks and reviews

## Intent

New work must come to the board by itself.
One time a day the server looks for tasks that are assigned to the user on GitHub, Slack and Linear.
One time an hour it looks for PRs in the areas of the user that nobody reviews yet, and suggests them as reviews.
The user can also make a card from one link.

## How it works

### The daily intake

The intake (`kanban/intake.py`) runs in the server every day at 08:30 local time. A run that was missed occurs at the next step of the server.
"Find new tasks" on the page and `board intake` start it on request. `board intake --now` runs it in the command itself.
One intake runs at a time. Its state is in `cache/intake.json`.

GitHub, without an agent:

- `gh search issues --assignee=@me --state=open`: the open issues that are assigned to the user.
- `gh search prs --review-requested=@me --state=open`: the PRs where a review is requested from the user.
- Both get `--owner=<owner>` when `config.json` names an owner. Each search reads at most 200 results.

Slack and Linear, with one locked-down agent run for each intake (`kanban/intake_run.py`):

- The run is `claude -p` with `--permission-mode dontAsk`, no settings, and `--strict-mcp-config` with only the Slack and the Linear server (`install/intake-mcp.json`).
- Its working folder is empty. It has no shell, no file access and no board commands.
- Its tools only read: the Slack search and the read of a thread; the Linear list of issues, one issue, and the identity of the user.
- It lists the Linear issues that are assigned to the user and not finished.
- It searches Slack for messages of the last 2 days that ask the user to do something. It leaves out thanks, bot reports, notices of GitHub assignments, and requests that the user answered already.
- It needs `intake-identity.json` in the board home: `{"slack_user": "<your Slack member ID>", "name": "<your first name>"}`.
- It answers with one JSON object: `{"items": [{"url", "title", "why"}], "unreadable": []}`.

The server checks the answer before an item becomes a card:
at most 20 items, only URLs of `https://<workspace>.slack.com/` and `https://linear.app/`, titles cut to 120 characters and to one printable line.
When the run fails, the GitHub intake still occurs, and the header of the board shows the failure.

### The card of a found task

| Field | Value |
|---|---|
| `stage` | `new` for a task. `to-review` for a requested review. |
| `source` | The item. |
| `kind` | From the repository table of `config.json`, for example `escalation` for a tracker of escalations. Else `fix`. |
| | `feature` when the issue has the label `feature`. |
| | `crash` when the issue has a crash label of the configuration. |
| | `security` when the repository is marked `security` and the title matches `security_title` or the issue has a security label. |
| | `review` for a requested review. |
| `priority` | `P0` for `security`, `P1` for `crash`, `P1` for a requested review, else `P2`. |
| `title` | From the item. For a security issue the tag is cut from the title. |
| Card ID | `<prefix>-<number>` for a GitHub issue, `rev-<number>` for a review (`rev-<prefix>-<number>` outside the default repository), the Linear key for Linear, a slug of the title for Slack. |
| Body | One line that says where the task came from, for example "New from GitHub: assigned to you." |

The summary comes from the next pass of the summary runs (see `summaries.md`).

No duplicates:

- An item whose URL is the source or a link of a card, on the board or in the archive, is skipped.
- The intake remembers every URL that became a card, so a card that the user removed does not come back.
- The first run takes only items that changed in the last 30 days. It remembers the older items as seen. Crash and security issues are taken at any age.

### The hourly review search

The review search (`kanban/review_search.py`) runs every hour. "Find new tasks" and `board reviews` start it on request.
It needs `review-interests.json` in the board home:

| Key | Meaning |
|---|---|
| `login` | The GitHub login of the user. |
| `expert` | Component labels (`comp-*`) where the user is an expert: PRs of any size. |
| `interested` | Component labels that the user knows less: only small PRs. |
| `interested_max_lines`, `interested_max_files` | The size limit for `interested` PRs. Defaults: 400 changed lines in 10 files. Tests do not count. |
| `exclude_authors` | Logins whose PRs and reviews do not count. |
| `first_run_days` | How far back the first search looks. Default: 7 days. |

The search takes open PRs that are not drafts, with one of the labels, not by the user and not by robots, created since the first search.
For each candidate it reads the PR. It skips a PR that another person reviewed already. Reviews of bots do not count.
A PR that passes becomes a review card in `new` with `origin = "suggested"`, the PR as its source, and a body line that names the labels.
An expert match wins over an interested match.

Priorities of review cards:

| Review | Priority |
|---|---|
| Requested from the user | `P1` |
| Suggested, with the label `pr-critical-bugfix` | `P2` |
| Suggested, expert area, with the label `pr-bugfix` or `pr-performance` | `P3` |
| Other suggested reviews | `P4` |

### Review cards and who they are for

The same hourly run looks at every review card in `new` or `to-review` that has a PR as its source:

| Fact | Effect |
|---|---|
| The PR is merged or closed. | The card moves to `done` with the note "Closed <date>: the PR is merged; no review from you." (or "closed"). This applies to suggested and requested reviews. |
| The card is suggested, and the user is an assignee of the PR or a review is requested from the user. | The card becomes the user's: it moves to `to-review`, loses its `suggested` origin, and gets the note "Yours since <date>: ...". It gets `P1` when the review is requested. |
| The card is suggested, and a colleague reviewed the PR. | The card moves to `taken` with the note "Taken <date>: reviewed by ...". |
| The card is requested, and a colleague reviewed the PR. | The card stays. The request to the user still stands. |

So the stages of the review row say who a review is for:

- `new` holds only suggested reviews. A suggested review stays there until the user or a session of the user takes it. It shows the badge "suggested".
- A review that is requested from the user starts in `to-review`.
- `taken` holds only suggested reviews that a colleague reviewed first.
- Every review card in another stage is one that the user was asked for or took.

A summary run cannot move a card into or out of `new`, `taken` or `deferred` (see `summaries.md`).
Suggested reviews in `new` are not in "My move".

### The fit of a review

The summary run of a review card also reads the list of files that the PR changes (`board read <card> <pr> files`, not the full diff).
It records how well the review fits the user with `board fit <card> must|best|ok|no "<why>"`.

| Fit | Meaning |
|---|---|
| `must` | The user must review it: a review is requested from the user by name, the PR is assigned to the user, or someone in the PR asks the user. |
| `best` | The change is in the core of the expert areas of the user. |
| `ok` | The change is in the areas of the user, but another reviewer can do it as well. |
| `no` | Not for the user. |

The areas and the login come from `review-interests.json`. The fit does not change the priority of the card.
The board shows the fit as a badge. The `new` column of the review row sorts by fit, then by priority.

### A new card from its source

"+ New card" asks one thing: the link of the source, or a title. `board new --source <url>` does the same (`kanban/newcard.py`).

| Source | The card |
|---|---|
| A GitHub issue | Title, kind, priority and card ID by the rules of the intake. Stage `backlog`. |
| A PR of another person | A review card in `to-review`, priority `P2`, the PR as its source. |
| A PR of the user | A work card with the PR as its link. Stage `pr` when the PR is open, else `backlog`. |
| A Slack thread | A card with the placeholder title "Slack thread" in `backlog`. The board cannot read Slack itself. |
| A title only | A card in `backlog` (or `to-review` for kind `review`) with kind `fix` and priority `P2` unless given. |

When a card has the link as its source or as a link already, the board opens that card and creates nothing.
After it creates the card, the board asks for a summary run. The run writes the summary.
For the placeholder title the run can set the real title. This is the one case where a run changes a title.
Then the card page opens, and the user revises the card.

A work card that the user makes is in the work row from the start. The stage `new` is only for tasks that the intake finds.

## Decisions

- 2026-12-14: A daily search for tasks that are assigned to the user: GitHub issues, GitHub review requests, Slack, Linear (user).
- 2026-12-14: Found tasks go directly to the board, into a new stage `new` at the start of each row (user).
- 2026-12-14: The first run takes only items that changed in the last 30 days; older open items are marked as seen and stay off the board (user).
- 2026-12-14: Slack and Linear are read by one locked-down agent run with only read tools. The server checks its answer before anything becomes a card. Reason: the run reads text of other people.
- 2026-12-14: Every URL that became a card is remembered, so a card that the user removed does not come back.
- 2026-12-14: A review that is requested from the user is `P1`, above every suggested review (user).
- 2026-12-14: The summary run of a review card records the fit. The fit does not change the priority.
- 2026-12-15 (first commit; the logs give no date): The review search does not use `review:none` of GitHub, because a review bot reviews almost every PR. The search reads the reviews and does not count bots.
- 2026-12-15 (first commit; the logs give no date): The areas of the user are in the local file `review-interests.json`, because the board cannot read the expertise list of the team itself.
- 2026-12-15: A suggested review stays in `new` until the user or a session of the user takes it. A summary run cannot move it. So every review card outside `new` and `taken` is the user's.
- 2026-12-15: A review that is requested from the user starts in `to-review`, not in `new`. `taken` is only for a suggested review that a colleague reviewed first.
- 2026-12-15: A review card in `new` or `to-review` whose PR merged or closed moves to `done`: no review is necessary.
- 2026-12-15: A suggested review becomes the user's when the user is an assignee of the PR or a review is requested from the user.
- 2026-12-15: A new card from its source: the user gives one link and the board fills in the rest. A Slack thread gets a placeholder title that the first summary run replaces.

## Limits

- Without `intake-identity.json` the Slack and Linear part fails. The board shows the failure, and the GitHub part still runs.
- Without `review-interests.json`, or with a bad file, the review search stops and the Activity log shows the error.
- The Slack search looks back 2 days. The intake takes at most 20 items from Slack and Linear in one run.
- The component labels must have the form `comp-*`. The labels `pr-critical-bugfix`, `pr-bugfix`, `pr-performance` and `feature` are fixed in the code.
- The board cannot read a Slack thread itself. Only a summary run reads the one thread that is the source of its card.
- A PR that could not be read is tried again at the next search. A PR that was skipped for another reason is remembered and not suggested later.
