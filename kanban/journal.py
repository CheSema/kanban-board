"""A journal of card changes, for the weekly report: what moved, what was written, when and by whom.

One JSON object per line in <board>/journal.jsonl, oldest first:
{"time": ISO UTC, "card": id, "title", "kind", "by": session | web | refresher | github, "events": [...]}
Events: created, stage (from, to), summary (text), link (added, removed), source, waiting, priority,
kind, next (the next step), archived (outcome), pr (a PR of the card changed on GitHub).
The store writes it on every card write. The file is never trimmed and never leaves this machine.
"""
import fcntl
import json
from typing import Optional

from kanban.paths import Paths


def _file(paths: Paths):
    return paths.board_home / "journal.jsonl"


def _next_step(body: str) -> str:
    for line in (body or "").splitlines():
        line = line.strip()
        if line:
            for prefix in ("- [ ] ", "- [x] ", "- [X] "):
                if line.startswith(prefix):
                    return line[len(prefix):]
            return line
    return ""


def card_events(old, new) -> list:
    """What changed between two versions of a card (old None: the card is new) that a report needs."""
    if old is None:
        event = {"what": "created", "stage": new.stage, "kind": new.kind, "priority": new.priority}
        if new.origin:
            event["origin"] = new.origin   # "suggested": found by the review search
        return [event]
    events = []
    if new.archived and not old.archived:
        return [{"what": "archived", "outcome": new.outcome or ""}]
    if new.stage != old.stage:
        event = {"what": "stage", "from": old.stage, "to": new.stage}
        if new.stage == "blocked" and new.blocked_by:
            event["blocked_by"] = new.blocked_by
        events.append(event)
    if new.kind != old.kind:
        events.append({"what": "kind", "from": old.kind, "to": new.kind})
    if new.priority != old.priority:
        events.append({"what": "priority", "from": old.priority, "to": new.priority})
    if new.summary != old.summary and new.summary:
        events.append({"what": "summary", "text": new.summary})
    added = [u for u in new.links if u not in old.links]
    removed = [u for u in old.links if u not in new.links]
    if added or removed:
        events.append({"what": "link", "added": added, "removed": removed})
    if new.source != old.source and new.source:
        events.append({"what": "source", "url": new.source})
    if new.waiting_for != old.waiting_for:
        events.append({"what": "waiting", "text": new.waiting_for})
    if _next_step(new.body) != _next_step(old.body) and _next_step(new.body):
        events.append({"what": "next", "text": _next_step(new.body)})
    return events


def record(paths: Paths, entry: dict) -> None:
    paths.board_home.mkdir(parents=True, exist_ok=True)
    with open(_file(paths), "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)   # the server, the CLI and the hooks all write
        try:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def record_card(paths: Paths, old, new) -> None:
    """Called by the store after a card write."""
    events = card_events(old, new)
    if events:
        record(paths, {"time": new.updated, "card": new.id, "title": new.title, "kind": new.kind,
                       "by": new.updated_by or "session", "events": events})


def read(paths: Paths, since: Optional[str] = None, until: Optional[str] = None) -> list:
    """Entries with since <= time < until (ISO UTC strings), oldest first."""
    try:
        lines = _file(paths).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    out = []
    for line in lines:
        if not line.strip():
            continue
        entry = json.loads(line)   # a bad line is an error to see, not to skip: the report would be wrong
        if (since is None or entry["time"] >= since) and (until is None or entry["time"] < until):
            out.append(entry)
    return out
