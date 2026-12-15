"""The work report: what the user worked on in a period, as Markdown, from the journal of card changes.

A card is in the report when the user, a session or GitHub (a PR of the card merged, was approved...)
changed it in the period. What only the board did (the intake, the review search, the refresher) is
counted at the end. The report is raw material: the user turns it into the text they send.
"""
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Optional

from kanban import journal
from kanban.model import PRIORITIES
from kanban.paths import Paths
from kanban.prstatus import pr_ref
from kanban.store import Store
from kanban.view import source_label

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
