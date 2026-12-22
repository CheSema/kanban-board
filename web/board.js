// The board page: renders /api/board (columns, cards, My move, the status line), the report and the
// Activity log, and starts the page. It uses the helpers of common.js.
"use strict";

const ROW_TITLES = { work: "Work", review: "Reviews" };
const expanded = new Set(JSON.parse(localStorage.getItem("board.expanded") || "[]"));
// Columns ("row/stage") whose cards hide their summary; the user chooses per column.
const noSummary = new Set(JSON.parse(localStorage.getItem("board.noSummary") || "[]"));
// Columns whose cards hide their PR status rows (tracks, CI, Review, Merge); until the user chooses, the
// two "done" columns: a finished card needs no CI line.
const noStatus = new Set(JSON.parse(localStorage.getItem("board.noStatus") || '["work/done", "review/done"]'));
// Cards whose "Old sessions" list the user opened: a redraw keeps it open.
const openOldSessions = new Set();

function filterQuery() {
  const q = new URLSearchParams();
  const kinds = [...document.getElementById("f-kind").selectedOptions].map(o => o.value);
  const prios = [...document.getElementById("f-priority").selectedOptions].map(o => o.value);
  if (kinds.length) q.set("kind", kinds.join(","));
  if (prios.length) q.set("priority", prios.join(","));
  const text = document.getElementById("f-text").value.trim();
  if (text) q.set("q", text);
  return q.toString();
}

async function load(fromPoll = false) {
  const q = filterQuery();
  history.replaceState(null, "", q ? `?${q}` : location.pathname);
  const resp = await fetch(`/api/board${q ? "?" + q : ""}`);
  board = await resp.json();
  version = board.version;
  render();
}

async function poll() {
  try {
    const resp = await fetch("/api/version");
    const v = (await resp.json()).version;
    if (v !== version) {
      await load(true);
      if (document.getElementById("activity").open) await showActivity();
    }
  } catch (e) { /* server restarting: try again next tick */ }
  setTimeout(poll, POLL_MS);
}

// ---------- board ----------

function sessionItem(s, card) {
  const li = h("li", { class: s.dimmed ? "dimmed" : null, title: `${s.title}\n${s.cwd}\n${s.id}` },
    sessionDot(s),
    h("span", { class: "role" }, s.role || s.title || s.id.slice(0, 8)),
    sessionWord(s),
    s.closable ? h("button", { type: "button", class: "sess-close", "data-help": CLOSE_HELP,
                               onclick: e => { e.stopPropagation(); closeSession(s); } }, "×") : null,
    h("span", { class: "ago" }, s.expired ? "expired" : ago(s.last_activity)));
  if (!s.expired) {
    li.addEventListener("click", e => { e.stopPropagation(); act("open", { session_id: s.id }); });
    li.style.cursor = "pointer";
  }
  return li;
}

function fitSummaries() {
  for (const box of document.querySelectorAll(".summary-box")) {
    const body = box.firstChild;
    box.lastChild.hidden = body.classList.contains("clamp") && body.scrollHeight <= body.clientHeight + 1;
  }
}

function cardLink(l) {
  return isWebUrl(l.url)
    ? h("a", { href: l.url, target: "_blank", rel: "noopener noreferrer", class: prClass(l.pr), onclick: e => e.stopPropagation(),
               title: (l.sync_of ? `sync PR of ${linkLabel(l.sync_of)}\n` : "")
                 + (l.pr ? `${l.pr.label || l.pr.state} · checks: ${l.pr.checks}` : l.url) },
        l.sync_of ? `⇄ sync ${linkLabel(l.url).replace(/^PR /, "")}` : linkLabel(l.url))
    : h("span", { title: "not a web link" }, l.url);
}

// The backports of one PR as one small mark: how many are done, coloured by the worst state.
function backportsMark(states) {
  if (!states.length) return null;
  const done = states.filter(b => b.tone === "done").length;
  const tone = states.some(b => b.tone === "todo") ? "todo" : (done < states.length ? "wait" : "done");
  return h("span", { class: `bp-mark st-part ${tone}`, title: states.map(b => `${b.release}: ${b.text}`).join("\n") },
    `bp ${done}/${states.length}`);
}

// A PR family on a board card: the PR, then its backports, its sync PR and the backports of the sync PR.
function familyLinks(card, f) {
  const own = card.links.find(l => l.url.replace(/\/$/, "") === f.url) || { url: f.url, pr: f.pr };
  const out = [cardLink({ ...own, sync_of: null }), backportsMark(f.backports)];
  if (f.sync) {
    out.push(cardLink({ url: f.sync.url, pr: f.sync.pr, sync_of: f.url }), backportsMark(f.sync.backports));
  }
  return h("span", { class: "family" }, out);
}

