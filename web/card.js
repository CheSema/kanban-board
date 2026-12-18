"use strict";
// The card page: one card on a full page, at /card/<id> (user, 2026-12-14).
// It uses the helpers of common.js (h, act, cardAct, findCard, moveCard, summaryBlock, ...).
// Each section saves on its own; a poll does not rebuild the page while a section is being edited.

const CARD_ID = decodeURIComponent(location.pathname.slice("/card/".length));
window.name = cardTabName(CARD_ID);   // opening this card again from the board focuses this tab
let cardMtime = null;
let editing = 0;
let shown = "";   // what the page shows: redraw only when this card or its My move entry changed

pageLoad = loadCard;

const latestMtime = () => (findCard(CARD_ID) || {}).mtime_ns;
const button = (text, onclick, attrs = {}) => h("button", { type: "button", onclick, ...attrs }, text);

function setFields(fields) {
  return act("set", { card: CARD_ID, mtime_ns: latestMtime(), fields }, { keepDialog: true });
}

async function loadCard(fromPoll = false) {
  board = await (await fetch("/api/board")).json();
  version = board.version;
  const card = findCard(CARD_ID);
  if (fromPoll && editing > 0) {
    if (!card || card.mtime_ns !== cardMtime) document.getElementById("cp-changed").hidden = false;
    return;
  }
  if (!card) return renderMissing();
  const key = JSON.stringify([card, (board.my_move || []).find(m => m.id === card.id) || null]);
  if (fromPoll && key === shown) return;   // another card changed: nothing to redraw here
  shown = key;
  const y = window.scrollY;
  renderCard(card);
  window.scrollTo(window.scrollX, y);      // the user stays where they read
}

async function pollCard() {
  try {
    const v = (await (await fetch("/api/version")).json()).version;
    if (v !== version) await loadCard(true);
  } catch (e) { /* server restarting: try again next tick */ }
  setTimeout(pollCard, POLL_MS);
}

function backLink() {
  // Back to the board where the user left it, when they came from it; else the board's start.
  return h("a", { href: "/", onclick: e => {
    if (document.referrer.startsWith(`${location.origin}/`) && !document.referrer.includes("/card/")) {
      e.preventDefault();
      history.back();
    }
  } }, "← Board");
}

function renderMissing() {
  document.title = `${CARD_ID} · Board`;
  document.getElementById("card-page").replaceChildren(
    h("div", { class: "cp-nav" }, backLink(), h("span", { class: "cp-id" }, CARD_ID)),
    h("p", {}, "This card is not on the board: it is done for more than 14 days, archived or removed. ",
      h("code", {}, `board show ${CARD_ID}`), " still prints an archived card."));
}

// ---------- small Markdown: headings, lists with checkboxes, `code`, links; text nodes only ----------

function inline(text) {
  return text.split("`").map((part, i) => i % 2 ? h("code", {}, part) : linkified(part));
}

