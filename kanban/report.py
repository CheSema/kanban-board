"""The work report: what the user worked on in a period, from the journal of card changes.

A card is in the report when the user, a session or GitHub (a PR of the card merged, was approved...)
changed it in the period. Two forms:

- compact: the weekly update as people post it: one line per PR in the sections Merged and Ongoing,
  escalations and incidents without a PR, other work without a PR, and the reviews on one line.
- build: the details, as Markdown: one section per card with its stage moves, PR events and last note.
  What only the board did (the intake, the review search, the refresher) is counted at the end.
"""
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Optional

from kanban import journal
from kanban.model import PRIORITIES, row_of
from kanban.family import is_derived
from kanban.moves import families_of
from kanban.paths import Paths
from kanban.prstatus import pr_ref
from kanban.store import Store
from kanban.refs import source_label

OWN = ("session", "web")   # the user and their sessions


def default_period(now: datetime) -> tuple:
    """This week: Monday to today, in the local time of `now`."""
    today = now.date()
    return today - timedelta(days=today.weekday()), today


def _utc(day: date, tz: Optional[tzinfo]) -> str:
    local = datetime.combine(day, time.min).astimezone(tz) if tz is None else datetime.combine(day, time.min, tzinfo=tz)
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _day(stamp: str, tz: Optional[tzinfo]) -> str:
    when = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return when.astimezone(tz).date().isoformat()


def _link(url: str) -> str:
    return f"[{pr_ref(url)}]({url})"


def _card(store: Store, card_id: str):
    if store.exists(card_id):
        return store.load(card_id)[0]
    if store.taken(card_id):
        return store.load_archived(card_id)[0]
    return None


def _card_section(card, card_id: str, entries: list, tz) -> list:
    title = card.title if card else entries[-1]["title"]
    kind = card.kind if card else entries[-1]["kind"]
    head = f"## {title} ({kind}" + (f", {card.priority})" if card else ")")
    if card and card.source:
        head += f" — [{source_label(card.source)}]({card.source})"
    lines = [head]
    stages, prs, note, board_note = [], {}, None, None
    for e in entries:
        for ev in e["events"]:
            what = ev["what"]
            if what == "created":
                stages.append(ev["stage"])
            elif what == "stage":
                if not stages:
                    stages.append(ev["from"])
                stages.append(ev["to"])
            elif what == "link":
                for url in ev["added"]:
                    if "/pull/" in url:
                        prs.setdefault(url, []).append(f"linked {_day(e['time'], tz)}")
            elif what == "pr":
                prs.setdefault(ev["url"], []).append(f"{ev['change']} {_day(e['time'], tz)}")
            elif what == "summary":
                if e["by"] in OWN:
                    note = (e["time"], ev["text"])
                else:
                    board_note = (e["time"], ev["text"])
            elif what == "archived":
                lines.append(f"- Archived {_day(e['time'], tz)}: {ev['outcome']}")
    if len(stages) > 1:
        lines.insert(1, "- Stage: " + " → ".join(s for i, s in enumerate(stages) if i == 0 or s != stages[i - 1]))
    if prs:
        lines.append("- PRs: " + "; ".join(f"{_link(url)} {', '.join(what)}" for url, what in prs.items()))
    shown = note or board_note
    if shown:
        lines.append(f"- Note {_day(shown[0], tz)}" + ("" if note else " (written by the board)") + ":")
        lines += [f"  {line}" for line in shown[1].splitlines()]
    return lines