// The top row: the source and the PRs that address it, each with its family.
function cardLinks(card) {
  const source = sourceLink(card);
  const families = (card.families || []).filter(f => f.url !== card.source).map(f => familyLinks(card, f));
  // A review card has no families: its PR links stay a plain list.
  const inFamily = new Set((card.families || []).map(f => f.url));
  const links = card.links.filter(l => l.url !== card.source && !l.related && !l.member && !inFamily.has(l.url.replace(/\/$/, "")))
    .map(cardLink);
  return source || families.length || links.length ? h("div", { class: "links" }, source, families, links) : null;
}

// Everything else the card links (issues, CI reports): a small row at the bottom.
function relatedLinks(card) {
  const links = card.links.filter(l => l.url !== card.source && l.related).map(cardLink);
  return links.length ? h("div", { class: "links related" }, h("span", { class: "rel-label" }, "Related"), links) : null;
}

// The quick moves of a board card, at the right of its top line (they show when the pointer is on the card):
// "→ <next stage>" takes the card one stage further, and the list takes it to any stage.
const NOT_NEXT = new Set(["blocked", "deferred", "taken"]);   // side stages, and the stage of a review someone else did
function nextStage(card) {
  const stages = stagesOf(card.kind).filter(s => !NOT_NEXT.has(s));
  const at = stages.indexOf(card.stage);
  return at >= 0 && at < stages.length - 1 ? stages[at + 1] : null;
}
function quickMove(card) {
  const side = card.stage === "blocked" || card.stage === "deferred";
  const next = nextStage(card);
  const list = h("select", { class: "quick-list", "data-help": "Move the card to any stage.",
    onclick: e => e.stopPropagation(),
    onchange: e => { const to = e.target.value; e.target.value = ""; e.target.blur(); if (to) moveCard(card, to); } },
    h("option", { value: "" }, "⋯"),
    stagesOf(card.kind).filter(s => s !== card.stage).map(s => h("option", { value: s }, s)));
  return h("span", { class: "quick" },
    side && card.resume_stage ? h("button", { type: "button", class: "small", "data-help": `Take the card back to ${card.resume_stage}.`,
      onclick: e => { e.stopPropagation(); cardAct(card, "resume", {}); } }, `↩ ${card.resume_stage}`) : null,
    !side && next ? h("button", { type: "button", class: "small", "data-help": `Move the card one stage further, to ${next}.`,
      onclick: e => { e.stopPropagation(); moveCard(card, next); } }, `→ ${next}`) : null,
    list);
}

// The board moved the card here by itself (a fact of GitHub): the card says why and offers the way back.
// After "undo" the board leaves the card where the user put it, until the facts change.
function autoMovedLine(card) {
  const m = card.auto_moved;
  if (!m) return null;
  return h("div", { class: "auto-moved", "data-help": "The board moved this card by itself, from what GitHub says. “undo” takes it back, and the board then leaves it there until the facts change." },
    `moved from ${m.from} by the board: ${m.reason} `,
    h("button", { type: "button", class: "small quiet", onclick: e => { e.stopPropagation(); moveCard(card, m.from); } }, "undo"));
}

