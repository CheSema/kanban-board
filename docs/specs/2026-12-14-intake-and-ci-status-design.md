# Intake of new tasks and a readable CI status — design addendum

Date: 2026-12-14. Status: approved by the user. Extends the board and card-summaries designs.

## Decided by the user

- A daily search for tasks assigned to the user: **GitHub issues**, **GitHub review requests**, **Slack**, **Linear**.
- Found tasks go **straight to the board**, into a **new stage "new"** (a column at the start of each row).
- First run: only items **changed in the last 30 days**; older open items are marked as seen and stay off the board.
- A readable CI status on cards: **running** (no outcome yet); **failed**, split into **unrelated** (known issue) and **related**; **all green**, ready for review or merge.

## Intake

- Runs inside the board server: daily at **08:30 local** (a missed run happens once at the next loop), and on demand (`board intake`, a web button). One intake at a time.
- **GitHub** (no agent): `gh search issues --assignee=@me --state=open` and `gh search prs --review-requested=@me --state=open`, with `--owner=<owner>` when the config names an owner.
- **Slack and Linear** (one locked-down agent run per intake): `claude -p` with `dontAsk`, no settings, `--strict-mcp-config` with only the Slack and Linear servers, an empty working directory, and only read tools (Slack search and read thread; Linear list and get issue). No Bash, no Read, no board commands. It replies with a JSON list `[{url, title, why}]`. The server accepts at most 20 items, only `https://*.slack.com/` and `https://linear.app/` URLs, titles cut to 120 characters. If the run fails, GitHub intake still happens and the failure is shown.
- **No duplicates**: an item whose URL is already a card's source or link is skipped. Every URL that ever became a card is remembered in `cache/intake.json`, so a deleted card does not come back. Items skipped by the first-run cutoff are remembered too.
- **Card**: stage `new` (both rows); `source` = the item; kind: from the repository table of the config (for example an escalations tracker → `escalation`, an incidents tracker → `incident`); an issue of a repository marked `security` whose title matches the config's security title pattern or that has a security label → `security`; a review request → `review`, else `fix`; priority `P0` for security, else `P2` (the user's scale); title from the item; body: `New from <source>: <why>`. The card ID is readable: `<repo-short>-<number>` for GitHub (`ch-`, `priv-`, `esc-`, `inc-`), the Linear key for Linear, a slug for Slack. The refresher writes the summary at its next pass.

## Stage "new"

First stage of both rows: work `new, backlog, …`, review `new, to-review, …`. Shown like the other columns; empty → narrow.

## CI status

- Per card, from its PR links' cached checks (no agent): `running` (some check pending), `failed` (some check failed), `green` (all passed). Counts are shown ("14 of 52 checks running"). Green + approved → "ready to merge", else "ready for review".
- A failure verdict, `related` or `unrelated` with a short note, is set with `board ci <card> related|unrelated|clear "<note>"` by a session or the refresher (the refresher only when the PR makes it clear, for example the CI bot names a known flaky test; it cannot see master history). The verdict stores the head commits of the failing PRs (`ci_head`); a new push drops it. Without a verdict: "failed: not checked yet".

## Left to the builder

The JSON shape of the gh queries, the intake prompt text, the card-ID collision rule, the exact labels and colors.
