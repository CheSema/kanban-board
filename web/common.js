// Shared by the board page (board.js) and the card page (card.js): the state of the board, small DOM
// helpers, the help boxes, the calls to the server, and the parts of a card that both pages draw
// (references, summary, status block, badges). Plain DOM, no libraries.
"use strict";

const TOKEN = document.querySelector('meta[name="board-token"]').content;
const KINDS = ["fix", "feature", "crash", "review", "incident", "escalation", "security"];
const PRIORITIES = ["P0", "P1", "P2", "P3", "P4"];
// How well a review fits the user (judged by the refresher).
const FIT_TEXT = { must: "must review", best: "best fit", ok: "ok fit", no: "not for you" };
const POLL_MS = 2000;

let board = null;
let version = "";
// What reloads the page after an action. Each page sets it: board.js to load, card.js to loadCard.
let pageLoad = null;

// ---------- small helpers ----------

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

// What a session does now, from Claude Code's own list: the dot and a word after it.
// A session runs in the background: it goes on when its tab is closed.
const SESSION_STATE = { working: "works now", waits: "waits for you", idle: "idle: its last turn is finished" };
function sessionDot(s) {
  const title = SESSION_STATE[s.state] || (s.live ? "open now" : (s.expired ? "expired" : "does not run"));
  return h("span", { class: "dot" + (s.state ? " " + s.state : (s.live ? " live" : "")), title });
}
// Stop a background session. Nothing is lost: "Open" continues the conversation.
function closeSession(s) {
  if (s.state === "working" && !confirm("This session works now. Close it and stop its work?")) return;
  act("close", { session_id: s.id }).then(r => {
    if (r) toast(r.count ? "Session closed. Its conversation is kept: Open continues it." : "The session was closed already.");
  });
}
const CLOSE_HELP = "Close this session: it stops and frees its memory. The conversation is kept, and Open continues it.";
function sessionWord(s) {
  return s.state === "waits" ? h("span", { class: "sess-state waits" }, "waits for you")
    : s.state === "working" ? h("span", { class: "sess-state working" }, "working") : null;
}

function ago(iso) {
  if (!iso) return "";
  const s = (Date.now() - Date.parse(iso)) / 1000;
  if (s < 3600) return `${Math.max(1, Math.round(s / 60))} m`;
  if (s < 86400) return `${Math.round(s / 3600)} h`;
  return `${Math.round(s / 86400)} d`;
}

function toast(text) {
  const t = document.getElementById("toast");
  t.textContent = text;
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { t.hidden = true; }, 5000);
}

// ---------- help boxes: an element with data-help shows its text under it, sooner than a browser tooltip ----------

const HELP_DELAY_MS = 300;

function helpTarget(e) {
  return e.target instanceof Element ? e.target.closest("[data-help]") : null;
}

function hideHelp() {
  clearTimeout(hideHelp.timer);
  const box = document.getElementById("help");
  if (box) box.hidden = true;
  hideHelp.shown = null;
}

function showHelp(el) {
  const box = document.getElementById("help");
  if (!box || !el.isConnected || !el.dataset.help) return;
  box.textContent = el.dataset.help;
  box.hidden = false;
  const r = el.getBoundingClientRect(), b = box.getBoundingClientRect();
  const left = Math.max(8, Math.min(r.left, window.innerWidth - b.width - 8));
  const below = r.bottom + 6 + b.height <= window.innerHeight;
  box.style.left = `${left}px`;
  box.style.top = `${below ? r.bottom + 6 : Math.max(8, r.top - b.height - 6)}px`;
  hideHelp.shown = el;
}

document.addEventListener("mouseover", e => {
  const el = helpTarget(e);
  if (el === hideHelp.shown) return;
  hideHelp();
  if (el) hideHelp.timer = setTimeout(() => showHelp(el), HELP_DELAY_MS);
});
for (const name of ["mousedown", "keydown", "scroll"]) document.addEventListener(name, hideHelp, true);

function findCard(id) {
  for (const row of board.rows) for (const col of row.columns) for (const c of col.cards) if (c.id === id) return c;
  return null;
}