function cardEl(card, showSummary = true, showStatus = true) {
  const el = h("div", { class: "card", draggable: "true", "data-id": card.id, onclick: e => openDetail(card.id, e),
                        onauxclick: middleClickOpens(card.id) },
    h("div", { class: "top" },
      h("span", { class: `badge ${card.priority}` }, card.priority),
      kindBadge(card),
      card.deadline ? h("span", { class: "badge" + (card.deadline_red ? " red" : ""), title: "deadline" }, `due ${card.deadline}`) : null,
      card.fit ? h("span", { class: `badge fit-${card.fit}`, title: card.fit_why || "" }, FIT_TEXT[card.fit]) : null,
      suggestedBadge(card),
      quickMove(card)),
    cardLinks(card),
    card.sessions.length ? h("ul", { class: "sessions" }, card.sessions.map(s => sessionItem(s, card))) : null,
    card.old_sessions.length ? h("details", { class: "old", open: openOldSessions.has(card.id), onclick: e => e.stopPropagation(),
      ontoggle: e => { if (e.target.open) openOldSessions.add(card.id); else openOldSessions.delete(card.id); } },
      h("summary", {}, `Old sessions (${card.old_sessions.length})`),
      h("ul", { class: "sessions" }, card.old_sessions.map(s => sessionItem(s, card)))) : null,
    h("div", { class: "title" }, card.title),
    card.stage === "deferred" && card.deferred_until ? h("div", { class: "next" }, `until ${card.deferred_until}`) : null,
    statusBlock(card, true, [], showStatus),
    // A posted review whose author answered: "Looked" says the user saw it and has nothing to add now.
    card.look_again ? h("button", { class: "looked", type: "button",
      "data-help": `You saw it: ${card.look_again}. The card stops asking until the author answers again or pushes.`,
      onclick: e => {
        e.stopPropagation();
        cardAct(card, "looked", {}).then(r => { if (r) toast(`${card.id}: marked as looked at; it waits for the next answer or push`); });
      } }, "Looked") : null,
    showSummary ? summaryBlock(card, false) : null,
    relatedLinks(card),
    refreshLine(card),
    autoMovedLine(card),
    card.suggestion ? h("button", { class: "suggest", type: "button",
      "data-help": card.suggestion.auto ? "The board made this move before and the card came back, so it only offers the move now."
                                        : "This move is your decision: the board does not make it by itself.",
      onclick: e => { e.stopPropagation(); moveCard(card, card.suggestion.stage); } },
      `→ ${card.suggestion.stage} (${card.suggestion.reason})`) : null);
  // A press on the quick controls must open the list or press the button, not start a drag of the card.
  const quick = el.querySelector(".quick");
  quick.addEventListener("mouseenter", () => { el.draggable = false; });
  quick.addEventListener("mouseleave", () => { el.draggable = true; });
  el.addEventListener("dragstart", e => {
    e.dataTransfer.setData("text/plain", card.id);
    e.dataTransfer.effectAllowed = "move";
  });
  return el;
}

function columnEl(row, col) {
  const side = col.stage === "blocked" || col.stage === "deferred";
  const key = `${row}/${col.stage}`;
  const collapsed = col.collapsed && !expanded.has(key);
  const empty = col.cards.length === 0;
  const total = Number(String(col.count).split("/").pop()) || col.cards.length;   // all cards of the column, also the filtered-out ones
  const el = h("div", { class: `column${side ? " side" : ""}${collapsed ? " collapsed" : ""}${empty ? " empty" : ""}`,
                        "data-stage": col.stage, "data-row": row },
    h("div", { class: "col-head", onclick: side ? () => {
        if (expanded.has(key)) expanded.delete(key); else expanded.add(key);
        localStorage.setItem("board.expanded", JSON.stringify([...expanded]));
        render();
      } : null },
      h("span", {}, col.stage),
      h("span", { class: "col-tools" },
        collapsed || empty ? null : h("button", { type: "button", class: "col-refresh",
            "data-help": `Write new summaries for the ${total} card${total === 1 ? "" : "s"} of this column now.`,
            onclick: async e => {
              e.stopPropagation();
              if (!confirm(`Refresh the summaries of the ${total} card${total === 1 ? "" : "s"} in “${col.stage}”?`)) return;
              const r = await act("refresh", { row, stage: col.stage });
              if (r) toast(`Refresh requested for ${r.count} card${r.count === 1 ? "" : "s"}; the runs start within 15 seconds`);
            } }, "↻"),
        collapsed ? null : h("label", { class: "sumtoggle", "data-help": "Show the summaries of the cards in this column.",
                                        onclick: e => e.stopPropagation() },
          h("input", { type: "checkbox", checked: !noSummary.has(key), onchange: e => {
            if (e.target.checked) noSummary.delete(key); else noSummary.add(key);
            localStorage.setItem("board.noSummary", JSON.stringify([...noSummary]));
            render();
          } }), "summary"),
        collapsed ? null : h("label", { class: "sumtoggle", "data-help": "Show the PR status of the cards in this column: the line of each PR, CI, Review, Merge.",
                                        onclick: e => e.stopPropagation() },
          h("input", { type: "checkbox", checked: !noStatus.has(key), onchange: e => {
            if (e.target.checked) noStatus.delete(key); else noStatus.add(key);
            localStorage.setItem("board.noStatus", JSON.stringify([...noStatus]));
            render();
          } }), "status"),
        h("span", { "data-help": col.count.includes("/") ? "Cards that match the filters / all cards in the column." : null }, col.count))),
    h("div", { class: "cards" }, col.cards.map(c => cardEl(c, !noSummary.has(key), !noStatus.has(key)))));
  el.addEventListener("dragover", e => { e.preventDefault(); el.classList.add("drop"); });
  el.addEventListener("dragleave", () => el.classList.remove("drop"));
  el.addEventListener("drop", e => {
    e.preventDefault();
    el.classList.remove("drop");
    const card = findCard(e.dataTransfer.getData("text/plain"));
    if (!card) return;
    if (rowOfKind(card.kind) !== row) { toast(`A ${card.kind} card cannot move to the ${ROW_TITLES[row]} row`); return; }
    moveCard(card, col.stage);
  });
  return el;
}