def build(paths: Paths, store: Store, since: date, until: date, tz: Optional[tzinfo] = None) -> str:
    """The report for the days since..until (both included), in the time zone tz (None: local)."""
    entries = journal.read(paths, _utc(since, tz), _utc(until + timedelta(days=1), tz))
    by_card = {}
    for e in entries:
        by_card.setdefault(e["card"], []).append(e)
    own, intake, suggested, requested, board_only = [], [], [], [], []
    for card_id, es in by_card.items():
        events = [(e["by"], ev) for e in es for ev in e["events"]]
        if any(by in OWN or ev["what"] in ("pr", "archived") for by, ev in events):
            own.append(card_id)
            continue
        created = next((ev for _, ev in events if ev["what"] == "created"), None)
        if created is None:
            board_only.append(card_id)
        elif created["kind"] != "review":
            intake.append(card_id)
        elif created.get("origin") == "suggested":
            suggested.append(card_id)
        else:
            requested.append(card_id)
    out = [f"# Work report {since.isoformat()} – {until.isoformat()}", ""]
    if not own:
        out += ["No recorded work in this period.", ""]
    cards = {card_id: _card(store, card_id) for card_id in own}
    rank = lambda cid: (PRIORITIES.index(cards[cid].priority) if cards[cid] else len(PRIORITIES),
                        (cards[cid].title if cards[cid] else cid).lower())
    for card_id in sorted(own, key=rank):
        out += _card_section(cards[card_id], card_id, by_card[card_id], tz) + [""]
    plural = lambda n, word: f"{n} {word}" + ("" if n == 1 else "s")
    also = []
    if intake:
        also.append(f"- {plural(len(intake), 'new card')} from the intake: {', '.join(intake)}")
    if requested:
        also.append(f"- {plural(len(requested), 'new review request')}: {', '.join(requested)}")
    if suggested:
        also.append(f"- {plural(len(suggested), 'new suggested review')}")
    if board_only:
        also.append(f"- {plural(len(board_only), 'card')} updated only by the board")
    if also:
        out += ["## Also", *also, ""]
    return "\n".join(out)


# ---------------------------------------------------------------------------------- the compact form

QUIET_STAGES = ("new", "backlog", "deferred", "blocked")   # a card that only sits there is no work of the week
# Where a card without a PR stands, in the words of a report.
STAGE_WORDS = {"investigate": "investigating", "code": "in progress", "watch": "watching", "pr": "PR open",
               "review": "in review", "merge-queue": "merge queue"}


def _pr_state(s) -> str:
    """One word for where an open PR stands."""
    if s.draft:
        return "draft"
    if s.in_queue:
        return "merge queue"
    if s.review == "APPROVED":
        return "approved"
    if s.human_reviewers or s.human_threads or s.human_answered or s.changes_by:
        return "in review"
    return "CI" if s.checks == "fail" else "waiting for review"


def _own_cards(by_card: dict) -> list:
    """The cards that the user, a session or GitHub changed (not only the board)."""
    return [card_id for card_id, es in by_card.items()
            if any(e["by"] in OWN or ev["what"] in ("pr", "archived") for e in es for ev in e["events"])]


