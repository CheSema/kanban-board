# Sessions, the hook and iTerm2

## Intent

A card links the Claude Code sessions of its task, and a click opens the right session in iTerm2.
A session knows its card without manual records: one hook keeps the links, the names and the open-session records current.
The row above the chat in iTerm2 shows the pages of the card: the card, its source, its PR, the changed files, the CI.

## How it works

### The hook

`board hook` is one Claude Code hook for three events: `SessionStart`, `SessionEnd` and `UserPromptSubmit` (`kanban/hook.py`).
`install/merge_settings.py` adds it to `~/.claude/settings.json` next to the hooks that are there already.

- The hook never breaks a session. It writes its errors to `hook.log` and exits with 0.
- The one exit that blocks is `/task` with a card that does not exist.
- The hook ignores the background runs (`KANBAN_REFRESH=1`).

### Records of open sessions

At `SessionStart` the hook writes `live/<session-id>.json`: the session ID, the folder, the iTerm2 session ID, the process ID of Claude and the start time (`kanban/live.py`).
At `SessionEnd` it removes the record. When the reason is `/clear`, it marks the record, and the next start of the same process takes it over.
Only the process that wrote a record removes it: a session that is resumed in a new tab starts before its old process has ended.

A record is live only while its process runs and the file `~/.claude/sessions/<pid>.json` of Claude Code still names the session.
A record that fails this check is stale. The board reports stale records in its error bar and does not guess them away.
`board forget-stale` removes the records whose process is gone.
The board also reads the session files of Claude Code for every running process. So it knows sessions that started before the hook was installed.

### The session index

`kanban/sessions.py` reads the session files of Claude Code, `~/.claude/projects/<folder>/<session-id>.jsonl`.
For each session it gives the title that Claude Code made, the name (from `/rename`, `-n` or the hook), the folder, the PR links and the time of the last activity.
It reads only the bytes that were added since the last read.

### Linking a session

- `board start <card>` and "New session" make a session ID, link it to the card and open a tab.
- In a session that is open already, the user types `/task <card-id>`. The hook sees the prompt and the session ID, and links the session. Then the prompt reaches Claude, which reads the card (`install/task.md`).
- `/task` adds a link. It does not remove links to other cards. The views unlink.
- The views list the recent sessions that no card links, and offer a card when a PR of the session is on that card.

A link stores the session ID, the title of the session at link time, a role, a `current` flag and the time of the link.
The role says what the session does on the card. By default it is the title of the session, or the title of the card for a new session. The user can change it.
A session that is not current shows under "Old sessions" and keeps its link.

After `/clear` the tab stays on its task. Claude Code keeps the process and gives it a new session ID.
The hook finds the previous session from the live record of the same process, never from a guess.
The new session gets every card link of the previous session, with its role. The previous session goes to "Old sessions".

A linked session whose file Claude Code removed shows as "expired" with its stored title. It has no "Open" action.

### Opening and starting sessions

`kanban/launcher.py` uses the iTerm2 command line tool `~/.config/iterm2/it2`.

A session runs in the background (`claude --bg`), and a tab only attaches to it (`claude attach`). The session goes on when its tab closes. See "Background sessions" below.

- Open a session that is in the background and whose tab is open: `it2 session focus` brings the tab to the front.
- Open a session that is in the background and has no open tab: a new tab attaches to it.
- Open a session that does not run: a new tab continues it in the background, then attaches to it.
- Open a session that runs in a plain tab (the user started it by hand): `it2 session focus`. The board never starts a second process on a session that runs.
- Start a session: a new tab starts a background session in the `dir` of the card, links it to the card, then attaches to it.

A tab runs an interactive login `zsh` with `board attach`, so Claude gets the same environment as a tab that the user opens by hand.
The tab opens in the iTerm2 window with the most tabs, or in a new window when none is open.
Between the click and the moment when Claude writes its session file, the session does not look live. A marker file closes this window for 30 seconds, so a second click starts no second process.

### Background sessions

The user: "I want to keep them doing if I close tab." Claude Code has this function, so the board uses it and needs no `tmux`.