const SUMMARIES_HELP = "Background runs write the card summaries. “Waiting”: cards in the queue. “Today”: scheduled runs used of the daily limit. “Next”: the next scheduled pass. Pause them in the Activity log.";

function summariesText(r) {
  const next = r.next_pass ? new Date(r.next_pass).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" }) : "?";
  const running = Array.isArray(r.running) ? r.running : (r.running ? [r.running] : []);
  const state = running.length ? "running " + running.join(", ") : (r.paused ? "paused" : "idle");
  return `Summaries: ${state}${r.paused && running.length ? " (paused)" : ""} · ${r.queue} waiting · ${r.runs_today} of ${r.limit} today · next ${next}`;
}

// "Close detached": closes the background sessions of the cards that no iTerm2 tab shows and that do
// nothing now. Nothing is lost (the conversation stays, a working session is not touched), so it asks nothing.
function closeDetached() {
  const plural = n => `${n} session${n === 1 ? "" : "s"}`;
  act("close", { all: true, keep_tabs: true }).then(r => {
    if (!r) return;
    const kept = [r.kept ? `${r.kept} with an open tab` : null, r.working ? `${r.working} that work${r.working === 1 ? "s" : ""} now` : null]
      .filter(Boolean).join(", ");
    toast(`${plural(r.count)} closed` + (kept ? `; kept: ${kept}` : ""));
  });
}

// The background sessions of the cards, at the end of the status line, with "close detached". The link
// is quiet on purpose (user, 2026-12-22): it is a cleanup, not a main action. It shows only while
// there are such sessions.
function backgroundNodes() {
  const b = board.background;
  if (!b || !b.total) return [];
  return [` · ${b.total} session${b.total === 1 ? "" : "s"} in background${b.working ? `, ${b.working} working` : ""} `,
    h("button", { type: "button", class: "small quiet close-detached", onclick: closeDetached,
                  "data-help": "Close the detached sessions of your cards: the background sessions that no iTerm2 tab shows and that do nothing now. A session that you have open in a tab stays, and so does one that works. A closed session stops and frees its memory. Its conversation is kept, and “Open session” continues it." },
      "close detached")];
}

function renderRefresher() {
  const r = board.refresher;
  const el = document.getElementById("refresher");
  if (!r) { el.replaceChildren(...backgroundNodes()); el.classList.remove("paused"); delete el.dataset.help; return; }
  let text = summariesText(r);
  const i = board.intake;
  if (i && i.time) {
    const when = new Date(i.time).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
    text += ` · task search ${when}: ${i.created} new${i.errors.length ? " · " + i.errors.length + " errors" : ""}`;
  }
  const spend = board.spend;
  let cost = "";
  if (spend) {
    text += ` · this month $${spend.total.toFixed(2)}`;
    const part = (kind, name) => spend.by[kind] ? `${name} $${spend.by[kind].cost.toFixed(2)} (${spend.by[kind].runs} runs)` : null;
    const parts = [part("refresh", "summaries"), part("intake", "task search")].filter(Boolean);
    cost = `\nThis month the runs of the board cost $${spend.total.toFixed(2)}, as Claude reports it`
      + (parts.length ? `: ${parts.join(", ")}` : "") + "."
      + (spend.since ? ` Counted since ${localStamp(spend.since)}.` : "");
  }
  el.replaceChildren(text, ...backgroundNodes());
  el.classList.toggle("paused", !!r.paused);
  el.dataset.help = SUMMARIES_HELP + cost + (i && i.errors.length ? "\nErrors of the last task search:\n" + i.errors.join("\n") : "");
}

function renderMyMove() {
  // One list across all columns: what to advance now, by priority, with the reason (user, 2026-12-14).
  const moves = board.my_move || [];
  document.getElementById("my-move-count").textContent = `(${moves.length})`;
  document.getElementById("my-move").replaceChildren(...moves.map(m =>
    h("li", { onclick: e => openDetail(m.id, e), onauxclick: middleClickOpens(m.id), title: `${m.title}\n${m.kind} · ${m.stage} · weight ${m.weight}` },
      h("span", { class: `badge ${m.priority}` }, m.priority),
      h("span", { class: "badge" }, m.kind),
      h("span", { class: "mm-action" }, m.action),
      h("span", { class: "mm-title" }, m.title))));
}

