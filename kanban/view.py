"""Board view model shared by the web page and the terminal board."""
import hashlib
import json
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone

from kanban.live import LiveRegistry
from kanban.firstprompt import has_first_prompt
from kanban.model import PRIORITIES, REVIEW_STAGES, SIDE_STAGES, WORK_STAGES, next_step, row_of
from kanban import config
from kanban.moves import (KIND_WEIGHT, backport_items, families_of, look_again, look_reason, my_move, session_move,
                          stage_with_tracks, weight)
from kanban.refs import source_label
from kanban.track import card_tracks
from kanban.prstatus import (PRStatus, PRStatusCache, card_prs, failing_key, has_security_label, is_pr_url, pr_left, pr_state_label,
                             suggest, sync_pairs)
from kanban.store import LoadResult

RECENT = timedelta(days=14)
AUTO_MOVE_SHOWN = timedelta(hours=24)   # how long a card says that the board moved it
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


def _my_review(card, statuses: list):
    """(text, tone) of the user's own review on a posted review card, or None when it is not known."""
    if row_of(card.kind) != "review" or card.stage not in ("posted", "merge-queue"):
        return None
    s = next((x for x in statuses if x.kind == "pr" and x.state == "OPEN"), None)
    if s is None or s.my_threads is None:
        return None
    why = look_again(card, statuses)
    if why:
        return f"look again: {why}", "todo"
    if look_reason(card, statuses):
        return "you looked; waits for the next answer or push", "wait"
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


def _session_view(sid, link, sessions, live_ids, now, states=None, closable=frozenset()):
    info = sessions.get(sid)
    live = sid in live_ids
    last = info.last_activity if info else None
    return {
        "id": sid,
        "title": ((info.name or info.title) if info else "") or (link.title if link else ""),
        "role": link.role if link else "",
        "live": live,
        # What Claude Code says the session does: "working", "waits" (for the user), "idle", or "".
        "state": (states or {}).get(sid, ""),
        "closable": sid in closable,   # it is in the background and can be stopped
        "expired": info is None,
        "dimmed": bool(info) and not live and (now.timestamp() - last) > RECENT.total_seconds(),
        "last_activity": _iso(last) if last is not None else None,
        "cwd": info.cwd if info else "",
    }


def _sort_sessions(views: list) -> None:
    views.sort(key=lambda v: v["last_activity"] or "", reverse=True)
    views.sort(key=lambda v: (not v["live"], v["expired"]))


# Stages where the next action is not the user's: finished, not started, or waiting for others.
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
               refresh_cards: dict, security: bool = False, backports=None, syncs=None, states=None,
               closable=frozenset(), auto_moves=None):
    statuses = [s for s in (prs.cached(u) for u in card_prs(card)) if s is not None]
    families = families_of(card, prs, backports, syncs)
    members = {u for f in families for u in f["members"]}   # the card's own links that a family shows
    sug = suggest(card, statuses)
    current, old = [], []
    for link in card.sessions:
        (current if link.current else old).append(_session_view(link.id, link, sessions, live_ids, now, states, closable))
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
    backports_left = backport_items(card, families)
    if sug is None and backports_left and all(x["tone"] == "done" for x in backports_left):
        sug = ("watch", "all backports merged or declined")
    tracks = _tracks(card, statuses, families)
    sug = stage_with_tracks(card, sug, tracks)
    again = look_again(card, statuses)
    auto = sug is not None   # a fact of GitHub: the board applies it by itself (App.apply_suggestions)
    if sug is None and again and card.stage == "posted":
        sug = ("reviewing", again)   # the user's decision: read the answer, or press "Looked"
    moved = (auto_moves or {}).get(card.id)
    recent = moved and card.stage == moved["to"] and now - _parse_iso(moved["time"]) <= AUTO_MOVE_SHOWN
    return {
        "id": card.id, "title": card.title, "kind": card.kind, "priority": card.priority, "stage": card.stage,
        "mtime_ns": str(mtime), "deadline": card.deadline,  # string: above 2**53, JS would round it
        "deadline_red": bool(card.deadline) and (date.fromisoformat(card.deadline) - today).days <= DEADLINE_RED_DAYS,
        "waiting": waiting, "blocked_by": card.blocked_by, "deferred_until": card.deferred_until,
        "deferred_reason": card.deferred_reason, "resume_stage": card.resume_stage,
        "next_step": next_step(card.body), "links": links,
        "status": _status_rows(card, statuses, waiting, tracks), "backports": backports_left,
        "families": [_family_view(f, prs) for f in families],
        "approved": card.stage in ("pr", "review", "merge-queue") and any(s.review == "APPROVED" for s in statuses),
        "in_queue": any(s.state == "OPEN" and s.in_queue for s in statuses),
        "suggestion": None if sug is None else {"stage": sug[0], "reason": sug[1], "auto": auto},
        # The board moved the card here by itself a short time ago: the card says so and offers the way back.
        "auto_moved": {"from": moved["from"], "reason": moved["reason"]} if recent else None,
        "sessions": current, "old_sessions": old, "updated": card.updated,
        # A new session of the card starts with a first prompt (a review of a pull request).
        "first_prompt": has_first_prompt(card),
        "dir": card.dir, "memory": card.memory, "body": card.body,
        "source": card.source, "source_label": source_label(card.source) if card.source else None,
        "summary": card.summary, "summary_updated": card.summary_updated, "summary_by": card.summary_by,
        "summary_stale": bool(card.summary_updated) and now - _parse_iso(card.summary_updated) > SUMMARY_STALE,
        "refresh": refresh_cards.get(card.id),
        "ci": _ci_line(card, statuses),
        "fit": card.fit, "fit_why": card.fit_why, "origin": card.origin,
        "look_again": again,   # why a posted review is the user's move again; the page offers "Looked"
        "security": security,
        # What is left for the user on their own open PRs (work row only: a review card's PR is someone else's).
        "left": pr_left(card, statuses) if row_of(card.kind) == "work" else None,
    }


def _version(loaded, sessions, live_ids, prs, states=None) -> str:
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
    for sid, state in sorted((states or {}).items()):
        h.update(f"t {sid} {state}\n".encode())
    for item in prs.fingerprint():
        h.update(("p " + " ".join(map(str, item)) + "\n").encode())
    return h.hexdigest()


def build(loaded: LoadResult, sessions: dict, registry: LiveRegistry, prs: PRStatusCache, filters: Filters,
          now: datetime, bad_lines: int = 0, refresh: dict = None, archived_sessions: frozenset = frozenset(),
          intake: dict = None, backports=None, syncs=None, states: dict = None,
          closable: frozenset = frozenset(), auto_moves: dict = None) -> dict:
    """`states`: session id -> what Claude Code says the session does (background.py).
    `closable`: the sessions that are in the background and can be stopped."""
    states = states or {}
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
                       families_of(card, prs, backports, syncs))
        if move is None:
            move = session_move(card, states)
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
                                                  flags.get(c.id, False), backports, syncs, states, closable, auto_moves)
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
        unlinked.append({"session": _session_view(s.id, None, sessions, live_ids, now, states, closable),
                         "suggested_card": suggested})

    moves.sort(key=lambda cm: cm[0].updated, reverse=True)
    moves.sort(key=lambda cm: (-weight(cm[0]), cm[1].rank))
    my_moves = [{"id": c.id, "title": c.title, "kind": c.kind, "priority": c.priority, "stage": c.stage,
                 "weight": weight(c), "action": m.action} for c, m in moves]
    result = {"version": _version(loaded, sessions, live_ids, prs, states), "errors": errors, "rows": out_rows,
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
