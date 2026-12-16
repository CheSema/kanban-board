// The page of an iTerm2 workgroup member when the card has nothing for it (/card/<id>/none/<what>).
// It follows the card: when the card gets the page, the tab goes there. It also saves a link you paste.
"use strict";

const [, , CARD, , WHAT] = location.pathname.split("/");
const TOKEN = document.querySelector('meta[name="board-token"]').content;
const FOLLOW_MS = 5000;
const PR_LINK = /^https:\/\/github\.com\/[^/]+\/[^/]+\/pull\/\d+/;
const note = document.getElementById("note");

// Asks the board for the card's page of this member; goes there when it is no longer this page.
async function follow() {
  try {
    const resp = await fetch(`/api/card-pages?card=${encodeURIComponent(CARD)}`);
    if (!resp.ok) return;
    const page = (await resp.json()).pages[WHAT];
    if (page && !page.endsWith(`/card/${CARD}/none/${WHAT}`)) location.replace(page);
  } catch (e) { /* the board restarts: the next question comes in a moment */ }
}

document.getElementById("form").addEventListener("submit", async e => {
  e.preventDefault();
  const url = document.getElementById("link").value.trim();
  if (WHAT !== "source" && !PR_LINK.test(url)) {
    note.textContent = "This is not the link of a PR (https://github.com/<owner>/<repository>/pull/<number>).";
    return;
  }
  const action = WHAT === "source" ? "source" : "add-link";
  const resp = await fetch("/api/action", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Board-Token": TOKEN },
    body: JSON.stringify({ action, card: CARD, url }),
  });
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({}));
    note.textContent = body.error || `The board answered ${resp.status}.`;
    return;
  }
  note.textContent = "Saved.";
  await follow();
});

follow();
setInterval(follow, FOLLOW_MS);
