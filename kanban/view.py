"""Board view model shared by the web page and the terminal board."""
import hashlib
import json
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

from kanban.live import LiveRegistry
from kanban.model import PRIORITIES, REVIEW_STAGES, SIDE_STAGES, WORK_STAGES, row_of
from kanban import config
from kanban.family import card_families
from kanban.track import card_tracks
from kanban.prstatus import (PRStatus, PRStatusCache, card_prs, failing_key, has_security_label, is_pr_url, pr_left, pr_ref, pr_state_label,
                             pr_status_rows, suggest, sync_pairs)
from kanban.store import LoadResult

RECENT = timedelta(days=14)
SUMMARY_STALE = timedelta(hours=24)
DEADLINE_RED_DAYS = 3
UNLINKED_MAX = 30


@dataclass(frozen=True)
class Filters:
    kinds: frozenset = frozenset()
    priorities: frozenset = frozenset()
    my_move: bool = False
    text: str = ""

    @property
    def active(self) -> bool:
        return bool(self.kinds or self.priorities or self.my_move or self.text)


FIT_RANK = {"must": 0, "best": 1, "ok": 2, None: 3, "no": 4}   # not judged yet: before "not for you"


def _parse_iso(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _next_step(body: str) -> str:
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        for prefix in ("- [ ] ", "- [x] ", "- [X] "):
            if line.startswith(prefix):
                return line[len(prefix):]
        return line
    return ""


class _Nothing:
    """A cache that knows nothing: for callers that have no sync or backport cache (tests, the TUI)."""

    @staticmethod
    def cached(url):
        return None


def _families(card, prs, backports, syncs) -> list:
    """The PR families of the card (kanban/family.py), from what the caches hold and what the card links."""
    return card_families(card, prs, syncs or _Nothing(), backports or _Nothing())


def _pr_info(s) -> dict:
    return {"state": s.state, "review": s.review, "checks": s.checks, "label": pr_state_label(s)}


def _family_view(family: dict, prs) -> dict:
    """A family for the page: the PR, its backports, and its sync PR with the backports of the sync PR."""
    s = prs.cached(family["url"])
    sync = family["sync"]
    if sync is not None:
        typed = prs.cached(sync["url"]) if sync["typed"] else None
        info = _pr_info(typed or PRStatus(url=sync["url"], state=sync["state"], review="", checks=sync["checks"],
                                          fetched=0.0))
        sync = {"url": sync["url"], "pr": info, "backports": sync["backports"]}
    return {"url": family["url"], "pr": None if s is None else _pr_info(s), "backports": family["backports"],
            "sync": sync}


def _backports(card, families: list) -> tuple:
    """(status rows, flat list) of the backports of the card's PR families, for a card in the "backports"
    stage. One row per PR that has backports (a PR, then its sync PR); a release is a part with a link to
    its PR; the releases that are done are grouped at the end."""
    if card.stage != "backports":
        return [], []
    found = []
    for family in families:
        if family["backports"]:
            found.append((family["url"], family["backports"]))
        if family["sync"] is not None and family["sync"]["backports"]:
            found.append((family["sync"]["url"], family["sync"]["backports"]))
    rows, items = [], []
    for origin, states in found:
        parts = []
        if len(found) > 1:
            parts.append({"pr": "", "text": pr_ref(origin) + ":", "tone": "", "title": "", "url": ""})
        parts += [{"pr": st["release"], "text": st["text"], "tone": st["tone"], "title": "", "url": st["url"]}
                  for st in states if st["tone"] != "done"]
        for text in ("merged", "declined"):
            group = [st["release"] for st in states if st["tone"] == "done" and st["text"] == text]
            if group:
                parts.append({"pr": ", ".join(group), "text": text, "tone": "done", "title": "", "url": ""})
        rows.append({"label": "Backports", "parts": parts})
        items += [dict(st, origin=origin) for st in states]
    return rows, items


def _look_again(card, statuses: list):
    """Why a review that the user posted is the user's move again, or None: the author answered threads of
    the user, or pushed after a review that did not approve."""
    if row_of(card.kind) != "review" or card.stage not in ("posted", "merge-queue"):
        return None
    s = next((x for x in statuses if x.kind == "pr" and x.state == "OPEN"), None)
    if s is None or s.my_threads is None:
        return None
    if s.my_answered:
        return f"the author answered {s.my_answered} of your threads"
    if s.my_review and s.my_review != "APPROVED" and s.my_review_old and s.my_threads:
        return "the author pushed after your review"
    return None


def _my_review(card, statuses: list):
    """(text, tone) of the user's own review on a posted review card, or None when it is not known."""
    if row_of(card.kind) != "review" or card.stage not in ("posted", "merge-queue"):
        return None
    s = next((x for x in statuses if x.kind == "pr" and x.state == "OPEN"), None)
    if s is None or s.my_threads is None:
        return None
    why = _look_again(card, statuses)
    if why:
        return f"look again: {why}", "todo"
    if s.my_review == "APPROVED":
        return "you approved", "done"
    return "posted; the author's turn", "wait"


def _tracks(card, statuses: list, families: list) -> list:
    """One track for each PR family of the card (kanban/track.py)."""
    return card_tracks(card, families, {s.url: s for s in statuses})


def _status_rows(card, statuses: list, waiting, tracks: list = ()) -> list:
    """The card's status block: what blocks it, one track for each of its PRs (CI, the review bot, the
    reviewers, the merge, the sync PR, the backports), what it waits for. A review card shows the CI and
    the merge queue of the PR it is about."""
    rows = []
    if card.blocked_by:
        rows.append({"label": "Blocked", "parts": [{"pr": "", "text": card.blocked_by, "tone": "todo", "title": ""}]})
    if row_of(card.kind) == "work":
        rows += tracks
    else:
        ci = _ci_line(card, statuses)   # a review card's PR is someone else's: only its CI state
        if ci:
            # A failure on someone else's PR is the author's to fix: amber, not red.
            tone = {"running": "wait", "green": "done"}.get(ci["state"], "done" if ci["verdict"] == "unrelated" else "wait")
            rows.append({"label": "CI", "parts": [{"pr": "", "text": ci["text"].removeprefix("CI "), "tone": tone,
                                                   "title": ""}]})
        mine = _my_review(card, statuses)
        if mine:
            rows.append({"label": "Review", "parts": [{"pr": "", "text": mine[0], "tone": mine[1], "title": ""}]})
        queued = [s for s in statuses if s.kind == "pr" and s.state == "OPEN" and s.in_queue]
        if queued:
            rows.append({"label": "Merge", "parts": [{"pr": "", "text": pr_state_label(s), "tone": "done", "title": ""}
                                                     for s in queued]})
    if waiting:
        rows.append({"label": "Waiting", "parts": [{"pr": "", "text": f"{waiting['days']} d · {waiting['for']}",
                                                    "tone": "wait", "title": ""}]})
    return rows


def _session_view(sid, link, sessions, live_ids, now):
    info = sessions.get(sid)
    live = sid in live_ids
    last = info.last_activity if info else None
    return {
        "id": sid,
        "title": ((info.name or info.title) if info else "") or (link.title if link else ""),
        "role": link.role if link else "",
        "live": live,
        "expired": info is None,
        "dimmed": bool(info) and not live and (now.timestamp() - last) > RECENT.total_seconds(),
        "last_activity": _iso(last) if last is not None else None,
        "cwd": info.cwd if info else "",
    }


def _sort_sessions(views: list) -> None:
    views.sort(key=lambda v: v["last_activity"] or "", reverse=True)
    views.sort(key=lambda v: (not v["live"], v["expired"]))


# Stages where the next action is not the user's: finished, not started, or waiting for others.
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
    """The user's move on a card in "backports", from the states of its backports (see _backports)."""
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


def my_move(card, statuses: list, families: list = ()):
    """The user's next action on the card, or None when the next action is not the user's."""
    if card.stage in SIDE_STAGES:
        return None
    # A posted review whose author answered is the user's move again, also when the card waited for
    # exactly that answer.
    again = _look_again(card, statuses)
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
        items = _backports(card, families)[1]
        if items:
            return _backport_move(items)   # the same facts as the card's Backports rows
    if card.stage in _WORK_ACTIVE:
        return Move(_next_step(card.body) or card.stage, WORK)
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


def _with_tracks(card, sug, tracks: list):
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


def _card_urls(card) -> list:
    return [u.rstrip("/") for u in [*card.links, *([card.source] if card.source else [])]]


def _is_security(card, prs: PRStatusCache, security_urls: set) -> bool:
    """A security card, or a review that is about security: its PR carries a security label (private
    PRs), or its PR or issue is also on one of the user's security cards. Other work
    cards keep their own kind (user, 2026-12-15)."""
    if card.kind == "security":
        return True
    if row_of(card.kind) != "review":
        return False
    urls = _card_urls(card)
    return any(u in security_urls for u in urls) or has_security_label(prs.cached(u) for u in urls if is_pr_url(u))


def _matches(card, f: Filters, move=None, security: bool = False) -> bool:
    if f.kinds and card.kind not in f.kinds and not (security and "security" in f.kinds):
        return False
    if f.priorities and card.priority not in f.priorities:
        return False
    if f.my_move and move is None:
        return False
    if f.text:
        hay = " ".join([card.id, card.title, card.body, *card.links]).lower()
        if f.text.lower() not in hay:
            return False
    return True


_SOURCE_RE = re.compile(r"^(https://github\.com/[^/]+/[^/]+/(?:issues|pull)/\d+)")


def source_label(url: str) -> str:
    """A short name of a source: the reference of a GitHub issue or PR (see config), "Slack", or the host."""
    m = _SOURCE_RE.match(url)
    if m:
        return config.get().ref(m.group(1))
    host = urlsplit(url).hostname or url
    return "Slack" if host == "slack.com" or host.endswith(".slack.com") else host


def _ci_line(card, statuses: list):
    """One readable CI status for the card's open PRs: running, failed (with a verdict) or green."""
    prs = [s for s in statuses if s.kind == "pr" and s.state == "OPEN" and s.checks in ("pass", "fail", "pending")]
    if not prs:
        return None
    failing = [s for s in prs if s.checks == "fail"]
    if failing:
        running = sum(s.checks_pending for s in prs)
        more = f" ({running} still running)" if running else ""
        if card.ci_verdict and card.ci_head == failing_key(failing):
            text = f"CI failed: {card.ci_verdict}" + (f" — {card.ci_note}" if card.ci_note else "") + more
            return {"state": "failed", "verdict": card.ci_verdict, "text": text}
        n = sum(s.checks_failed for s in failing)
        text = (f"CI failed: not checked yet — {n} checks" if n else "CI failed: not checked yet") + more
        return {"state": "failed", "verdict": None, "text": text}
    pending = [s for s in prs if s.checks == "pending"]
    if pending:
        running, total = sum(s.checks_pending for s in pending), sum(s.checks_total for s in pending)
        text = f"CI running — {running} of {total} checks still running" if total else "CI running"
        return {"state": "running", "verdict": None, "text": text}
    if all(s.review == "APPROVED" for s in prs):
        return {"state": "green", "verdict": None, "text": "CI green, approved — ready to merge"}
    return {"state": "green", "verdict": None, "text": "CI green — ready for review"}


def _card_view(card, mtime, sessions, live_ids, prs: PRStatusCache, today: date, now: datetime,
               refresh_cards: dict, security: bool = False, backports=None, syncs=None):
    statuses = [s for s in (prs.cached(u) for u in card_prs(card)) if s is not None]
    families = _families(card, prs, backports, syncs)
    members = {u for f in families for u in f["members"]}   # the card's own links that a family shows
    sug = suggest(card, statuses)
    current, old = [], []
    for link in card.sessions:
        (current if link.current else old).append(_session_view(link.id, link, sessions, live_ids, now))
    _sort_sessions(current)
    _sort_sessions(old)
    waiting = None
    if card.waiting_for:
        since = date.fromisoformat(card.waiting_since) if card.waiting_since else today
        waiting = {"for": card.waiting_for, "days": (today - since).days}
    pairs = sync_pairs(statuses)
    synced = {}   # public PR url -> its sync PR urls on the card
    for sync, public in pairs.items():
        synced.setdefault(public, []).append(sync)
    links = []

    def add_link(u):
        st = prs.cached(u) if is_pr_url(u) else None
        links.append({"url": u, "sync_of": pairs.get(u.rstrip("/")),
                      "related": not is_pr_url(u),   # not a PR that addresses the card: shown apart
                      "member": u.rstrip("/") in members,   # a sync PR or a backport: shown inside its family
                      "pr": None if st is None else {"state": st.state, "review": st.review, "checks": st.checks,
                                                     "label": pr_state_label(st)}})

    for u in card.links:
        if u.rstrip("/") in pairs:
            continue   # listed right after its public PR
        add_link(u)
        for sync in synced.get(u.rstrip("/"), []):
            add_link(next(x for x in card.links if x.rstrip("/") == sync))
    backport_items = _backports(card, families)[1]   # the rows themselves are in the tracks now
    if sug is None and backport_items and all(x["tone"] == "done" for x in backport_items):
        sug = ("watch", "all backports merged or declined")
    tracks = _tracks(card, statuses, families)
    sug = _with_tracks(card, sug, tracks)
    again = _look_again(card, statuses)
    if sug is None and again and card.stage == "posted":
        sug = ("reviewing", again)
    return {
        "id": card.id, "title": card.title, "kind": card.kind, "priority": card.priority, "stage": card.stage,
        "mtime_ns": str(mtime), "deadline": card.deadline,  # string: above 2**53, JS would round it
        "deadline_red": bool(card.deadline) and (date.fromisoformat(card.deadline) - today).days <= DEADLINE_RED_DAYS,
        "waiting": waiting, "blocked_by": card.blocked_by, "deferred_until": card.deferred_until,
        "deferred_reason": card.deferred_reason, "resume_stage": card.resume_stage,
        "next_step": _next_step(card.body), "links": links,
        "status": _status_rows(card, statuses, waiting, tracks), "backports": backport_items,
        "families": [_family_view(f, prs) for f in families],
        "approved": card.stage in ("pr", "review", "merge-queue") and any(s.review == "APPROVED" for s in statuses),
        "in_queue": any(s.state == "OPEN" and s.in_queue for s in statuses),
        "suggestion": None if sug is None else {"stage": sug[0], "reason": sug[1]},
        "sessions": current, "old_sessions": old, "updated": card.updated,
        "dir": card.dir, "memory": card.memory, "body": card.body,
        "source": card.source, "source_label": source_label(card.source) if card.source else None,
        "summary": card.summary, "summary_updated": card.summary_updated, "summary_by": card.summary_by,
        "summary_stale": bool(card.summary_updated) and now - _parse_iso(card.summary_updated) > SUMMARY_STALE,
        "refresh": refresh_cards.get(card.id),
        "ci": _ci_line(card, statuses),
        "fit": card.fit, "fit_why": card.fit_why, "origin": card.origin,
        "security": security,
        # What is left for the user on their own open PRs (work row only: a review card's PR is someone else's).
        "left": pr_left(card, statuses) if row_of(card.kind) == "work" else None,
    }


def _version(loaded, sessions, live_ids, prs) -> str:
    h = hashlib.sha1()
    for card, mtime in sorted(loaded.cards, key=lambda cm: cm[0].id):
        h.update(f"c {card.id} {mtime}\n".encode())
    for e in loaded.errors:
        h.update(f"e {e.card_id} {e.message}\n".encode())
    for sid in sorted(sessions):
        # 10-minute steps: active sessions write all the time, and every version change redraws the page
        # (the page computes "last active" itself, so it may lag a few minutes).
        h.update(f"s {sid} {int(sessions[sid].last_activity // 600)}\n".encode())
    for sid in sorted(live_ids):
        h.update(f"l {sid}\n".encode())
    for item in prs.fingerprint():
        h.update(("p " + " ".join(map(str, item)) + "\n").encode())
    return h.hexdigest()


def build(loaded: LoadResult, sessions: dict, registry: LiveRegistry, prs: PRStatusCache, filters: Filters,
          now: datetime, bad_lines: int = 0, refresh: dict = None, archived_sessions: frozenset = frozenset(),
          intake: dict = None, backports=None, syncs=None) -> dict:
    refresh_cards = (refresh or {}).get("cards", {})
    today = now.astimezone(timezone.utc).date()
    live_ids = set(registry.running_sessions())
    errors = [{"card": e.card_id, "message": e.message} for e in loaded.errors]
    if bad_lines:
        errors.append({"card": "", "message": f"{bad_lines} unreadable session lines"})
    stale = registry.stale_records()
    if stale:
        errors.append({"card": "", "message": f"{len(stale)} stale live records (sessions that ended without "
                                              f"SessionEnd); 'board forget-stale' removes the dead ones"})

    rows = {"work": {s: [] for s in WORK_STAGES + SIDE_STAGES}, "review": {s: [] for s in REVIEW_STAGES + SIDE_STAGES}}
    totals = {}   # (row, stage) -> cards on the board in that column, filters aside
    moves = []    # (card, Move): the cards whose next action is the user's, the other filters applied
    security_urls = {u for c, _ in loaded.cards if c.kind == "security" for u in _card_urls(c)}
    flags = {}    # card id -> about security
    linked = set(archived_sessions)
    for card, mtime in loaded.cards:
        linked.update(s.id for s in card.sessions)
        if card.stage in ("done", "taken") and now - _parse_iso(card.updated) > RECENT:
            continue
        key = (row_of(card.kind), card.stage)
        totals[key] = totals.get(key, 0) + 1
        move = my_move(card, [s for s in (prs.cached(u) for u in card_prs(card)) if s is not None],
                       _families(card, prs, backports, syncs))
        security = _is_security(card, prs, security_urls)
        flags[card.id] = security
        if move is not None and _matches(card, replace(filters, my_move=False), security=security):
            moves.append((card, move))
        if not _matches(card, filters, move, security):
            continue
        rows[row_of(card.kind)][card.stage].append((card, mtime))

    prio = {p: i for i, p in enumerate(PRIORITIES)}
    out_rows = []
    for row, columns in rows.items():
        out_cols = []
        for stage, items in columns.items():
            items.sort(key=lambda cm: cm[0].updated, reverse=True)
            items.sort(key=lambda cm: (prio[cm[0].priority], -KIND_WEIGHT.get(cm[0].kind, 0)))
            if row == "review" and stage == "new":
                items.sort(key=lambda cm: FIT_RANK[cm[0].fit])   # triage: the reviews that fit the user first
            total = totals.get((row, stage), 0)
            out_cols.append({"stage": stage, "collapsed": stage == "deferred",
                             "count": f"{len(items)} / {total}" if filters.active else str(total),
                             "cards": [_card_view(c, m, sessions, live_ids, prs, today, now, refresh_cards,
                                                  flags.get(c.id, False), backports, syncs)
                                       for c, m in items]})
        out_rows.append({"row": row, "columns": out_cols})

    by_pr = {}
    ranked = sorted(loaded.cards, key=lambda cm: cm[0].updated, reverse=True)
    ranked.sort(key=lambda cm: prio[cm[0].priority])
    for card, _ in ranked:
        for u in card.links:
            by_pr.setdefault(u.rstrip("/"), card.id)
    unlinked = []
    recent = [s for s in sessions.values()
              if s.id not in linked and now.timestamp() - s.last_activity <= RECENT.total_seconds()]
    recent.sort(key=lambda s: s.last_activity, reverse=True)
    for s in recent[:UNLINKED_MAX]:
        suggested = next((by_pr[u.rstrip("/")] for u in sorted(s.pr_urls) if u.rstrip("/") in by_pr), None)
        unlinked.append({"session": _session_view(s.id, None, sessions, live_ids, now), "suggested_card": suggested})

    moves.sort(key=lambda cm: cm[0].updated, reverse=True)
    moves.sort(key=lambda cm: (-weight(cm[0]), cm[1].rank))
    my_moves = [{"id": c.id, "title": c.title, "kind": c.kind, "priority": c.priority, "stage": c.stage,
                 "weight": weight(c), "action": m.action} for c, m in moves]
    result = {"version": _version(loaded, sessions, live_ids, prs), "errors": errors, "rows": out_rows,
              "unlinked": unlinked, "my_move": my_moves, "refs": config.get().public()}
    if intake is not None:
        result["intake"] = {"time": intake.get("time"), "created": len(intake.get("created") or []),
                            "errors": list(intake.get("errors") or [])}
        result["version"] = hashlib.sha1((result["version"] + json.dumps(result["intake"])).encode()).hexdigest()
    for cache in (backports, syncs):
        if cache is not None:
            result["version"] = hashlib.sha1((result["version"] + json.dumps(cache.fingerprint())).encode()).hexdigest()
    if refresh is not None:
        result["refresher"] = {k: v for k, v in refresh.items() if k != "cards"}
        h = hashlib.sha1(result["version"].encode())
        h.update(json.dumps(refresh, sort_keys=True).encode())
        result["version"] = h.hexdigest()   # a refresh state change also updates the page
    return result
