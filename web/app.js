// Web board: renders /api/board and sends actions to /api/action. Plain DOM, no libraries.
"use strict";

const TOKEN = document.querySelector('meta[name="board-token"]').content;
const KINDS = ["fix", "feature", "crash", "review", "incident", "escalation", "security"];
const PRIORITIES = ["P0", "P1", "P2", "P3", "P4"];
const ROW_TITLES = { work: "Work", review: "Reviews" };
// How well a review fits the user (judged by the refresher).
const FIT_TEXT = { must: "must review", best: "best fit", ok: "ok fit", no: "not for you" };
const POLL_MS = 2000;

let board = null;
let version = "";
// What reloads the page after an action: the board, or the card page (card.js sets it).
let pageLoad = fromPoll => load(fromPoll);
const expanded = new Set(JSON.parse(localStorage.getItem("board.expanded") || "[]"));
// Columns ("row/stage") whose cards hide their summary; the user chooses per column.
const noSummary = new Set(JSON.parse(localStorage.getItem("board.noSummary") || "[]"));
// Cards whose "Old sessions" list the user opened: a redraw keeps it open.
const openOldSessions = new Set();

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
    h("span", { class: "dot" + (s.live ? " live" : ""), title: s.live ? "open now" : (s.expired ? "expired" : "closed") }),
    h("span", { class: "role" }, s.role || s.title || s.id.slice(0, 8)),
    h("span", { class: "ago" }, s.expired ? "expired" : ago(s.last_activity)));
  if (!s.expired) {
    li.addEventListener("click", e => { e.stopPropagation(); act("open", { session_id: s.id }); });
    li.style.cursor = "pointer";
  }
  return li;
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

// What is left for the user on the card's open PRs: red when the user must act, muted when only
// waiting (CI running), green when nothing is left.
function leftLine(card) {
  const l = card.left;
  if (!l) return null;
  const cls = l.actionable.length ? "left todo" : (l.items.length ? "left wait" : "left done");
  return h("div", { class: cls, title: l.items.join("\n") || l.text }, l.items.length ? `Left: ${l.text}` : l.text);
}

function ciLine(card) {
  if (!card.ci) return null;
  return h("div", { class: `ci ${card.ci.state}${card.ci.verdict ? " " + card.ci.verdict : ""}` }, card.ci.text);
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

function fitSummaries() {
  for (const box of document.querySelectorAll(".summary-box")) {
    const body = box.firstChild;
    box.lastChild.hidden = body.classList.contains("clamp") && body.scrollHeight <= body.clientHeight + 1;
  }
}

// The status block: fixed labels on the left, one short value each, colored by what it asks of the
// user (red: act, amber: wait, green: done). "Next" comes first.
function statusBlock(card, withNext = true, skip = []) {
  const rows = [];
  const row = (label, cls, value) => rows.push(h("div", { class: "st-label" }, label), h("div", { class: `st-val ${cls}` }, value));
  if (withNext && card.next_step) row("Next", "st-next", h("span", { title: card.next_step }, compactRefs(card.next_step, card)));
  for (const r of (card.status || []).filter(r => !skip.includes(r.label))) {
    // A row with a url is the track of one PR: its label is the PR, its parts are the steps.
    const label = r.url ? refLink(r.url, r.label) : r.label;
    row(label, r.url ? "st-track" : "", r.parts.map(p => h("span", { class: `st-part ${p.tone || "lead"}`, title: p.title || null },
      p.pr ? h("b", {}, `${p.pr} `) : null,
      p.url ? refLink(p.url, p.text) : compactRefs(p.text, card))));   // a step with its own PR (sync, a backport) links to it
  }
  return rows.length ? h("div", { class: "status" }, rows) : null;
}

function openLinks(card) {
  const items = [];
  if (card.source && isWebUrl(card.source)) {
    items.push(h("li", {}, h("a", { href: card.source, target: "_blank", rel: "noopener noreferrer" },
      `source: ${card.source_label}`), h("small", {}, ` ${card.source}`)));
  }
  for (const l of card.links) {
    if (!isWebUrl(l.url)) { items.push(h("li", {}, l.url)); continue; }
    const pr = l.pr ? ` · ${l.pr.state.toLowerCase()} · checks ${l.pr.checks}${l.pr.review ? " · " + l.pr.review.toLowerCase() : ""}` : "";
    items.push(h("li", {}, h("a", { href: l.url, target: "_blank", rel: "noopener noreferrer", class: prClass(l.pr) },
      linkLabel(l.url)), h("small", {}, `${pr} ${l.url}`)));
  }
  return items.length ? h("ul", { class: "openlinks" }, items) : h("small", {}, "no links");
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

function cardEl(card, showSummary = true) {
  const el = h("div", { class: "card", draggable: "true", "data-id": card.id, onclick: e => openDetail(card.id, e),
                        onauxclick: middleClickOpens(card.id) },
    h("div", { class: "top" },
      h("span", { class: `badge ${card.priority}` }, card.priority),
      kindBadge(card),
      card.deadline ? h("span", { class: "badge" + (card.deadline_red ? " red" : ""), title: "deadline" }, `due ${card.deadline}`) : null,
      card.fit ? h("span", { class: `badge fit-${card.fit}`, title: card.fit_why || "" }, FIT_TEXT[card.fit]) : null,
      suggestedBadge(card)),
    cardLinks(card),
    card.sessions.length ? h("ul", { class: "sessions" }, card.sessions.map(s => sessionItem(s, card))) : null,
    card.old_sessions.length ? h("details", { class: "old", open: openOldSessions.has(card.id), onclick: e => e.stopPropagation(),
      ontoggle: e => { if (e.target.open) openOldSessions.add(card.id); else openOldSessions.delete(card.id); } },
      h("summary", {}, `Old sessions (${card.old_sessions.length})`),
      h("ul", { class: "sessions" }, card.old_sessions.map(s => sessionItem(s, card)))) : null,
    h("div", { class: "title" }, card.title),
    card.stage === "deferred" && card.deferred_until ? h("div", { class: "next" }, `until ${card.deferred_until}`) : null,
    statusBlock(card),
    showSummary ? summaryBlock(card, false) : null,
    relatedLinks(card),
    refreshLine(card),
    card.suggestion ? h("button", { class: "suggest", type: "button",
      onclick: e => { e.stopPropagation(); moveCard(card, card.suggestion.stage); } },
      `→ ${card.suggestion.stage} (${card.suggestion.reason})`) : null);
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
        h("span", { "data-help": col.count.includes("/") ? "Cards that match the filters / all cards in the column." : null }, col.count))),
    h("div", { class: "cards" }, col.cards.map(c => cardEl(c, !noSummary.has(key)))));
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

