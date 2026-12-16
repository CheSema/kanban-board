// Talks to the local board server. Shared by the popup and the background worker.
"use strict";

const BOARD = "http://127.0.0.1:4747";
let boardToken = null;

// The card of a page address: {source, card, move, stages, can_create, my_move}.
async function cardFor(url) {
  const resp = await fetch(`${BOARD}/api/card-for?url=${encodeURIComponent(url)}`);
  if (!resp.ok) throw new Error(`the board answered ${resp.status}`);
  return resp.json();
}

// The board gives its action token in its own page; a restart of the board server makes a new one.
async function readToken() {
  const html = await (await fetch(`${BOARD}/`)).text();
  const m = html.match(/name="board-token" content="([^"]+)"/);
  if (!m) throw new Error("the board page has no token");
  return m[1];
}

// One action of the board (the same ones its web page sends). Returns the answer, or throws with the board's message.
async function boardAct(action, params) {
  for (const fresh of [false, true]) {
    if (!boardToken || fresh) boardToken = await readToken();
    const resp = await fetch(`${BOARD}/api/action`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Board-Token": boardToken },
      body: JSON.stringify({ action, ...params }),
    });
    if (resp.status === 403 && !fresh) continue;      // an old token: read it again once
    const body = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(body.error || `the board answered ${resp.status}`);
    return body;
  }
}