function rowOfKind(kind) { return kind === "review" ? "review" : "work"; }

function stagesOf(kind) {
  const row = board.rows.find(r => r.row === rowOfKind(kind));
  return row.columns.map(c => c.stage);
}

// ---------- server calls ----------

async function act(action, params, opts = {}) {
  document.body.classList.add("busy");
  try {
    return await sendAction(action, params, opts);
  } finally {
    document.body.classList.remove("busy");
  }
}

async function sendAction(action, params, opts) {
  const resp = await fetch("/api/action", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Board-Token": TOKEN },
    body: JSON.stringify({ action, ...params }),
  });
  const body = await resp.json().catch(() => ({}));
  if (resp.status === 409) {
    if (opts.keepDialog) {
      // Keep what the user typed; the next Save goes against the new version of the card.
      toast("The card changed meanwhile. Your edits are kept: press Save again to apply them.");
      await pageLoad(true);
      return null;
    }
    toast("Card changed by someone else; reloaded");
    await pageLoad();
    return null;
  }
  if (!resp.ok) {
    toast(`Error: ${body.error || resp.status}`);
    return null;
  }
  await pageLoad();
  return body;
}

function cardAct(card, action, params) {
  return act(action, { card: card.id, mtime_ns: card.mtime_ns, ...params });
}

async function moveCard(card, stage) {
  if (stage === card.stage) return;
  const params = { stage };
  if (stage === "blocked") {
    const by = prompt("Blocked by?", card.blocked_by || "");
    if (!by) return;
    params.blocked_by = by;
  }
  if (stage === "deferred") {
    const until = prompt("Deferred until (YYYY-MM-DD, empty for no date)?", card.deferred_until || "");
    if (until === null) return;
    const reason = prompt("Reason (optional)?", card.deferred_reason || "");
    if (reason === null) return;
    params.deferred_until = until || null;
    params.deferred_reason = reason || null;
  }
  await cardAct(card, "move", params);
}

function prClass(pr) {
  if (!pr) return "";
  if (pr.state === "MERGED") return "pr-merged";
  return { pass: "pr-pass", fail: "pr-fail", pending: "pr-pending" }[pr.checks] || "";
}

function isWebUrl(url) {
  try { return ["http:", "https:"].includes(new URL(url).protocol); } catch (e) { return false; }
}

// The repositories the user works with, from the server (the local config): the default repository
// and the short reference format of each, for example {"example-org/app-private": "private#{n}"}.
const GH_REF = /^https:\/\/github\.com\/([\w.-]+\/[\w.-]+)\/(pull|issues)\/(\d+)\/?$/;

function refs() {
  return (board && board.refs) || { default_repo: "", repos: {} };
}

// The short reference of PR or issue `n` of an "owner/name" repository: "#7", "private#7", "name#7".
function refLabel(repo, n) {
  const r = refs();
  return (r.repos[repo] || (repo === r.default_repo ? "#{n}" : `${repo.split("/")[1]}#{n}`)).replace("{n}", n);
}