function markdown(text) {
  const out = [];
  let list = null;
  for (const raw of text.split("\n")) {
    const line = raw.replace(/\s+$/, "");
    const item = line.match(/^\s*[-*] (\[([ xX])\] )?(.*)$/);
    if (item) {
      if (!list) { list = h("ul", { class: "md-list" }); out.push(list); }
      list.append(h("li", { class: item[1] ? "md-task" : null },
        item[1] ? h("input", { type: "checkbox", disabled: true, checked: item[2] !== " " }) : null, inline(item[3])));
      continue;
    }
    list = null;
    const head = line.match(/^(#{1,4}) (.*)$/);
    if (head) out.push(h(`h${Math.min(6, head[1].length + 2)}`, {}, inline(head[2])));
    else if (!line.trim()) out.push(h("div", { class: "md-gap" }));
    else out.push(h("p", {}, inline(line)));
  }
  return out;
}

// ---------- editing helpers ----------

// A section with a title; "Edit" swaps the view for an editor with Save and Cancel.
// makeEditor() returns { el, save }; save() resolves to a truthy value when the change was stored.
function section(title, view, makeEditor, extra = null, cls = "") {
  const content = h("div", { class: "cp-content" }, view);
  const edit = makeEditor ? button("Edit", null, { class: "small" }) : null;
  const sec = h("section", { class: `cp-sec ${cls}`.trim() }, h("h2", {}, h("span", {}, title), h("span", {}, extra, edit)), content);
  if (edit) {
    edit.addEventListener("click", () => {
      const ed = makeEditor();
      editing++;
      edit.hidden = true;
      const close = () => { editing = Math.max(0, editing - 1); edit.hidden = false; content.replaceChildren(view); };
      content.replaceChildren(ed.el, h("div", { class: "actions" },
        button("Save", async () => { if (await ed.save()) editing = 0; }),   // a stored change rebuilds the page
        button("Cancel", close)));
      (ed.el.querySelector("textarea, input") || ed.el).focus();
    });
  }
  return sec;
}

// A value shown as text; a click turns it into a text field. Enter or leaving the field saves, Escape cancels.
function inlineText(value, placeholder, save) {
  const view = h("span", { class: "cp-val", title: "Click to change" }, value || h("small", {}, placeholder));
  view.addEventListener("click", () => {
    const input = h("input", { type: "text", value: value || "" });
    let closed = false;
    const finish = async store => {
      if (closed) return;
      closed = true;
      if (store && input.value.trim() !== (value || "") && await save(input.value.trim())) return;
      editing = Math.max(0, editing - 1);
      input.replaceWith(view);
    };
    input.addEventListener("keydown", e => {
      if (e.key === "Enter") finish(true);
      if (e.key === "Escape") finish(false);
    });
    input.addEventListener("blur", () => finish(true));
    editing++;
    view.replaceWith(input);
    input.focus();
  });
  return view;
}

function select(values, current, onchange) {
  const el = h("select", { onchange: () => onchange(el.value) },
    values.map(v => h("option", { value: v, selected: v === current }, v)));
  return el;
}

// ---------- sections ----------

function headerBlock(card, move) {
  const session = card.sessions.find(s => !s.expired);
  const stageMove = select(["Move to…", ...stagesOf(card.kind).filter(s => s !== card.stage)], "Move to…",
    v => { if (v !== "Move to…") moveCard(card, v); });
  return h("div", { class: "cp-head" },
    h("div", { class: "cp-nav" }, backLink(), h("span", { class: "cp-id" }, card.id)),
    h("h1", {}, card.title),
    h("div", { class: "top" },
      sourceLink(card),
      h("span", { class: `badge ${card.priority}` }, card.priority),
      kindBadge(card),
      h("span", { class: "badge" }, card.stage),
      card.fit ? h("span", { class: `badge fit-${card.fit}` }, FIT_TEXT[card.fit]) : null,
      suggestedBadge(card),
      card.deadline ? h("span", { class: "badge" + (card.deadline_red ? " red" : "") }, `due ${card.deadline}`) : null,
      card.approved ? h("span", { class: "badge ok" }, "approved") : null),
    statusBlock(card, false, ["Waiting", "Blocked"]),   // the next step, a wait and a block are in the box below
    moveBox(card, move),
    h("div", { class: "actions" },
      // A posted review whose author answered: "Looked" says the user saw it and has nothing to add now.
      card.look_again ? button("Looked", () => cardAct(card, "looked", {})
        .then(r => { if (r) toast("Marked as looked at: the card waits for the next answer or push"); }),
        { class: "primary", "data-help": `You saw it: ${card.look_again}. The card stops asking until the author answers again or pushes.` }) : null,
      session ? button("Open session", () => act("open", { session_id: session.id })) : null,
      newSessionButtons(card),
      button("Refresh", () => act("refresh", { card: card.id }).then(r => { if (r) toast("Refresh requested"); })),
      stageMove,
      card.stage === "blocked" || card.stage === "deferred"
        ? button(`Resume (${card.resume_stage})`, () => cardAct(card, "resume", {})) : null,
      card.stage === "done" ? button("Archive", async () => {
        const outcome = prompt("Outcome for archive.md (what was done, PRs, what was cleaned up):");
        if (outcome && await act("archive", { card: card.id, outcome })) location.href = "/";
      }) : null));
}

// What to do now: the move from "My move" (or what the card waits for), and the next step, the first
// line of the body, which is edited here. The next step shows separately only when it is not the move.
function moveBox(card, move) {
  const lines = card.body.split("\n");
  const step = card.next_step;
  const title = move ? "Your move" : card.waiting ? `Waiting ${card.waiting.days} d` : card.blocked_by ? "Blocked" : "Next step";
  const main = move ? move.action : card.waiting ? card.waiting.for : card.blocked_by ? `by ${card.blocked_by}` : step;
  const view = h("div", {},
    h("div", { class: "cp-move-text" }, main ? inline(main) : h("small", {}, "no next step")),
    main !== step && step ? h("div", { class: "cp-step" }, h("span", { class: "cp-label" }, "Next step"), inline(step)) : null);
  return section(title, view, () => {
    const input = h("input", { type: "text", value: lines[0] || "", class: "wide",
      placeholder: "next step: one command, what you do next" });
    return { el: input, save: () => setFields({ body: [input.value.trim(), ...lines.slice(1)].join("\n") }) };
  }, null, move ? "cp-move" : "cp-move wait");
}

function summarySection(card) {
  const view = card.summary
    ? h("div", {}, summaryBlock(card, true), h("small", {}, `${ago(card.summary_updated)} ago by ${card.summary_by}`))
    : h("small", {}, "no summary yet");
  return section("Summary", h("div", {}, view, refreshLine(card),
    card.fit_why ? h("p", {}, h("small", {}, `Fit: ${card.fit_why}`)) : null));
}

function linksSection(card) {
  const rows = [];
  const row = (url, what, pr, cls) => h("tr", { class: cls || null },
    h("td", {}, cls === "sync" ? "⇄ " : null, isWebUrl(url)
      ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer", class: prClass(pr) }, linkLabel(url)) : url),
    h("td", {}, what),
    h("td", {}, pr ? (pr.label || pr.state.toLowerCase()) : ""),
    h("td", { class: prClass(pr) }, pr ? pr.checks : ""),
    h("td", {}, pr && pr.review ? pr.review.toLowerCase().replace(/_/g, " ") : ""));
  if (card.source) rows.push(row(card.source, "source", null));
  // The backports of one PR, one line per release, one level under that PR.
  const backportRows = (states, level) => states.map(b => h("tr", { class: `fam lvl${level}` },
    h("td", {}, "↳ ", h("a", { href: b.url, target: "_blank", rel: "noopener noreferrer" }, linkLabel(b.url))),
    h("td", {}, `backport to ${b.release}`),
    h("td", { class: `st-part ${b.tone}`, colspan: "3" }, b.text)));
  // A PR family: the PR; under it its backports and its sync PR; under the sync PR its backports.
  const inFamily = new Set();
  for (const f of card.families || []) {
    inFamily.add(f.url);
    rows.push(row(f.url, "PR", f.pr), ...backportRows(f.backports, 1));
    if (f.sync) {
      rows.push(h("tr", { class: "fam lvl1" },
        h("td", {}, "⇄ ", h("a", { href: f.sync.url, target: "_blank", rel: "noopener noreferrer", class: prClass(f.sync.pr) },
          linkLabel(f.sync.url))),
        h("td", {}, "sync PR"),
        h("td", {}, f.sync.pr.label || f.sync.pr.state.toLowerCase()),
        h("td", { class: prClass(f.sync.pr) }, f.sync.pr.checks),
        h("td", {}, f.sync.pr.review ? f.sync.pr.review.toLowerCase().replace(/_/g, " ") : "")),
        ...backportRows(f.sync.backports, 2));
    }
  }
  // What is left: PR links outside a family (a review card's), then everything else the card links.
  for (const l of card.links.filter(l => !l.related && !l.member && !inFamily.has(l.url.replace(/\/$/, "")))) rows.push(row(l.url, "PR", l.pr));
  for (const l of card.links.filter(l => l.related)) rows.push(row(l.url, "related", l.pr));
  const view = h("div", {},
    rows.length ? h("table", { class: "cp-table" },
      h("thead", {}, h("tr", {}, ["Link", "Role", "State", "Checks", "Review"].map(t => h("th", {}, t)))),
      h("tbody", {}, rows)) : h("small", {}, "no links"));
  return section("PRs and issues", view, () => {
    const source = h("input", { type: "text", class: "wide", value: card.source || "",
      placeholder: "issue, incident, escalation or Slack thread URL" });
    const links = h("textarea", {}, card.links.map(l => l.url).join("\n"));
    return {
      el: h("div", {}, h("label", {}, "Source"), source, h("label", {}, "Links, one per line"), links),
      save: async () => {
        const newLinks = links.value.split("\n").map(s => s.trim()).filter(Boolean);
        let done = true;
        if (JSON.stringify(newLinks) !== JSON.stringify(card.links.map(l => l.url))) done = await setFields({ links: newLinks });
        if (done && source.value.trim() !== (card.source || "")) {
          done = await act("source", { card: CARD_ID, mtime_ns: latestMtime(), url: source.value.trim() || null },
                           { keepDialog: true });
        }
        return done;
      },
    };
  });
}

function bodySection(card) {
  // The first line is the next step, shown above; the body view starts after it.
  const rest = card.body.split("\n").slice(1).join("\n").replace(/^\n+/, "");
  return section("Body", h("div", { class: "cp-md" }, rest.trim() ? markdown(rest) : h("small", {}, "empty")), () => {
    const ta = h("textarea", { class: "body-editor" }, card.body);
    return { el: ta, save: () => setFields({ body: ta.value }) };
  });
}

function fieldsSection(card) {
  const waitText = h("input", { type: "text", value: card.waiting ? card.waiting.for : "", placeholder: "what it waits for" });
  const rows = [
    ["Title", inlineText(card.title, "", v => v && setFields({ title: v }))],
    ["Kind", select(KINDS, card.kind, v => setFields({ kind: v }))],
    ["Priority", select(PRIORITIES, card.priority, v => setFields({ priority: v }))],
    ["Stage", select(stagesOf(card.kind), card.stage, v => moveCard(card, v))],
    card.blocked_by ? ["Blocked by", h("span", { class: "blocked" }, card.blocked_by)] : null,
    card.stage === "deferred" ? ["Deferred", h("span", {}, `${card.deferred_until || "no date"} ${card.deferred_reason || ""}`)] : null,
    ["Waiting", h("div", { class: "cp-wait" }, waitText,
      button("Set", () => cardAct(card, "wait", { text: waitText.value })),
      button("Clear", () => cardAct(card, "unwait", {})))],
    // ISO text, not a date picker: the picker shows the date in the system's local style.
    ["Deadline", inlineText(card.deadline, "YYYY-MM-DD, none", v => setFields({ deadline: v }))],
    ["Directory", inlineText(card.dir, "", v => setFields({ dir: v }))],
    ["Memory note", inlineText(card.memory, "none", v => setFields({ memory: v }))],
  ].filter(Boolean);
  return section("Fields", h("div", { class: "cp-fields" }, rows.flatMap(([k, v]) => [h("label", {}, k), v])));
}

// "New session", and for a card whose new session starts with a first prompt also "Empty session".
function newSessionButtons(card) {
  if (!card.first_prompt) return [button("New session", () => cardAct(card, "start", {}))];
  return [
    button("New session", () => cardAct(card, "start", {}),
           { "data-help": "A new session that starts the review at once: it collects the context, explains the PR and drafts the findings." }),
    button("Empty session", () => cardAct(card, "start", { empty: true }),
           { "data-help": "A new session without the review prompt: it waits for your first prompt." })];
}

function sessionsSection(card) {
  // Three lines per session: the role with the state, the title with the age, the actions.
  // The role keeps the whole width, so a long role does not wrap into a narrow column.
  const item = (s, current) => h("li", {},
    sessionDot(s),
    h("div", { class: "cp-sess" },
      h("div", { class: "cp-sess-head" },
        inlineText(s.role, "role", v => cardAct(card, "role", { session_id: s.id, role: v })), sessionWord(s)),
      h("small", { title: `${s.title}\n${s.id}` }, `${s.title || s.id.slice(0, 8)} · ${s.expired ? "expired" : ago(s.last_activity) + " ago"}`),
      h("div", { class: "cp-sess-actions" },
        s.expired ? null : button("Open", () => act("open", { session_id: s.id }),
                                  { class: "small", "data-help": "Bring the session to the front in iTerm2, or open a tab for it." }),
        s.closable ? button("Close", () => closeSession(s), { class: "small", "data-help": CLOSE_HELP }) : null,
        button(current ? "Not current" : "Current", () => cardAct(card, current ? "retire" : "restore", { session_id: s.id }),
               { class: "small quiet", "data-help": current ? "Move the session to Old sessions." : "Make it a current session of the card again." }),
        button("Unlink", () => { if (confirm("Unlink this session?")) cardAct(card, "unlink", { session_id: s.id }); },
               { class: "small quiet", "data-help": "Take the session off the card. The session itself stays." }))));
  const picker = h("select", { onchange: () => { if (picker.value) cardAct(card, "link", { session_id: picker.value }); } },
    h("option", { value: "" }, "Link session…"),
    board.unlinked.map(u => h("option", { value: u.session.id },
      `${u.session.title || u.session.id} (${ago(u.session.last_activity)})`)));
  return section("Sessions", h("div", {},
    card.sessions.length ? h("ul", { class: "cp-sessions" }, card.sessions.map(s => item(s, true))) : h("small", {}, "no current session"),
    card.old_sessions.length ? h("details", {}, h("summary", {}, `Old sessions (${card.old_sessions.length})`),
      h("ul", { class: "cp-sessions" }, card.old_sessions.map(s => item(s, false)))) : null,
    h("div", { class: "actions" }, newSessionButtons(card), picker)));
}

function activitySection() {
  const list = h("div", {}, h("small", {}, "loading…"));
  fetch("/api/activity").then(r => r.json()).then(({ activity }) => {
    const mine = activity.filter(e => e.card === CARD_ID);
    list.replaceChildren(mine.length ? h("ul", { class: "cp-activity" }, mine.map(e =>
      h("li", { class: e.result === "ok" ? null : "act-bad" },
        h("small", {}, `${localStamp(e.time)} · ${e.what} · ${e.result}`), h("div", {}, linkified(e.detail || "")))))
      : h("small", {}, "no recent runs for this card"));
  }).catch(e => list.replaceChildren(h("small", {}, `activity: ${e}`)));
  return section("Recent activity", list);
}

function renderCard(card) {
  cardMtime = card.mtime_ns;
  editing = 0;
  document.title = `${card.id} · Board`;
  const move = (board.my_move || []).find(m => m.id === card.id);
  document.getElementById("card-page").replaceChildren(
    headerBlock(card, move),
    h("div", { id: "cp-changed", class: "changed", hidden: true }, "This card changed meanwhile. ",
      button("Reload", () => { editing = 0; loadCard(); }), " (your unsaved edits are dropped)"),
    h("div", { class: "cp-cols" },
      h("div", { class: "cp-main" }, summarySection(card), linksSection(card), bodySection(card)),
      h("aside", { class: "cp-side" }, fieldsSection(card), sessionsSection(card), activitySection())));
}

loadCard().then(pollCard);