- `kanban/background.py` reads Claude Code's list of sessions with `claude agents --json --all`. It also starts a session (`claude --bg -n <name>`) and continues one (`claude --bg --resume <id>`).
- `kanban/attach.py` is the command `board attach`, which a tab of the board runs. It starts or continues the session, writes down which tab it is, starts the helper that fills the workgroup members, and then becomes `claude attach <id>`.
- Claude Code chooses the ID of a background session. So the tab links a new session to its card after the start, and the board does not know the ID before.
- A new session starts before its card links it, so the session start has no card to brief. The first prompt of a linked session that never got a brief brings it.
- A background session does not run in a tab, so its hook has no `ITERM_SESSION_ID`. `Tabs` (`cache/session-tabs/<session id>`) holds the tab that last attached. The hook and "Open session" read it. When iTerm2 answers "No such session", the tab is closed and the record goes away.
- `it2` finds a workgroup member only in the tab that it runs in, and it reads that tab from `TERM_SESSION_ID`. The board sets this variable for every call, so the call works from the hook of a background session.
- The card shows what each session does: `working`, `waits for you`, or idle. A current session that waits for the user makes the card the user's move ("Answer the session"), unless the card is finished or put aside.
- The board reads the session list at most once in 5 seconds, with a time limit of 10 seconds. Readers at the same time share one read. A failure shows in the error bar of the board, and the board works on without the states. "Open session" and "Close detached" need the list: they fail with the reason when it cannot be read.
- A stopped background session stays in the list. `claude attach` starts it again by itself (measured 2026-12-18), so "Open session" attaches to it and does not use `--resume`.
- The new session can show in the list a moment after `claude --bg` returns: `start` looks up to 10 times. A session that its card cannot link is stopped, and the error names it. Without this it would run on with no card.
- "New session" is refused for 10 seconds after it opened a tab for the same card: a double click must not start two sessions.
- "Close" stops a background session (`claude stop`) and closes its tab. The conversation stays, and "Open session" continues it. The button is on the session line of the board card and of the card page; `board close <session>` does the same. The board closes only a session that a card links.
- "close detached", a quiet link at the end of the status line, stops the detached sessions of the cards: the background sessions that no iTerm2 tab shows and that do nothing now (`board close --no-tab`). A session that the user has open in a tab stays, with its tab. A session that works now stays too: the user closes a tab to let the session go on. The board asks iTerm2 for each tab before it stops anything; when iTerm2 does not answer, it closes nothing. The link shows only while cards have background sessions. `board close --all` closes every background session of the cards; the page does not offer it. It asks first and says how many sessions work now. A session that no card links, and a session in a plain tab, stay.
- The tab command is `board attach ...; board detached`. When `claude attach` ends (the session stopped, or the user detached), `board detached` takes the tab off the record. So "Open session" never focuses a tab that shows only a shell.

### The first prompt of a review session

The user starts every review with the same requests: collect the context, check the motivation and the design, explain with schemas, review the code, discuss the findings as drafts. A short first prompt ("lets review this pr") needed these as follow-up prompts.

- A new session of a review card starts with this text as its first prompt (`kanban/firstprompt.py`). The session works at once, and the tab shows the result when the user looks at it.
- The text is `review-prompt.md` in the board home. Without the file the default `kanban/review_prompt.md` is used.
- `{pr}` in the text is the source link of the card. Nothing else of the card goes into the text: the title, the body and the summary can hold text from GitHub.
- A card without a pull request as its source gets no first prompt, and no work card gets one. "Open session" on an existing session adds nothing.
- An own text without `{pr}`, or one that starts with `-`, is an error in the tab. The board does not fall back to the default.
- `claude --bg <prompt>` adds what it reads from a pipe to the prompt. So the board gives Claude no input.

### Session names and tab names

A linked session is named `<card-id>: <role>`, for example `inc1001-example: investigate` (`kanban/naming.py`).
With an empty role the name uses the title of the card.
A session on several cards takes the card that it was linked to first; current links come before old links.

- The hook sets the session name through `sessionTitle` when a session starts, resumes or forks.
- It sets the name again at the next prompt after the name changed: after `/task`, a new role, a new link or `/clear`.
- The hook remembers the last name that it set (`cache/session-names/`). So a name that the user sets with `/rename` stays until the link or the role changes.
- The hook names the iTerm2 tab with `it2 session set-name` at every session start and when the name changes.

