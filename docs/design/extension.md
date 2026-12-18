# The Chrome extension

## Intent

The user does actions on the board from the browser tab that the user looks at, without a change to the board page.
The extension shows the card of the page, and it talks only to the local board.

## How it works

### Parts

`extension/` is a Manifest V3 extension without a content script.

| File | Role |
|---|---|
| `manifest.json` | Permissions: `tabs` (the address of the active tab) and the host `http://127.0.0.1:4747/*`. The `key` fixes the ID of the extension. |
| `board.js` | The calls to the board: the card of a page, the token, one action. The popup and the background worker share it. |
| `background.js` | The background worker: the badge. |
| `popup.html`, `popup.js`, `popup.css` | The popup. |

Install: open `chrome://extensions`, turn on "Developer mode", choose "Load unpacked", and select the folder `extension`.

### The card lookup and its ranking

`GET /api/card-for?url=<page address>` answers `{source, card, move, others, stages, can_create, my_move}` (`App.card_for` in `kanban/app.py`).

- `source` is the issue or PR of the page. Sub-pages such as `/files` and comment anchors are removed.
- `card` is the card view of the best card that has the page.
- `move` is the user's move on that card.
- `others` are the other cards that have the page: ID, title, stage.
- `stages` are the stages of the card's row.
- `can_create` says that the board can make a card from the page: a GitHub issue, a PR, or a link of a Slack thread (`.../archives/...`).
- `my_move` is the first 8 rows of "My move".

When several cards have the page, the board ranks them:

1. A card that has the page as its source.
2. A card that has the page as a link.
3. A card where the page is a sync PR or a backport that the board found for one of its PRs.
4. In each group: an open card before a `done` card.
5. Then the card that changed last.

The address of a card page of the board, `/card/<id>`, gives that card.

### The badge

The background worker sets the badge of a tab when the tab loads or becomes active.

- A dot: the page has a card.
- A red dot: the next move on that card is the user's.
- No badge: the page has no card, or the board does not answer.

### The popup

For a page with a card the popup shows:

- The card ID, the kind, the priority, the stage, and "my move" when the move is the user's.
- The title, the source as a link, the next step, the status rows of the card (the tracks, "Blocked", "Waiting"), and the user's move when it is not the next step.
- In a track, the label opens the PR, and a step with its own PR (the sync PR, a backport) opens that PR. The links open in a new tab.
- "Looked", on a review that says "look again": the user saw the answers; the card waits for the next answer or push (see `prs.md`).
- "Open card": the card page. A tab that shows it already comes to the front.
- "Refresh": a new summary run.
- The current sessions of the card, one line each: what the session does (`working`, `waits for you`), its role, and "×" for a session in the background. The role opens the session in the terminal; "×" closes it (see "Background sessions" in `iterm.md`).
- "Open session", or "New session" when the card has no session to open. A review card that starts its new session with the review prompt also has "Empty session", which starts a session that waits for the user.
- A list of stages that moves the card, and the suggested stage when the board has one.
- The summary, folded.
- "Also on": the other cards that have the page.

For a page without a card that the board can make a card from, the popup shows "Create card". The board reads the page and fills in the title, the kind and the priority.
For any other page the popup shows the "My move" list.

The popup uses the same actions as the web page (`POST /api/action`): `refresh`, `move`, `new {source}`, `open`, `start`, `close`.
`blocked` and `deferred` are not in the list of stages: they need a reason or a date, which the card page asks for.

### Security

- The extension has no content script. No code of the extension runs inside GitHub or Slack pages.
- It sends the address of the active tab to the local board only.
- It reads the action token from the board page. After a 403 it reads the token again one time, because the token changes when the server starts again.
- The server accepts a POST with the origin `chrome-extension://<id>` only for the IDs in `extension_ids` of `config.json`. The default is the ID that the `key` in `extension/manifest.json` gives. The token is still necessary.
- Another extension, or a web page, gets 403.
- The popup puts card text into its page as text, never as HTML. The text comes from GitHub and Slack.

## Decisions

- 2026-12-16: A toolbar popup. Reason: it works on every page, and no code runs inside GitHub or Slack pages.
- 2026-12-16: Rejected: a panel that is put into GitHub pages. It breaks when GitHub changes its page, and it needs a content script with access to the page.
- 2026-12-16: Rejected: a bookmarklet. It has no badge, and the security policy of a page can block it.
- 2026-12-16: The server accepts actions only from the extension IDs of the local configuration, and the token is still necessary.
- 2026-12-16: `blocked` and `deferred` are not in the stage list of the popup.
- 2026-12-16: Several cards for one page are ranked. The user: "source wins in search". Before, the last card that the board read won.
- 2026-12-17: The lookup also finds a card from the page of a sync PR or a backport of one of its PRs. Such a match ranks after a source and after a typed link.
- 2026-12-18: The popup shows the sessions with their states, closes a background session, and has "Empty session". The user: "chrome extension also need this", after the card page got them.

## Limits

- The address of the board is fixed in the extension: `http://127.0.0.1:4747`.
- The extension is not in a store. Chrome loads it unpacked, with "Developer mode" on.
- When the board does not answer, a tab has no badge, and the popup says that the board does not answer.