function renderRefresher() {
  const r = board.refresher;
  const el = document.getElementById("refresher");
  if (!r) { el.textContent = ""; return; }
  let text = summariesText(r);
  const i = board.intake;
  if (i && i.time) {
    const when = new Date(i.time).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
    text += ` · task search ${when}: ${i.created} new${i.errors.length ? " · " + i.errors.length + " errors" : ""}`;
  }
  el.textContent = text;
  el.classList.toggle("paused", !!r.paused);
  el.dataset.help = SUMMARIES_HELP + (i && i.errors.length ? "\nErrors of the last task search:\n" + i.errors.join("\n") : "");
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

function render() {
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
      h("span", { class: "dot" + (s.live ? " live" : "") }),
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
  const sel = h("select", { onchange: () => { const c = findCard(sel.value); sel.value = ""; if (c) onPick(c); } },
    h("option", { value: "" }, "Link to card…"),
    allCards().map(c => h("option", { value: c.id }, `${c.id} — ${c.title}`)));
  return sel;
}

// ---------- report ----------

// The work report of a period (default: this week from Monday), as Markdown to copy.
async function showReport(since, until) {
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
  const text = h("pre", { class: "report-text" }, data.markdown);
  d.replaceChildren(
    h("h2", {}, "Work report"),
    h("div", { class: "actions" }, "From ", from, " to ", to,
      h("button", { type: "button", onclick: () => showReport(from.value, to.value) }, "Show"),
      h("button", { type: "button", onclick: () => navigator.clipboard.writeText(data.markdown)
        .then(() => toast("Report copied"), e => toast(`Copy failed: ${e}`)) }, "Copy"),
      h("button", { type: "button", onclick: () => d.close() }, "Close")),
    text);
  if (!d.open) d.showModal();
}

// ---------- activity ----------

let activityShown = "";

function pad2(n) { return String(n).padStart(2, "0"); }

function localStamp(iso) {
  const d = new Date(iso);
  if (!iso || isNaN(d)) return "?";
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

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

// ---------- card page ----------

// A card opens on its own page (card.html, card.js); Back returns to the board (user, 2026-12-14).
// The name of the browser tab that shows a card page (card.js sets it on its own tab).
function cardTabName(id) {
  return `card-${id}`;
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
  return e => { if (e.button === 1) { e.preventDefault(); openDetail(id, e); } };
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

// The board page only: the card page loads this file for its helpers and starts itself (card.js).
if (document.getElementById("board")) {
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
}

function restoreFilters() {
  const q = new URLSearchParams(location.search);
  const kinds = (q.get("kind") || "").split(",");
  const prios = (q.get("priority") || "").split(",");
  for (const o of document.getElementById("f-kind").options) o.selected = kinds.includes(o.value);
  for (const o of document.getElementById("f-priority").options) o.selected = prios.includes(o.value);
  document.getElementById("f-text").value = q.get("q") || "";
}