A tab that the board opens belongs to a workgroup, and iTerm2 names it "Chat" after the command starts. A title that the command prints does not stay, so the hook uses the iTerm2 API.

### The card brief and the reminder

A session that a card links gets a brief of its card from the hook as context (`kanban/brief.py`):
at every start (new, resumed, after `/clear` or a compaction) and after `/task`.

- The brief has only fields that the board checks: the card ID, kind, priority, stage and file.
- The title, the body and the summary can hold text from GitHub and Slack. The session reads them with `board show`, as tool output.
- The brief says how to keep the card current with `board summary`, `board move`, `board wait`, `board set` and `board source`.

When the card was not updated for 45 minutes, a prompt in that session adds one reminder line. A session gets at most one reminder in 45 minutes.

### The workgroup members and their pages

The row above the chat in iTerm2 is the "Claude Code" workgroup of the tab. Each browser member shows the URL in its own session variable.

| Member | Variable | Page |
|---|---|---|
| Terminal | none | A shell in the folder of the session. |
| Card | `user.cardURL` | The card page of the board. |
| Source | `user.sourceURL` | The source of the card. |
| PR | `user.prURL` | The first open PR that is not a sync PR, else the newest PR. |
| Files | `user.filesURL` | The `/files` page of that PR. |
| CI | `user.ciURL` | The CI report of the last commit of that PR: `<report page>?PR=<N>&sha=latest&name_0=PR`. The report page comes from `ci_reports`. Without a report page: the `/checks` page of the PR. |
| Board | none | The whole board, a fixed page. |
| Browser | `user.browserURL` | The older general member: the source, else the PR, else the card page. |

A review card holds its PR as the source, so PR, Files and CI use that PR.
Its Source member shows the issue that the card links, else the same PR.

`card_pages` in `kanban/pages.py` gives the pages. The hook sets them with `it2 session set-var`:

- At a session start, a detached helper sets the pages (see below).
- After `/task`, the hook sends every page.
- At every prompt of a linked session, the hook compares the pages with the pages that it sent last (`cache/session-pages/<session id>`). It sends only the pages that changed.

So a PR or a source that the card gets during the session reaches its tabs at the next prompt.
A tab that the user moved by hand is not moved back.
A session with no record, for example after `/clear`, gets all pages at its next prompt.
A member that the workgroup does not have is skipped.
A page call that fails, or that gets no answer in 5 seconds, is not recorded as sent, so the next prompt sends it again. After a call without an answer the hook does not try the other members in that pass.

### The "nothing to show" page

A member with nothing to show gets the page `/card/<id>/none/<source|pr|files|ci>` of the board. It does not get the page of another member.
The page says what is missing, for example "This card has no PR yet.", and links the card.

- Every 5 seconds the page asks the board for the pages of the card (`GET /api/card-pages?card=<id>`). When the card has the real page, the tab goes there. The tab does not wait for the next prompt.
- The page has one field. The user pastes the link of the source (Source) or of the PR (PR, Files, CI).
- The page saves the link on the card with the actions `source` and `add-link`, and goes there. `add-link` adds one link, takes the issue or PR of a pasted sub-page, and adds nothing two times.
- On the PR, Files and CI pages a link that is not a PR is refused.
- The next prompt of the session then sends the same address, and the member loads it one more time.

### Why the pages are sent in several passes

iTerm2 (3.7.10) puts a new tab into its workgroup a moment after Claude starts. Then it makes the members one after the other. It gives no sign when all are ready.
A page that is set before its member is ready is lost: the member keeps the address in its variable but loads `about:blank`.
iTerm2 does not load the same address a second time.

So the hook works in this way:

1. A session start sets no page itself. It starts a detached helper, `board tab-setup <iTerm2 session> <session>`.
2. The helper asks "is the tab in its workgroup?" every 0.25 seconds, for about 30 seconds. It asks with a variable that no member shows (`user.boardProbe`), never with a page variable.
3. When the tab is in its workgroup, the helper sends the pages at once, and again 2, 5 and 10 seconds later (`PASS_AT = (0, 2, 5, 10)`).
4. Each pass spells the pages the other way: the same address with or without an empty fragment (`#`). iTerm2 loads an address whose text is different, so a later pass repairs a page that an earlier pass lost. A member that shows its page already gets only another fragment. An address with its own fragment is sent as it is.
5. The helper sets the tab name after the first pass and after the last pass, because the workgroup names the tab "Chat" while it makes its members.

The record of a tab keeps the last spelling (`form`). A prompt compares the pages, not the spelling.
When the helper gives up on a tab that is in no workgroup, it writes a line to `hook.log` and records it, so the prompts of that session do not try again.

### `/task` as the repair

When a tab of the upper bar is blank, the user types `/task <card-id>` in that session.
The hook sends every page again, in the other spelling, so iTerm2 loads it.
When the tab is not in its workgroup yet, `/task` starts the helper.

### The Terminal member

The Terminal member is a plain terminal right after the chat. It has no browser profile and no URL, so it uses the default profile.
Its command is the shell of the user (`$SHELL -il`). iTerm2 starts a member in the folder of the session.
The hook sets nothing on it.

### `install/iterm_workgroup.py`

The script changes the "Claude Code" workgroup in the settings of iTerm2:

- It adds Terminal right after the chat.
- It adds Card, Source, PR, Files, CI and Board. Each is a copy of the browser member that is there already, with its own name and URL.
- It removes the built-in members Diff and Code Review.
- It keeps a member that is there already (by its name) as it is, and keeps all other members.

The script refuses while iTerm2 runs, unless `--live` is given. With `--live`, new tabs use the change at once.
It saves the old value in the cache folder of the board. Running it two times changes nothing.
`--file in --out out` only transforms a JSON file, for tests and a dry run.

## Decisions