// The card the user looks at: the highest card in the window, under the sticky header.
function viewAnchor() {
  const top = document.querySelector("header").getBoundingClientRect().bottom;
  let best = null;
  for (const el of document.querySelectorAll("#board .card[data-id]")) {
    const r = el.getBoundingClientRect();
    if (r.bottom <= top || r.top >= window.innerHeight || r.right <= 0 || r.left >= window.innerWidth) continue;
    if (!best || r.top < best.top) best = { id: el.dataset.id, top: r.top };
  }
  return best;
}

// After a redraw, put that card back where it was on the screen, also when the content above it
// (the My move list, the error bar) grew or shrank. Safari and WebKit do not do this by themselves.
function restoreView(anchor, pageY) {
  const el = anchor && document.querySelector(`#board .card[data-id="${CSS.escape(anchor.id)}"]`);
  if (el) window.scrollBy(0, el.getBoundingClientRect().top - anchor.top);
  else window.scrollTo(window.scrollX, pageY);
}

// A redraw rebuilds every card, and with it a list that the user has open (the "⋯" of a card, "Link to
// card…"): the open list would close and the choice would be lost. So a redraw waits while such a list
// has the focus, but not longer than RENDER_WAIT_MS: a list that only keeps the focus must not freeze the board.
const RENDER_WAIT_MS = 15000;
let renderWaits = null;
function listInUse() {
  const el = document.activeElement;
  return !!el && el.matches("#board select, #unlinked select");
}
document.addEventListener("focusout", () => setTimeout(() => {
  if (renderWaits !== null && !listInUse()) { clearTimeout(renderWaits); renderWaits = null; render(); }
}));

function render() {
  if (listInUse() && renderWaits === null) {
    renderWaits = setTimeout(() => { renderWaits = null; document.activeElement.blur(); render(); }, RENDER_WAIT_MS);
  }
  if (renderWaits !== null) return;
  // A redraw rebuilds the page: keep the view (see restoreView) and each row's horizontal scroll.
  const anchor = viewAnchor();
  const pageY = window.scrollY;
  const scrolled = {};
  for (const el of document.querySelectorAll("#board .columns")) scrolled[el.dataset.row] = el.scrollLeft;
  renderRefresher();
  renderMyMove();
  const errs = document.getElementById("errors");
  errs.replaceChildren(...board.errors.map(e => h("li", {}, e.card ? `${e.card}: ${e.message}` : e.message)));
  errs.hidden = board.errors.length === 0;
  document.getElementById("board").replaceChildren(...board.rows.map(r =>
    h("section", { class: "row" },
      h("div", { class: "row-title" }, ROW_TITLES[r.row]),
      h("div", { class: "columns", "data-row": r.row }, r.columns.map(c => columnEl(r.row, c))))));
  for (const el of document.querySelectorAll("#board .columns")) {
    if (scrolled[el.dataset.row] !== undefined) el.scrollLeft = scrolled[el.dataset.row];
  }
  fitSummaries();
  restoreView(anchor, pageY);
  document.getElementById("unlinked").replaceChildren(...board.unlinked.map(u => {
    const s = u.session;
    const sugg = u.suggested_card ? findCard(u.suggested_card) : null;
    return h("li", {},
      sessionDot(s),
      h("span", { class: "t" }, s.title || s.id.slice(0, 8)),
      h("span", { class: "muted" }, `${ago(s.last_activity)} · ${s.cwd}`),
      h("button", { type: "button", onclick: () => act("open", { session_id: s.id }) }, "Open"),
      sugg ? h("button", { type: "button", onclick: () => cardAct(sugg, "link", { session_id: s.id }) }, `Link to ${sugg.id}`) : null,
      cardPicker(card => cardAct(card, "link", { session_id: s.id })));
  }));
}

function allCards() {
  const out = [];
  for (const row of board.rows) for (const col of row.columns) out.push(...col.cards);
  return out;
}

function cardPicker(onPick) {
  const sel = h("select", { onchange: () => { const c = findCard(sel.value); sel.value = ""; sel.blur(); if (c) onPick(c); } },
    h("option", { value: "" }, "Link to card…"),
    allCards().map(c => h("option", { value: c.id }, `${c.id} — ${c.title}`)));
  return sel;
}

// ---------- report ----------

// The work report of a period (default: this week from Monday), as Markdown to copy.
function isoDay(d) {
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}

// The periods of the report: this week from Monday; the week before; both.
function reportPeriod(which) {
  const today = new Date();
  const monday = new Date(today.getFullYear(), today.getMonth(), today.getDate() - (today.getDay() + 6) % 7);
  const back = days => new Date(monday.getFullYear(), monday.getMonth(), monday.getDate() - days);
  if (which === "last") return [isoDay(back(7)), isoDay(back(1))];
  if (which === "two") return [isoDay(back(7)), isoDay(today)];
  return [isoDay(monday), isoDay(today)];
}

