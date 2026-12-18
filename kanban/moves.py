"""Whose move a card is: the user's next action on it ("My move"), the weight that orders the moves,
and the stage that the facts suggest."""
from dataclasses import dataclass

from kanban.family import card_families
from kanban.model import SIDE_STAGES, next_step, row_of
from kanban.prstatus import is_pr_url, pr_left, pr_ref
from kanban.refs import source_label


class _Nothing:
    """A cache that knows nothing: for callers that have no sync or backport cache (tests, the TUI)."""

    @staticmethod
    def cached(url):
        return None


def families_of(card, prs, backports, syncs) -> list:
    """The PR families of the card (kanban/family.py), from what the caches hold and what the card links."""
    return card_families(card, prs, syncs or _Nothing(), backports or _Nothing())


def backport_items(card, families: list) -> list:
    """The backports of the card's PR families, for a card in the "backports" stage: one item per
    release, {"release", "text", "tone", "url", "origin": the PR it backports}; first those of a PR, then
    those of its sync PR. The moves and the stage suggestion of the stage come from them."""
    if card.stage != "backports":
        return []
    items = []
    for family in families:
        items += [dict(st, origin=family["url"]) for st in family["backports"]]
        if family["sync"] is not None:
            items += [dict(st, origin=family["sync"]["url"]) for st in family["sync"]["backports"]]
    return items


def look_key(s) -> str:
    """What the user sees of the author's side on a PR they review: the head commit, the time of the
    newest answer in the user's threads, and how many of these threads have an answer. "Looked" stores
    it on the card; a new answer or a new push changes it."""
    return f"{s.head}|{s.my_latest}|{s.my_answered}"


def look_reason(card, statuses: list):
    """(why a posted review needs the user again, its look key) or None: the author answered threads of
    the user, or pushed after a review that did not approve."""
    if row_of(card.kind) != "review" or card.stage not in ("posted", "merge-queue"):
        return None
    s = next((x for x in statuses if x.kind == "pr" and x.state == "OPEN"), None)
    if s is None or s.my_threads is None:
        return None
    if s.my_answered:
        return f"the author answered {s.my_answered} of your threads", look_key(s)
    if s.my_review and s.my_review != "APPROVED" and s.my_review_old and s.my_threads:
        return "the author pushed after your review", look_key(s)
    return None


def look_again(card, statuses: list):
    """Why a review that the user posted is the user's move again, or None. None also when the user
    marked it "looked" and nothing came after that."""
    found = look_reason(card, statuses)
    return None if found is None or card.looked == found[1] else found[0]


_NOT_MY_MOVE = ("done", "taken", "backlog", "watch", "posted", "merge-queue")
_WORK_ACTIVE = ("investigate", "design", "code", "backports")
# The weight of a card: priority points plus kind points, so a P1 security card goes above a P0
# feature (user, 2026-12-14). Columns sort by priority first and use the kind only within it.
PRIORITY_WEIGHT = {"P0": 100, "P1": 80, "P2": 60, "P3": 40, "P4": 20}
KIND_WEIGHT = {"security": 30, "crash": 25, "incident": 25, "escalation": 20, "fix": 10, "review": 10, "feature": 0}
# Kinds of move, most blocking first: finish a PR, someone waits for you, triage, work.
FINISH_PR, OTHERS_WAIT, TRIAGE, WORK = range(4)


def weight(card) -> int:
    return PRIORITY_WEIGHT[card.priority] + KIND_WEIGHT.get(card.kind, 0)


@dataclass(frozen=True)
class Move:
    action: str   # what the user does next, as a command
    rank: int     # FINISH_PR .. WORK


def _refs(urls) -> str:
    return ", ".join(source_label(u) for u in urls) or "the PR"


def _backport_move(items: list):
    """The user's move on a card in "backports", from the states of its backports (see backport_items)."""
    todo = [x for x in items if x["tone"] == "todo"]
    if todo:
        first = todo[0]
        what = f"the {first['release']} backport of {pr_ref(first['origin'])}"
        if first["text"] == "resolve conflicts":
            command = f"Resolve the conflicts of {what}"
        elif first["text"].startswith("green"):
            command = f"Merge {what}"
        else:
            command = f"Check the CI failure on {what}"
        return Move(command + (f" (and {len(todo) - 1} more)" if len(todo) > 1 else ""), FINISH_PR)
    if all(x["tone"] == "done" for x in items):
        return Move("Move the card to watch: all backports are merged or declined", FINISH_PR)
    return None   # only CI runs, or the bot has not made a backport PR yet