- 2026-12-14: A session is linked with `/task <card-id>` through a `UserPromptSubmit` hook. Reason: the link must not depend on the model knowing its own session ID.
- 2026-12-14: After `/clear` the tab stays on the same task (user). The new session gets the links, and the cleared session goes to "Old sessions" (user). The user uses `/clear` often.
- 2026-12-14: The hook records the iTerm2 session ID of a session, because the session file of Claude Code (`~/.claude/sessions/<pid>.json`) does not have it.
- 2026-12-14: Open sessions have explicit records. A record that a crashed session left is reported, never guessed away.
- 2026-12-14: A click must never start a second process on a session that is open.
- 2026-12-14: Nothing is linked without an action of the user. The list of unlinked sessions only suggests a card.
- 2026-12-14: The board hook is added next to the existing hooks, and the existing hooks keep working. The user applies the change to `~/.claude/settings.json`; `install/merge_settings.py` prepares it and writes a backup.
- 2026-12-15: The card brief comes from the hook and has only checked fields. Reason: the title, the body and the summary can hold text from GitHub and Slack, and that text must not become part of the instructions. The launcher no longer adds a system prompt of its own.
- 2026-12-15: A reminder after 45 minutes without a card update, at most one in 45 minutes for each session.
- 2026-12-15: The hook names the tab through the iTerm2 API, because the workgroup names the tab "Chat" over a title that the command prints.
- 2026-12-15: Five browser members with their own URL variables, and Board. The built-in Diff and Code Review members were removed: they do not work for sessions that start in the main checkout, and Files shows the diff of the PR (user).
- 2026-12-15: A detached helper finishes the tab setup, because iTerm2 puts a tab into its workgroup a moment after Claude starts.
- 2026-12-15: The CI member shows the CI report of the last commit of the PR, from `ci_reports` of the configuration.
- 2026-12-16: A member with nothing to show gets a page that says so, not the page of another member. The user: the bar "does not handle card source and other tabs well". Before, Source showed the PR, and PR, Files and CI showed the card page.
- 2026-12-16: The hook compares the pages at every prompt and sends only the pages that changed.
- 2026-12-16: The cause of blank members was found with the debug log and the browser history of iTerm2. The pages that the helper set in the first second in the workgroup came up blank. Pages that were set later loaded. So the session start sets no page, and the helper asks with a probe variable.
- 2026-12-16: First repair: the helper waited a fixed 4 seconds for the members, then sent the pages. Blank members came back, so a second pass 6 seconds later sent every page again in another spelling. The quick passes replaced both fixed waits.
- 2026-12-16: The "nothing to show" page follows the card and takes a pasted link. The user: "better handle cases when there is no Source or PR or CI".
- 2026-12-16: The helper asks every 0.25 seconds, not every second. Measured before the change: about 1 second from the click to the session start, about 3 seconds until the tab is in its workgroup, 0.5 seconds for the six pages.
- 2026-12-16: Quick passes (`PASS_AT`). The user: "why this is not instant?" The fixed waits made the pages come about 9 seconds after the click. A later pass in another spelling repairs a lost page, so an early pass is no longer a risk. Expected: pages about 4 to 6 seconds after the click.
- 2026-12-17: The Terminal member. The user: "add on the upper iterm2 panel the tab with the terminal itself".
- 2026-12-18: Sessions run in the background of Claude Code, not in `tmux`. The user: "use Claude Code background sessions, not tmux". Tested: a task went on after its tab was closed, a tab that runs `claude attach` joins the workgroup, and `claude --bg --resume` keeps the session ID. With `tmux` the tab would run `tmux`, not `claude`, and the hook would keep the ID of the first tab.
- 2026-12-18: The tab starts the session, not the board server. Measured: a background session gets the environment of Claude Code's background service, which is the environment of the command that started the service. The server runs under `launchd` with a small environment; a tab runs a login shell.
- 2026-12-18: "Close" and "Close sessions". The user: "we would need the buttons like close session if it runs in bg, also button close all sessions". "Close" does not remove the session from Claude Code's list (`claude rm`), because `rm` can delete the worktree of a session.
- 2026-12-18: A member that is written to the settings while iTerm2 runs does not show until iTerm2 starts again. Seen with the Terminal member: it was in the settings for a day, and no tab had it, also not a tab that was opened after the change.
- 2026-12-18: The first prompt of a review session. The user: "when opening a session for a review such a prompt is injected as the first". The text comes from the first prompts of the user's own review sessions.
- 2026-12-22: A review of the session code by three reviewers. Fixed after it: a focus keeps no start claim; the id of a session must have the canonical form before it goes into the tab command; `it2` that does not answer is an error and not "the tab is gone"; "close all" fails when the session list cannot be read; a tab that does not close does not keep the other sessions running.
- 2026-12-22: "close detached" is the only close-many action on the page. The user: "close without a tab -- we need only this". It stays a quiet link at the end of the status line. The user: "it is good, that it was in the status line almost invisible".

## Limits

- Not verified by eye: that a member which shows its page does not load it again when only the fragment changes. If it does, a visible member flickers up to three times, and the passes go back to two.
- iTerm2 has no signal for "the members are ready". The passes are a repair, not a proof.
- The part of iTerm2 stays slow: about 3 seconds until the tab is in its workgroup, and a hidden member loads its page only at its first click.
- With `--live`, iTerm2 does not use the change until it starts again, and it can write its own copy of the settings back when it quits. Then run the script again, with iTerm2 closed.
- The script needs one browser member in the workgroup whose URL is a variable. It copies that member.
- The address of the board in the member pages is fixed: `http://127.0.0.1:4747`. Another port of `board serve` does not change it.
- The board cannot bring a session to the front when the session runs in a terminal without an iTerm2 session ID.
- The environment of a background session is the one of Claude Code's background service. When another program starts the service first, the sessions get that environment. A session keeps the `TERM_SESSION_ID` of the tab that started the service, so an `it2 --peer-name` call from inside a session can address the wrong tab.
- Not tested: a session after a restart of the Mac, and two tabs attached to one session.
- `it2` answers with the same exit status for a closed tab and for another failure of the question. The board reads both as "the tab is closed" and opens a new tab.
- "Waits for you" is Claude Code's state `blocked`. A new session without a first prompt has it too.
- Every new session of a review card costs one review turn, also when the user wanted an empty session.
- The first prompt can run before the card links the session. Then the card brief comes with the second prompt.
- All sessions run on the Mac. Sessions on other hosts are not in scope.
