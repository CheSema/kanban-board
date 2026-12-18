"""The track of a PR: where it stands in its rounds, one step after another.

A card can have several PRs, and each goes its own way: CI, the review bot, the human reviewers, the
merge queue, the sync PR, the backports. A track is one line for one PR family (kanban/family.py): a list
of steps, each with a short text and a tone:

  todo  the user's move          wait  somebody else's move (CI, a bot, a reviewer, the queue)
  done  finished                 off   not started yet

The phase of a track says in which column the PR would be on its own: pr (the user's move), review,
merge-queue, backports, done.
"""
from typing import Optional

from kanban.model import row_of
from kanban.prstatus import _count, _is_bot, failing_key, pr_ref

PHASES = ("pr", "review", "merge-queue", "backports", "done")   # from the least advanced to the most


def _part(step: str, text: str, tone: str, url: str = "", title: str = "") -> dict:
    return {"pr": step, "text": text, "tone": tone, "title": title, "url": url}


def _ci(s, verdict: Optional[str], note: str) -> dict:
    if s.checks == "pending":
        return _part("CI", f"running, {s.checks_pending} of {s.checks_total} left" if s.checks_total else "running", "wait")
    if s.checks == "fail":
        failed = f"{s.checks_failed} failed" if s.checks_failed else "failed"
        running = f", {s.checks_pending} running" if s.checks_pending else ""
        if verdict == "unrelated":
            return _part("CI", f"{failed}, unrelated{running}", "done", title=note)
        return _part("CI", f"{failed}, {'related' if verdict == 'related' else 'not judged'}{running}", "todo",
                     title=note if verdict else "")
    if s.checks == "pass":
        return _part("CI", "green", "done")
    return _part("CI", "no checks yet", "off")


def _bot(s) -> dict:
    if s.bot_threads:
        return _part("Bot", f"{s.bot_threads} to answer", "todo")
    if s.bot_review == "changes":
        return _part("Bot", "blocker", "todo")
    if s.bot_answered:
        return _part("Bot", f"{s.bot_answered} answered, the bot's turn", "wait")
    if s.bot_review == "approved":
        return _part("Bot", "approved", "done")
    if s.bot_review == "approved_old":
        return _part("Bot", "approved before the last push", "wait")
    if s.bot_review == "commented":
        return _part("Bot", "no open findings", "done")
    return _part("Bot", "not yet", "off")


def _human(s) -> dict:
    people = [who for who in s.changes_by if not _is_bot({"login": who})]
    if s.human_threads:
        return _part("Human", f"{s.human_threads} to answer", "todo")
    if people:
        return _part("Human", "changes requested by " + ", ".join(people), "todo")
    if s.human_answered:
        return _part("Human", f"{s.human_answered} answered, the reviewer's turn", "wait")
    if s.review == "APPROVED":
        blocking = s.open_threads or 0
        return (_part("Human", f"approved; {_count(blocking, 'open discussion')} block the merge", "wait") if blocking
                else _part("Human", "approved", "done"))
    if s.human_reviewers:
        return _part("Human", f"reviewed by {', '.join(s.human_reviewers)}; no approval yet", "wait")
    return _part("Human", "no reviewer yet", "wait")


def _sync(sync: dict) -> dict:
    url = sync["url"]
    if sync["state"] == "MERGED":
        return _part("Sync", "merged", "done", url)
    if sync["state"] != "OPEN":
        return _part("Sync", "closed", "off", url)
    if sync["checks"] == "fail":   # the sync PR has no reviewers: its CI is the author's to fix
        return _part("Sync", f"{sync['failed']} failed" if sync["failed"] else "failed", "todo", url)
    if sync["checks"] == "pending":
        return _part("Sync", "CI running", "wait", url)
    if sync["checks"] == "pass":
        return _part("Sync", "green", "done", url)
    return _part("Sync", "no checks yet", "off", url)


def _backports(step: str, states: list) -> list:
    """The releases that are not done, one part each; then the done ones in groups. The first part
    carries the name of the step."""
    parts = [_part("", f"{st['release']} {st['text']}", st["tone"], st["url"]) for st in states if st["tone"] != "done"]
    for text in ("merged", "declined"):
        group = [st["release"] for st in states if st["tone"] == "done" and st["text"] == text]
        if group:
            parts.append(_part("", f"{', '.join(group)} {text}", "done"))
    if parts:
        parts[0]["pr"] = step
    return parts


def _track(card, s, family: dict, verdict: Optional[str]) -> dict:
    url, sync = family["url"], family["sync"]
    row = {"label": pr_ref(url), "url": url}
    if s is None:
        return dict(row, parts=[_part("", "not read yet", "wait")], phase="review")
    if s.state == "MERGED":
        parts = [_part("", "merged", "done")] + _backports("Backports", family["backports"])
        if sync is not None:
            parts += [_sync(sync)] + _backports("Sync backports", sync["backports"])
        return dict(row, parts=parts, phase="done" if all(p["tone"] == "done" for p in parts) else "backports")
    if s.state != "OPEN":
        return dict(row, parts=[_part("", s.state.lower(), "off")], phase="done")
    ci = _ci(s, verdict, card.ci_note or "")
    parts = [ci]
    if s.bot_threads is None or s.human_threads is None:
        parts.append(_part("Review", "not read yet", "wait"))
    else:
        parts += [_bot(s), _human(s)]
        if s.in_queue:
            parts.append(_part("Merge", f"in the queue, position {s.queue_position}" if s.queue_position else "in the queue",
                               "wait"))
        elif s.draft:
            parts.append(_part("Merge", "draft", "off"))
        elif (s.review == "APPROVED" and not (s.open_threads or 0) and ci["tone"] == "done"
              and not any(p["tone"] == "todo" for p in parts)):
            parts.append(_part("Merge", "ready: add it to the merge queue", "todo"))
    if sync is not None:
        parts.append(_sync(sync))
    phase = "pr" if any(p["tone"] == "todo" for p in parts) else ("merge-queue" if s.in_queue else "review")
    return dict(row, parts=parts, phase=phase)


def card_tracks(card, families: list, statuses: dict) -> list:
    """One track for each PR family of a work card: {"label": the short reference of the PR, "url",
    "parts": [{"pr": the step, "text", "tone", "title", "url"}], "phase"}. `statuses`: PR url -> PRStatus
    (None or missing: not read yet). A review card has no tracks: its PR is somebody else's."""
    if row_of(card.kind) != "work":
        return []
    failing = [s for s in statuses.values() if s is not None and s.kind == "pr" and s.state == "OPEN" and s.checks == "fail"]
    verdict = card.ci_verdict if failing and card.ci_verdict and card.ci_head == failing_key(failing) else None
    return [_track(card, statuses.get(f["url"]), f, verdict) for f in families]


def track_phase(row: dict) -> str:
    return row["phase"]
