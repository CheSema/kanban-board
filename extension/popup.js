// The popup: the card of the page in the active tab, with its actions; or "Create card"; or the "My move" list.
// Card text comes from GitHub and Slack: it goes into the page as text only, never as HTML.
"use strict";

const main = document.getElementById("main");
const note = document.getElementById("note");
const NOT_OFFERED = new Set(["blocked", "deferred"]);   // they need a reason or a date: set them on the card page

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined && v !== false) el.setAttribute(k, v);
  }
  for (const c of children.flat(Infinity)) if (c !== null && c !== undefined && c !== false) el.append(c);
  return el;
}

function say(text, error) {
  note.textContent = text || "";
  note.className = error ? "error" : "";
}

async function activeTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return tab;
}

// A board page: the tab that already shows it comes to the front; else a new tab.
async function openBoardPage(path) {
  const url = BOARD + path;
  try {
    const tabs = await chrome.tabs.query({ url: BOARD + "/*" });
    const tab = tabs.find(t => (t.url || "").split(/[?#]/)[0].replace(/\/$/, "") === url.replace(/\/$/, ""));
    if (!tab) throw new Error("no tab shows this page");
    await chrome.tabs.update(tab.id, { active: true });
    await chrome.windows.update(tab.windowId, { focused: true });
  } catch (e) {   // no such tab, or it closed in between
    await chrome.tabs.create({ url });
  }
  window.close();
}

// Runs one board action, says what happened, shows the card again.
async function run(text, action, params) {
  say("…");
  try {
    const r = await boardAct(action, params);
    say(text);
    await show();
    return r;
  } catch (e) {
    say(e.message, true);
    return null;
  }
}

function closeIfDone(result) {
  if (result) window.close();
}

// A link that opens in a new tab of the browser (the popup closes).
function pageLink(url, text, cls) {
  return h("a", { href: url, class: cls || null, title: url,
    onclick: e => { e.preventDefault(); chrome.tabs.create({ url }); } }, text);
}

function statusRows(data) {
  const card = data.card, rows = [];
  if (card.source && /^https?:/.test(card.source)) {
    rows.push(h("span", { class: "label" }, "Source"), h("span", {}, pageLink(card.source, card.source_label || card.source)));
  }
  if (card.next_step) rows.push(h("span", { class: "label" }, "Next"), h("span", { class: "next" }, card.next_step));
  for (const row of card.status || []) {
    // The row of a PR: its label opens the PR; a step with its own PR (the sync PR, a backport) opens that one.
    rows.push(h("span", { class: "label" }, row.url ? pageLink(row.url, row.label) : row.label),
      h("span", {}, row.parts.map((p, i) => {
        const text = [p.pr, p.text].filter(Boolean).join(" ");
        return [i ? " · " : "", p.url ? pageLink(p.url, text, p.tone || "") : h("span", { class: p.tone || "" }, text)];
      })));
  }
  // The "my move" badge says whose turn it is; the row says what to do when the next step does not.
  if (data.move && data.move !== card.next_step) rows.push(h("span", { class: "label" }, "My move"), h("span", { class: "todo" }, data.move));
  return h("div", { class: "rows" }, rows);
}

// The current sessions of the card: what each does now. The name opens the session in the terminal;
// "×" closes a session that runs in the background (it stops, and "Open" continues its conversation).
const SESSION_WORD = { working: "working", waits: "waits for you" };
function sessionRows(card) {
  const list = (card.sessions || []).filter(s => !s.expired);
  if (!list.length) return null;
  const close = s => {
    if (s.state === "working" && !confirm("This session works now. Close it and stop its work?")) return;
    run("Session closed: its conversation is kept", "close", { session_id: s.id });
  };
  return h("div", { class: "sessions" }, list.map(s => h("div", { class: "sess" },
    h("span", { class: "dot " + (s.state || (s.live ? "live" : "")),
                title: SESSION_WORD[s.state] || (s.state === "idle" ? "idle: its last turn is finished" : (s.live ? "open now" : "does not run")) }),
    // A button, so that the keyboard reaches it: it looks like a link.
    h("button", { type: "button", class: "open", title: "Open this session in the terminal",
                  onclick: () => run("Session opened", "open", { session_id: s.id }).then(closeIfDone) },
      s.role || s.title || s.id.slice(0, 8)),
    SESSION_WORD[s.state] ? h("span", { class: "state " + s.state }, SESSION_WORD[s.state]) : null,
    s.closable ? h("button", { class: "close", title: "Close this session: it stops and frees its memory. The conversation is kept.",
                               onclick: () => close(s) }, "×") : null)));
}

function cardView(data) {
  const card = data.card;
  const live = (card.sessions || []).find(s => !s.expired);
  const start = (text, empty) => run(text, "start", { card: card.id, mtime_ns: card.mtime_ns, empty }).then(closeIfDone);
  const stages = data.stages.filter(s => !NOT_OFFERED.has(s));
  const move = h("select", { title: "Move the card to another stage",
    onchange: e => run(`Moved to ${e.target.value}`, "move", { card: card.id, mtime_ns: card.mtime_ns, stage: e.target.value }) },
    stages.includes(card.stage) ? null : h("option", { selected: "" }, card.stage),
    stages.map(s => h("option", { selected: s === card.stage ? "" : null }, s)));
  const sug = card.suggestion;
  return [
    h("div", {},
      h("span", { class: "id", title: "Open the card page", onclick: () => openBoardPage(`/card/${card.id}`) }, card.id),
      h("span", { class: "badge" }, card.kind), h("span", { class: "badge" }, card.priority),
      h("span", { class: "badge" }, card.stage),
      data.move ? h("span", { class: "badge todo" }, "my move") : null),
    h("div", { class: "title" }, card.title),
    statusRows(data),
    sessionRows(card),
    h("div", { class: "buttons" },
      // A review you posted whose author answered: "Looked" says you saw it and have nothing to add now.
      card.look_again ? h("button", { class: "suggest", title: `You saw it: ${card.look_again}. The card stops asking until the author answers again or pushes.`,
        onclick: () => run("Marked as looked at", "looked", { card: card.id, mtime_ns: card.mtime_ns }) }, "Looked") : null,
      h("button", { onclick: () => openBoardPage(`/card/${card.id}`) }, "Open card"),
      h("button", { title: "Read the sources again and write a new summary",
        onclick: () => run("Refresh requested", "refresh", { card: card.id }) }, "Refresh"),
      // The session comes up in the terminal: the popup has nothing more to show, so it closes.
      live ? h("button", { title: live.title || "", onclick: () => run("Session opened", "open", { session_id: live.id }).then(closeIfDone) }, "Open session")
           : h("button", { title: card.first_prompt ? "A new session that starts the review at once" : "A new session for this card",
                           onclick: () => start("Session started", false) }, "New session"),
      // A review card: its new session starts with the review prompt. "Empty session" starts one that waits.
      !live && card.first_prompt ? h("button", { title: "A new session without the review prompt: it waits for your first prompt",
                                                 onclick: () => start("Empty session started", true) }, "Empty session") : null,
      move,
      sug ? h("button", { class: "suggest", title: sug.reason,
        onclick: () => run(`Moved to ${sug.stage}`, "move", { card: card.id, mtime_ns: card.mtime_ns, stage: sug.stage }) },
        `→ ${sug.stage}`) : null),
    card.summary ? h("details", {}, h("summary", {}, "Summary"), h("div", {}, card.summary)) : null,
    // Other cards that have this page (as a link, or older): the best match is shown above.
    data.others && data.others.length ? h("div", { class: "others" }, h("span", { class: "label" }, "Also on"),
      data.others.map(o => h("span", { class: "id", title: `${o.title} (${o.stage})`, onclick: () => openBoardPage(`/card/${o.id}`) }, o.id))) : null,
  ];
}

function createView(data) {
  return [
    h("div", { class: "title" }, "This page has no card."),
    h("div", { class: "buttons" },
      h("button", { onclick: async () => {
        const r = await run("Card created", "new", { source: data.source });
        if (r && r.exists) say(`Card ${r.card} has this source already`);
      } }, "Create card"),
      h("span", { class: "label" }, "The board reads the page and fills in the title, kind and priority.")),
  ];
}

function movesView(data) {
  if (!data.my_move.length) return [h("div", { class: "label" }, "No card for this page. Nothing waits for you.")];
  return [
    h("div", { class: "label" }, "No card for this page. My move:"),
    h("ul", { class: "moves" }, data.my_move.map(m =>
      h("li", { onclick: () => openBoardPage(`/card/${m.id}`) },
        h("span", { class: "id" }, m.id), h("span", { class: "badge" }, m.priority), " ", m.title,
        h("small", {}, m.action)))),
  ];
}

async function show() {
  let data;
  try {
    const tab = await activeTab();
    data = await cardFor((tab && tab.url) || "");
  } catch (e) {
    main.replaceChildren(h("div", { class: "title" }, "The board does not answer."),
      h("div", { class: "label" }, `Is its server running at ${BOARD}?`));
    return;
  }
  main.replaceChildren(...(data.card ? cardView(data) : data.can_create ? createView(data) : movesView(data)).filter(Boolean));
}

document.getElementById("board-link").addEventListener("click", e => { e.preventDefault(); openBoardPage("/"); });
show();