def session_move(card, states: dict):
    """The user's move on a card whose own next action is not the user's: one of its current sessions
    waits for the user (a question, a permission, no prompt yet). `states`: session id -> state."""
    if card.stage in SIDE_STAGES or card.stage in ("done", "taken"):
        return None   # the card is put aside or finished: its sessions ask for nothing
    waiting = [s for s in card.sessions if s.current and states.get(s.id) == "waits"]
    if not waiting:
        return None
    more = f" (and {len(waiting) - 1} more)" if len(waiting) > 1 else ""
    return Move(f"Answer the session: {waiting[0].role or waiting[0].title}{more}", OTHERS_WAIT)


def my_move(card, statuses: list, families: list = ()):
    """The user's next action on the card, or None when the next action is not the user's."""
    if card.stage in SIDE_STAGES:
        return None
    # A posted review whose author answered is the user's move again, also when the card waited for
    # exactly that answer.
    again = look_again(card, statuses)
    if card.waiting_for and not again:
        return None
    if again:
        pr = card.source or next((u for u in card.links if is_pr_url(u)), "")
        return Move(f"Look again at {_refs([pr] if pr else [])}: {again}", OTHERS_WAIT)
    if card.stage in _NOT_MY_MOVE:
        return None
    if row_of(card.kind) == "review":
        pr = card.source or next((u for u in card.links if is_pr_url(u)), "")
        if card.stage == "new" and card.origin == "suggested":
            return None
        if card.stage in ("new", "to-review", "reviewing"):
            return Move(f"Review {_refs([pr] if pr else [])}", OTHERS_WAIT)
        if card.stage == "findings-drafted":
            return Move(f"Post the findings on {_refs([pr] if pr else [])}", OTHERS_WAIT)
        return None
    if card.stage == "new":
        return Move("Triage: set kind, priority and stage", TRIAGE)
    if card.stage == "backports":
        items = backport_items(card, families)
        if items:
            return _backport_move(items)   # the same facts as the card's Backports rows
    if card.stage in _WORK_ACTIVE:
        return Move(next_step(card.body) or card.stage, WORK)
    if card.stage != "pr":
        return None   # work stage "review": waits for human reviewers
    prs = [s for s in statuses if s.kind == "pr"]
    open_prs = [s for s in prs if s.state == "OPEN"]
    if prs and not open_prs and all(s.state == "MERGED" for s in prs):
        return Move("Create the backports", FINISH_PR)
    # The same items as the card's "Left" line: CI to fix or judge, threads to answer, changes requested.
    left = pr_left(card, statuses)
    commands = list(left["commands"]) if left else []
    changes = [s for s in open_prs if s.review == "CHANGES_REQUESTED" and not s.changes_by]   # reviewers not read yet
    if changes:
        commands.append(f"Address the requested changes on {_refs(s.url for s in changes)}")
    typed = {s.url for s in statuses}
    for family in families:   # a sync PR that the board found: nobody reviews it, its CI is the user's to fix
        sync = family["sync"]
        if sync is not None and sync["url"] not in typed and sync["state"] == "OPEN" and sync["checks"] == "fail":
            commands.append(f"Fix the CI of the sync PR {pr_ref(sync['url'])}")
    if commands:
        more = f" (and {len(commands) - 1} more)" if len(commands) > 1 else ""
        return Move(commands[0] + more, FINISH_PR)
    if open_prs and all(s.in_queue for s in open_prs):
        return None   # the merge queue merges it
    failing = [s for s in open_prs if s.checks == "fail"]
    if open_prs and all(s.review == "APPROVED" and (s.checks == "pass" or s in failing) and not s.open_threads
                        for s in open_prs):
        return Move(f"Merge {_refs(s.url for s in open_prs)}, or open its sync PR", FINISH_PR)
    return None   # waits for reviewers: approval, or open discussions they must resolve


def stage_with_tracks(card, sug, tracks: list):
    """The stage suggestion with what only the tracks know (a ready merge, the CI of a sync PR that the
    board found): a card in "review" with a move of the user goes to "pr", and a card in "pr" with such a
    move does not go to "review"."""
    if row_of(card.kind) != "work" or card.stage not in ("pr", "review"):
        return sug
    mine = next(((t, p) for t in tracks if t["phase"] == "pr" for p in t["parts"] if p["tone"] == "todo"), None)
    if mine is None:
        return sug
    if card.stage == "pr":
        return None if sug is not None and sug[0] == "review" else sug
    if sug is None:
        track, part = mine
        return ("pr", f"{track['label']}: {(part['pr'] + ' ' if part['pr'] else '')}{part['text']}")
    return sug