def compact(paths: Paths, store: Store, prs, since: date, until: date, tz: Optional[tzinfo] = None) -> dict:
    """The weekly update for since..until: {"since", "until", "lines"}. A line is {"kind": "note", "label",
    "item" or "reviews", "parts": [{"text", "url" (may be absent)}]}. `prs` gives the state and the title of a PR
    (PRStatusCache); a PR without a title there takes the title of its card."""
    first, end = _utc(since, tz), _utc(until + timedelta(days=1), tz)
    entries = journal.read(paths, first, end)
    by_card = {}
    for e in entries:
        by_card.setdefault(e["card"], []).append(e)
    cards = {card_id: _card(store, card_id) for card_id in _own_cards(by_card)}
    cards = {card_id: card for card_id, card in cards.items() if card is not None}

    def merged_in_period(url: str, noticed: set) -> bool:
        # GitHub's own date when the board has it; else the day the board noticed the merge.
        s = prs.cached(url)
        return first <= s.merged_at < end if s is not None and s.merged_at else url in noticed

    # A sync PR or a backport that merged is no reason to list a card that nobody touched.
    real_merge = lambda f: not is_derived(f["url"], prs.cached(f["url"])) and merged_in_period(f["url"], set())
    # Also a card that nobody touched in the period, when one of its PRs merged in it.
    for card, _ in store.load_all().cards:
        if card.id not in cards and row_of(card.kind) == "work" and any(
                real_merge(f) for f in families_of(card, prs, None, None)):
            cards[card.id] = card
    order = sorted(cards, key=lambda cid: (PRIORITIES.index(cards[cid].priority), cards[cid].title.lower()))
    link = lambda url: {"text": pr_ref(url), "url": url}
    # The PRs of the user's own work: a review card about one of them is not a review of somebody's work.
    own_prs = {f["url"] for card, _ in store.load_all().cards if row_of(card.kind) == "work"
               for f in families_of(card, prs, None, None)}
    merged, ongoing, duty, other, reviews = [], [], [], [], []
    seen = set()   # a PR on two cards is one line
    for card_id in order:
        card, events = cards[card_id], [(e["by"], ev) for e in by_card.get(card_id, []) for ev in e["events"]]
        if row_of(card.kind) == "review":
            pr = card.source or next((u for u in card.links if "/pull/" in u), None)
            if pr and pr.rstrip("/") not in own_prs and any(
                    by in OWN and ev["what"] == "stage" and ev["to"] == "posted" for by, ev in events):
                reviews.append(link(pr))
            continue
        ref = [{"text": " ("}, {"text": source_label(card.source), "url": card.source}, {"text": ")"}] if card.source else []
        merged_now = {ev["url"].rstrip("/") for _, ev in events if ev["what"] == "pr" and ev["change"] == "merged"}
        listed = False
        for family in families_of(card, prs, None, None):   # the PRs themselves, not their sync PRs or backports
            url = family["url"]
            s = prs.cached(url)
            if is_derived(url, s):
                continue   # a sync PR or a backport whose PR is on another card, or on none: not new work
            head = [{"text": f"• {s.title if s is not None and s.title else card.title}: "}, link(url), *ref]
            if merged_in_period(url, merged_now):
                group, line = merged, head
            elif s is not None and s.state == "OPEN":
                group, line = ongoing, head + [{"text": f" — {_pr_state(s)}"}]
            else:
                continue
            listed = True
            if url not in seen:
                seen.add(url)
                group.append(line)
        if listed or card.stage in QUIET_STAGES or not any(by in OWN for by, _ in events):
            continue
        if card.kind in ("escalation", "incident") and card.source:
            duty.append([{"text": "• "}, {"text": source_label(card.source), "url": card.source},
                         {"text": f": {card.title} — {STAGE_WORDS.get(card.stage, card.stage)}"}])
        else:
            other.append([{"text": f"• {card.title}"}, *ref, {"text": f" — {STAGE_WORDS.get(card.stage, card.stage)}"}])
    lines = []
    for label, items in (("Merged:", merged), ("Ongoing:", ongoing), ("Escalations and incidents:", duty), ("Other:", other)):
        if items:
            lines.append({"kind": "label", "parts": [{"text": label}]})
            lines += [{"kind": "item", "parts": parts} for parts in items]
    if reviews:
        parts = [{"text": "Reviews: "}]
        for i, r in enumerate(reviews):
            parts += ([{"text": ", "}] if i else []) + [r]
        lines.append({"kind": "reviews", "parts": parts})
    days = (until - since).days + 1
    if not lines:
        lines = [{"kind": "note", "parts": [{"text": "No recorded work in this period."}]}]
    elif days > 7:
        lines.insert(0, {"kind": "note", "parts": [{"text": f"For {-(-days // 7)} weeks:"}]})
    return {"since": since.isoformat(), "until": until.isoformat(), "lines": lines}


def to_markdown(report: dict) -> str:
    """The compact report with Markdown links."""
    return "".join("".join(f"[{p['text']}]({p['url']})" if p.get("url") else p["text"] for p in line["parts"]) + "\n"
                   for line in report["lines"])


def to_text(report: dict) -> str:
    """The compact report as plain text: the short references, no addresses."""
    return "".join("".join(p["text"] for p in line["parts"]) + "\n" for line in report["lines"])