const escapeHtml = text => text.replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

// Slack reads "#" with 3 or 6 hex digits as a colour and puts a colour square next to it, so a
// reference such as #123456 gets one. A zero-width space after the "#" stops that; the text looks the same.
const SLACK_COLOUR_RE = /#(?=(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3})(?![0-9a-zA-Z]))/g;
const slackSafe = text => text.replace(SLACK_COLOUR_RE, "#\u200B");

// A backtick in the plain text of a paste makes Slack read the paste as markdown: it takes the plain
// text and drops the rich text, and with it every link (seen 2026-12-21: one code word was enough).
// So a word in backticks becomes rich-text code, and no backtick stays in either form of the copy.
const CODE_RE = /`([^`]+)`/g;
// The pieces of a text: plain runs and code words (the words in backticks), with no backtick left.
function slackPieces(text) {
  const pieces = [];
  let at = 0;
  for (const m of text.matchAll(CODE_RE)) {
    pieces.push({ text: text.slice(at, m.index).replace(/`/g, ""), code: false }, { text: m[1], code: true });
    at = m.index + m[0].length;
  }
  pieces.push({ text: text.slice(at).replace(/`/g, ""), code: false });
  return pieces.filter(p => p.text);
}
const slackPlain = text => slackSafe(slackPieces(text).map(p => p.text).join(""));
// The colour pattern is looked for in the whole text, as in the plain form: a reference inside a code
// word, and a "#" right before one, get the zero-width space too.
function slackRich(text) {
  const pieces = slackPieces(text);
  const marks = new Set([...pieces.map(p => p.text).join("").matchAll(SLACK_COLOUR_RE)].map(m => m.index));
  let at = 0, out = "";
  for (const p of pieces) {
    let safe = "";
    for (let i = 0; i < p.text.length; i++) safe += p.text[i] + (marks.has(at + i) ? "\u200B" : "");
    at += p.text.length;
    out += p.code ? `<code>${escapeHtml(safe)}</code>` : escapeHtml(safe);
  }
  return out;
}

// The report as rich text for a paste into Slack: the short references stay links.
function reportHtml(lines) {
  return lines.map(line => line.parts.map(p => isWebUrl(p.url) ? `<a href="${escapeHtml(p.url)}">${slackRich(p.text)}</a>`
    : slackRich(p.text)).join("")).join("<br>");
}

async function copyReport(lines) {
  try {
    await navigator.clipboard.write([new ClipboardItem({
      "text/html": new Blob([reportHtml(lines)], { type: "text/html" }),
      "text/plain": new Blob([lines.map(line => line.parts.map(p => slackPlain(p.text)).join("")).join("\n") + "\n"], { type: "text/plain" }),
    })]);
    toast("Report copied: paste it into the Slack thread, the links stay");
  } catch (e) { toast(`Copy failed: ${e}`); }
}

// The weekly update (one line per PR, with links), and the details per card on request.
async function showReport(since, until, details = false) {
  const d = document.getElementById("report");
  const q = new URLSearchParams();
  if (since) q.set("since", since);
  if (until) q.set("until", until);
  let data;
  try {
    const resp = await fetch(`/api/report?${q}`);
    data = await resp.json();
    if (!resp.ok) { toast(`Report: ${data.error}`); return; }
  } catch (e) { toast(`Report: ${e}`); return; }
  const from = h("input", { type: "date", value: data.since });
  const to = h("input", { type: "date", value: data.until });
  const period = (label, which, help) => h("button", { type: "button", "data-help": help,
    onclick: () => showReport(...reportPeriod(which), details) }, label);
  // The lines of this copy: the user takes out what does not belong in the update before the copy.
  let lines = data.compact.lines.slice();
  const compact = h("div", { class: "report-compact" });
  const size = h("span", { class: "rp-size" });
  const draw = () => {
    lines = lines.filter((line, i) => line.kind !== "label" || (lines[i + 1] && lines[i + 1].kind === "item"));
    compact.replaceChildren(...lines.map(line => h("div", { class: `rp-${line.kind}` },
      line.parts.map(p => isWebUrl(p.url) ? h("a", { href: p.url, target: "_blank", rel: "noopener noreferrer" }, p.text) : p.text),
      line.kind === "item" || line.kind === "reviews" ? h("button", { class: "rp-drop", type: "button",
        "data-help": "Take this line out of the copy. It comes back when you open the report again.",
        onclick: () => { lines = lines.filter(l => l !== line); draw(); } }, "×") : null)));
    size.textContent = `${lines.length} lines`;
  };
  draw();
  d.replaceChildren(
    h("h2", {}, "Week report"),
    h("div", { class: "actions" },
      period("This week", "this", "From Monday to today."),
      period("Last week", "last", "Monday to Sunday of the week before."),
      period("2 weeks", "two", "The week before and this week."),
      "From ", from, " to ", to,
      h("button", { type: "button", onclick: () => showReport(from.value, to.value, details) }, "Show")),
    details ? h("pre", { class: "report-text" }, data.markdown) : compact,
    h("div", { class: "actions" },
      details
        ? h("button", { type: "button", onclick: () => navigator.clipboard.writeText(data.markdown)
            .then(() => toast("Details copied"), e => toast(`Copy failed: ${e}`)) }, "Copy details")
        : h("button", { type: "button", class: "primary", "data-help": "Copy the report with its links. Paste it into the thread of the weekly reminder.",
            onclick: () => copyReport(lines) }, "Copy for Slack"),
      details ? null : size,
      h("button", { type: "button", "data-help": details ? "Back to the short form." : "One section per card: stage moves, PR events, the last note.",
        onclick: () => showReport(data.since, data.until, !details) }, details ? "Short form" : "Details"),
      h("button", { type: "button", onclick: () => d.close() }, "Close")));
  if (!d.open) d.showModal();
}

// ---------- activity ----------

let activityShown = "";

// The last refresh and intake runs. Rebuilt only when the list changed, so reading it is not disturbed.
async function showActivity() {
  const d = document.getElementById("activity");
  let entries;
  try {
    entries = (await (await fetch("/api/activity")).json()).activity;
  } catch (e) { toast(`Activity: ${e}`); return; }
  const r = (board && board.refresher) || {};
  const key = JSON.stringify([entries, r.paused, r.queue, r.running, r.runs_today]);
  if (d.open && key === activityShown) return;
  activityShown = key;
  const costs = entries.filter(e => e.what === "refresh" && Number(e.cost) > 0).map(e => Number(e.cost));
  const each = costs.length ? ` A run costs about $${(costs.reduce((a, b) => a + b, 0) / costs.length).toFixed(2)}.` : "";
  const control = (what, said) => act("summaries", { do: what }).then(ok => { if (ok) toast(said); });
  const controls = h("div", { class: "actions summary-controls" },
    r.paused
      ? h("button", { type: "button", "data-help": "Start the summary runs again. A scheduled pass that was missed runs now.",
                      onclick: () => control("resume", "The summaries start again within 15 seconds") }, "Resume summaries")
      : h("button", { type: "button", "data-help": "Stop the scheduled passes, the 30-minute pass of the PR cards and the queue. Runs under way finish. Reading PR states goes on.",
                      onclick: () => control("pause", "The summaries pause within 15 seconds; runs under way finish") }, "Pause summaries"),
    h("button", { type: "button", "data-help": "Drop the cards that wait for a summary run. The next scheduled pass fills the queue again.",
                  onclick: () => { if (confirm(`Drop the ${r.queue || 0} waiting summary runs?`)) control("clear", "The queue is cleared within 15 seconds"); } },
      "Clear queue"),
    h("button", { type: "button", "data-help": "Write a new summary for every card where something changed since its last summary. These runs do not count against the daily limit.",
                  onclick: () => {
                    const n = board.rows.reduce((sum, row) => sum + row.columns.reduce((s2, c) => s2 + (Number(String(c.count).split("/").pop()) || 0), 0), 0);
                    if (confirm(`Refresh the summaries of all ${n} cards?\nCards where nothing changed since their summary are skipped.${each}`))
                      act("refresh", { all: true }).then(ok => { if (ok) toast("Refresh of all cards requested; the runs start within 15 seconds"); });
                  } }, "Refresh all cards"),
    h("span", { class: "summary-state" }, r.limit ? summariesText(r) : ""));
  const what = e => {
    if (!e.card) return e.what;
    const onBoard = findCard(e.card);
    return h("span", {}, `${e.what} `, onBoard
      ? h("a", { href: `/card/${encodeURIComponent(e.card)}`, onauxclick: middleClickOpens(e.card), onclick: ev => {
          ev.preventDefault();
          if (!(ev.metaKey || ev.ctrlKey)) d.close();
          openDetail(e.card, ev);
        } }, e.card)
      : e.card);
  };
  const rows = entries.map(e => h("tr", { class: e.result === "ok" ? null : "act-bad" },
    h("td", { class: "nowrap" }, localStamp(e.time)),
    h("td", { class: "nowrap" }, what(e)),
    h("td", {}, e.result),
    h("td", { class: "nowrap" }, `$${Number(e.cost || 0).toFixed(2)}`),
    h("td", {}, e.reason ? h("small", {}, `${e.reason}: `) : null, linkified(e.detail || ""))));
  d.replaceChildren(
    h("h2", {}, "Activity log"),
    controls,
    h("p", {}, h("small", {}, "The last 20 summary and intake runs, newest first.")),
    entries.length
      ? h("table", {}, h("thead", {}, h("tr", {}, ["When", "What", "Result", "Cost", "Detail"].map(t => h("th", {}, t)))),
          h("tbody", {}, rows))
      : h("p", {}, "No runs yet."),
    h("div", { class: "actions" }, h("button", { type: "button", onclick: () => d.close() }, "Close")));
  if (!d.open) d.showModal();
}

// Opens the card page. Cmd-click (Ctrl-click outside the Mac) or a middle click opens it in its own
// tab; when that card's tab is already open, it is focused, not opened or reloaded again.
function openDetail(id, e) {
  const url = `/card/${encodeURIComponent(id)}`;
  if (!(e && (e.metaKey || e.ctrlKey || e.button === 1))) {
    location.href = url;
    return;
  }
  const tab = window.open("", cardTabName(id));   // the card's open tab, or a new empty one
  if (!tab) {
    toast("The browser blocked the new tab");
    return;
  }
  if (tab.location.href === "about:blank") tab.location.href = url;
  tab.focus();
}

function middleClickOpens(id) {
  return e => {
    if (e.button !== 1 || e.target.closest("button, select, input")) return;   // a control of the card is not the card
    e.preventDefault();
    openDetail(id, e);
  };
}

// A click on the backdrop, outside the dialog box, closes the dialog. A drag that starts inside
// (a text selection) and ends outside does not.
function closeOnOutsideClick(d, close) {
  const outside = e => {
    const r = d.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  };
  let downOutside = false;
  d.addEventListener("mousedown", e => { downOutside = e.target === d && outside(e); });
  d.addEventListener("click", e => {
    if (downOutside && e.target === d && outside(e)) close();
    downOutside = false;
  });
}

// ---------- new card ----------

// A new card from one answer: the address of its source (a GitHub issue, a PR or a Slack thread), and the
// board fills in the rest; or a title, for a card without a source. The card page opens for revising.
async function newCard() {
  const answer = prompt("New card: paste the source (a GitHub issue, a PR or a Slack thread).\nOr type a title for a card without a source.");
  if (!answer || !answer.trim()) return;
  const text = answer.trim();
  const r = await act("new", /^https?:\/\/\S+$/.test(text) ? { source: text } : { title: text });
  if (!r) return;
  if (r.exists) toast(`A card has this source already: ${r.card}`);
  openDetail(r.card);
}

// ---------- start ----------

pageLoad = load;
window.name = "";   // a tab keeps its name: this tab may have shown a card page before
// The kind filter is built from KINDS, the one list of kinds on the page.
document.getElementById("f-kind").replaceChildren(...KINDS.map(k => h("option", { value: k }, k)));
for (const id of ["f-kind", "f-priority"]) document.getElementById(id).addEventListener("change", load);
document.getElementById("f-text").addEventListener("input", () => { clearTimeout(load.timer); load.timer = setTimeout(load, 250); });
document.getElementById("f-clear").addEventListener("click", () => { history.replaceState(null, "", location.pathname); restoreFilters(); load(); });
document.getElementById("new-card").addEventListener("click", newCard);
document.getElementById("check-new").addEventListener("click", () =>
  act("intake", {}).then(r => { if (r) toast("Looking for new tasks and suggested reviews; new cards appear in New within a minute"); }));
document.getElementById("activity-open").addEventListener("click", () => { activityShown = ""; showActivity(); });
document.getElementById("report-open").addEventListener("click", () => showReport());
closeOnOutsideClick(document.getElementById("report"), () => document.getElementById("report").close());
document.getElementById("read-prs").addEventListener("click", () =>
  act("prs", {}).then(r => { if (r) toast("Reading every open PR and issue from GitHub; the board updates in about 15 seconds"); }));
closeOnOutsideClick(document.getElementById("activity"), () => document.getElementById("activity").close());
restoreFilters();
load().then(poll);

function restoreFilters() {
  const q = new URLSearchParams(location.search);
  const kinds = (q.get("kind") || "").split(",");
  const prios = (q.get("priority") || "").split(",");
  for (const o of document.getElementById("f-kind").options) o.selected = kinds.includes(o.value);
  for (const o of document.getElementById("f-priority").options) o.selected = prios.includes(o.value);
  document.getElementById("f-text").value = q.get("q") || "";
}