// Short names that mean a repository in a text: its name, and the word before "#" in its format
// ("private" for "private#{n}").
function refAliases() {
  const out = {};
  for (const [repo, format] of Object.entries(refs().repos)) {
    out[repo.split("/")[1]] = repo;
    const m = format.match(/^([\w.-]+)#\{n\}$/);
    if (m) out[m[1]] = repo;
  }
  return out;
}

function linkLabel(url) {
  const m = url.match(GH_REF);
  if (!m) return new URL(url).hostname;
  const label = refLabel(m[1], m[3]);
  return m[2] === "pull" ? `PR ${label.replace(/^#/, "")}` : label;
}

const REFRESH_TEXT = { queued: "refresh queued", running: "refreshing…", waiting: "refresh waits: session active",
  limit: "refresh waits: daily limit", failed: "refresh failed", stopped: "refresh stopped" };

function refreshLine(card) {
  const r = card.refresh;
  if (!r || r.state === "ok") return null;
  const why = [r.reason, r.detail].filter(Boolean).join(" · ");
  return h("div", { class: `refresh ${r.state}`, title: why }, REFRESH_TEXT[r.state] || r.state, why ? ` (${why})` : "");
}

// Plain text with its http(s) URLs as links (text nodes only: never HTML from the data).
function linkified(text) {
  const parts = [];
  let last = 0;
  for (const m of text.matchAll(/https?:\/\/[^\s)\]>"']+/g)) {
    if (m.index > last) parts.push(text.slice(last, m.index));
    parts.push(isWebUrl(m[0])
      ? h("a", { href: m[0], target: "_blank", rel: "noopener noreferrer", onclick: e => e.stopPropagation() }, m[0])
      : m[0]);
    last = m.index + m[0].length;
  }
  if (last < text.length) parts.push(text.slice(last));
  return parts;
}

// Text with its references made short and clickable: a GitHub URL or a long reference such as
// "app-private#N" becomes its short form ("private#N"), any other URL its host name, a commit hash its
// first 7 characters. Long references waste the narrow card (user, 2026-12-15).
const REF_RE = /(https?:\/\/[^\s)\]>"']+)|(?:([\w.-]+)\/)?([\w.-]+)#(\d+)\b|#(\d{3,})\b|\b([0-9a-f]{8,40})\b/g;

function refLink(href, label, title) {
  return h("a", { href, target: "_blank", rel: "noopener noreferrer", title: title || href, onclick: e => e.stopPropagation() }, label);
}

function compactRefs(text, card) {
  const defaultRepo = refs().default_repo;
  const aliases = refAliases();
  // A bare "#N" is ambiguous when the user works in several repositories: a link of the card with
  // that number decides; the default repository wins a tie.
  const own = {};
  for (const u of card ? [card.source, ...card.links.map(l => l.url)] : []) {
    const m = u && u.match(GH_REF);
    if (m && !(m[3] in own && m[1] !== defaultRepo)) own[m[3]] = u;
  }
  const parts = [];
  let last = 0;
  const push = (m, node, cut = 0) => {
    if (m.index > last) parts.push(text.slice(last, m.index));
    parts.push(node);
    last = m.index + m[0].length - cut;
  };
  for (const m of text.matchAll(REF_RE)) {
    const [whole, url, owner, name, number, bare, hash] = m;
    if (url) {
      const clean = url.replace(/[.,;:!?]+$/, "");          // punctuation after a URL is not part of it
      if (!isWebUrl(clean)) continue;
      const gh = clean.match(GH_REF);
      push(m, refLink(clean, gh ? refLabel(gh[1], gh[3]) : new URL(clean).hostname), url.length - clean.length);
    } else if (name) {
      const repo = owner ? `${owner}/${name}` : aliases[name];
      if (!repo) continue;                                   // not a repository the user named: leave the text
      push(m, refLink(`https://github.com/${repo}/issues/${number}`, refLabel(repo, number), whole));
    } else if (bare) {
      if (m.index > 0 && /[\w#\/]/.test(text[m.index - 1])) continue;
      const target = own[bare] || (defaultRepo ? `https://github.com/${defaultRepo}/issues/${bare}` : null);
      if (!target) continue;                                 // no default repository: cannot tell where it points
      push(m, refLink(target, refLabel(target.match(GH_REF)[1], bare)));
    } else if (hash && /[a-f]/.test(hash) && /\d/.test(hash)) {
      push(m, h("span", { class: "hash", title: hash }, hash.slice(0, 7)));
    }
  }
  if (last < text.length) parts.push(text.slice(last));
  return parts;
}

// The labelled lines of a summary (the shape of the background runs): the label is set apart for the eye.
const SUMMARY_LABEL = /^(What|Done|Open|Size|Decide|Not read):\s*/;

function summaryNodes(text, card) {
  const out = [];
  text.split("\n").forEach((line, i) => {
    if (i) out.push("\n");
    const m = line.match(SUMMARY_LABEL);
    if (m) out.push(h("span", { class: "sum-label" }, m[1]), " ");
    out.push(...[compactRefs(m ? line.slice(m[0].length) : line, card)].flat(Infinity));
  });
  return out;
}

// Cards whose summary the user opened in full on the board: a redraw keeps it open.
const openSummaries = new Set();

function summaryBlock(card, full) {
  const text = card.summary;
  if (!text) return null;
  const clamp = !full && !openSummaries.has(card.id);
  const body = h("div", { class: "summary" + (card.summary_stale ? " stale" : "") + (clamp ? " clamp" : ""),
                          title: `summary ${ago(card.summary_updated)} ago by ${card.summary_by}` }, summaryNodes(text, card));
  if (full) return body;
  // The board card shows 4 lines; "more" opens the rest (hidden by fitSummaries when nothing is cut).
  const more = h("button", { type: "button", class: "more", onclick: e => {
    e.stopPropagation();
    if (openSummaries.has(card.id)) openSummaries.delete(card.id); else openSummaries.add(card.id);
    body.classList.toggle("clamp");
    more.textContent = openSummaries.has(card.id) ? "less" : "more";
  } }, clamp ? "more" : "less");
  return h("div", { class: "summary-box" }, body, more);
}

// The status block: fixed labels on the left, one short value each, colored by what it asks of the
// user (red: act, amber: wait, green: done). "Next" comes first.
// prRows false: without the rows about PRs (the track of each PR, CI, Review, Merge); the user turns
// them off for a column, and they are off in "done" by default.
const PR_ROWS = ["CI", "Review", "Merge"];

function statusBlock(card, withNext = true, skip = [], prRows = true) {
  const rows = [];
  const row = (label, cls, value) => rows.push(h("div", { class: "st-label" }, label), h("div", { class: `st-val ${cls}` }, value));
  if (withNext && card.next_step) row("Next", "st-next", h("span", { title: card.next_step }, compactRefs(card.next_step, card)));
  for (const r of (card.status || []).filter(r => !skip.includes(r.label) && (prRows || !(r.url || PR_ROWS.includes(r.label))))) {
    // A row with a url is the track of one PR: its label is the PR, its parts are the steps.
    const label = r.url ? refLink(r.url, r.label) : r.label;
    row(label, r.url ? "st-track" : "", r.parts.map(p => h("span", { class: `st-part ${p.tone || "lead"}`, title: p.title || null },
      p.pr ? h("b", {}, `${p.pr} `) : null,
      p.url ? refLink(p.url, p.text) : compactRefs(p.text, card))));   // a step with its own PR (sync, a backport) links to it
  }
  return rows.length ? h("div", { class: "status" }, rows) : null;
}

function sourceLink(card) {
  if (!card.source || !isWebUrl(card.source)) return null;
  return h("a", { class: "badge source", href: card.source, target: "_blank", rel: "noopener noreferrer",
                  onclick: e => e.stopPropagation(), title: card.source }, card.source_label);
}

// All links of a card in one row at the top: the source first, then the PRs and issues.
// Why a review card is on the board: the review search found it; nobody asked the user for it.
function suggestedBadge(card) {
  return card.origin === "suggested"
    ? h("span", { class: "badge", title: "found by the review search in your areas; not requested from you" }, "suggested") : null;
}

// The kind of the card, as one badge. A review of a security PR reads "security review": the
// marker is part of the kind badge, not a second label that looks like a kind.
function kindBadge(card) {
  return card.security && card.kind === "review"
    ? h("span", { class: "badge security", title: "kind review; its PR has a security label or is on a security card" },
        "security review")
    : h("span", { class: "badge" }, card.kind);
}

function pad2(n) { return String(n).padStart(2, "0"); }

function localStamp(iso) {
  const d = new Date(iso);
  if (!iso || isNaN(d)) return "?";
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

// ---------- card page ----------

// A card opens on its own page (card.html, card.js); Back returns to the board (user, 2026-12-14).
// The name of the browser tab that shows a card page (card.js sets it on its own tab).
function cardTabName(id) {
  return `card-${id}`;
}
