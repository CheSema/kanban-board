"""Changes to a card. Each function returns a new Card; bad requests raise ValueError."""
import copy
import re
from dataclasses import replace
from datetime import date, datetime, timezone
from typing import Callable, Optional

from kanban.model import FIT_WHY_MAX, FITS, SIDE_STAGES, Card, CardError, SessionLink, stages_of, validate
from kanban.store import ConflictError, Store

SUMMARY_MAX = 2000
SETTABLE = ("title", "kind", "priority", "deadline", "links", "dir", "memory", "body")


def iso_now(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _checked(card: Card) -> Card:
    try:
        validate(card)
    except CardError as e:
        raise ValueError(e.message) from None
    return card


def _copy(card: Card, **changes) -> Card:
    fresh = {"sessions": copy.deepcopy(card.sessions), "links": list(card.links)}
    fresh.update(changes)
    return replace(card, **fresh)


def move(card: Card, stage: str, *, blocked_by: Optional[str] = None,
         deferred_until: Optional[str] = None, deferred_reason: Optional[str] = None) -> Card:
    if stage not in stages_of(card.kind):
        raise ValueError(f"stage {stage!r} is not a stage of kind {card.kind!r}")
    resume = card.resume_stage if card.stage in SIDE_STAGES else card.stage
    if stage == "blocked":
        if not blocked_by:
            raise ValueError("moving to blocked needs 'blocked by'")
        return _checked(_copy(card, stage=stage, blocked_by=blocked_by, resume_stage=resume,
                              deferred_until=None, deferred_reason=None))
    if stage == "deferred":
        return _checked(_copy(card, stage=stage, blocked_by=None, resume_stage=resume,
                              deferred_until=deferred_until or None, deferred_reason=deferred_reason or None))
    return _checked(_copy(card, stage=stage, blocked_by=None, resume_stage=None,
                          deferred_until=None, deferred_reason=None))


def resume(card: Card) -> Card:
    if card.stage not in SIDE_STAGES:
        raise ValueError(f"card is in {card.stage!r}, not blocked or deferred")
    return move(card, card.resume_stage)


def set_waiting(card: Card, what: str, today: date) -> Card:
    if not what:
        raise ValueError("waiting needs a text: what the task waits for")
    since = card.waiting_since if (card.waiting_for == what and card.waiting_since) else today.isoformat()
    return _checked(_copy(card, waiting_for=what, waiting_since=since))


def clear_waiting(card: Card) -> Card:
    return _copy(card, waiting_for=None, waiting_since=None)


def _find(card: Card, session_id: str) -> SessionLink:
    for s in card.sessions:
        if s.id == session_id:
            return s
    raise ValueError(f"session {session_id} is not linked to card {card.id!r}")


def link(card: Card, session_id: str, title: Optional[str], linked_at: str) -> Card:
    """Links a session, or makes an existing link current again. A session without a title
    (None) takes the card title as its role, so its name reads "<card-id>: <card title>"."""
    new = _copy(card)
    for s in new.sessions:
        if s.id == session_id:
            s.current = True
            return _checked(new)
    new.sessions.append(SessionLink(id=session_id, title=title or "(session)", role=title or card.title,
                                    current=True, linked=linked_at))
    return _checked(new)


def unlink(card: Card, session_id: str) -> Card:
    _find(card, session_id)
    return _copy(card, sessions=[copy.deepcopy(s) for s in card.sessions if s.id != session_id])


def set_role(card: Card, session_id: str, role: str) -> Card:
    new = _copy(card)
    _find(new, session_id).role = role
    return new


def set_current(card: Card, session_id: str, current: bool) -> Card:
    new = _copy(card)
    _find(new, session_id).current = current
    return new


def set_fields(card: Card, **fields) -> Card:
    unknown = set(fields) - set(SETTABLE)
    if unknown:
        raise ValueError(f"cannot set {', '.join(sorted(unknown))}")
    if "links" in fields and not (isinstance(fields["links"], list) and all(isinstance(x, str) for x in fields["links"])):
        raise ValueError("links must be a list of URLs")
    for key in ("deadline", "memory"):
        if key in fields and fields[key] == "":
            fields[key] = None
    return _checked(_copy(card, **fields))


def add_link(card: Card, url: str) -> Card:
    """The card with `url` as one more link; a link the card has already is not added twice."""
    if url in card.links:
        return card
    return _checked(_copy(card, links=[*card.links, url]))


def set_source(card: Card, url: Optional[str]) -> Card:
    return _checked(_copy(card, source=url or None))


_NEXT_LINE = re.compile(r"^\s*next(?: step)?:\s*(\S.*)$", re.IGNORECASE)


def _with_next_step(body: str, step: str) -> str:
    """The body with `step` as its next step (the first line). A first line that is a list item or a
    heading is kept: the step goes above it."""
    lines = body.split("\n")
    first = next((i for i, line in enumerate(lines) if line.strip()), None)
    if first is None:
        return step + "\n"
    if lines[first].lstrip().startswith(("- ", "* ", "#")):
        return "\n".join([step, "", *lines[first:]])
    return "\n".join([step, *lines[first + 1:]])


RUN_SUMMARY_MAX = 450          # characters of a summary that a background run writes
RUN_SUMMARY_LINES = (3, 5)
# The lines a run's summary must have, by row of the card: (the first line, another line that must be there).
RUN_SUMMARY_SHAPE = {"work": ("What:", "Open:"), "review": ("What:", "Size:")}
_HASH = re.compile(r"\b(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{7,40}\b")


def run_summary(text: str, row: str) -> str:
    """The summary of a background run, checked: the fixed shape (see refresh_prompt.md), short, no commit
    hash. ValueError says what to fix: the run reads it and writes the summary again. The two characters
    backslash and n count as a line break (a run often writes them inside a quoted shell argument)."""
    lines = [" ".join(line.split()) for line in (text or "").replace("\\n", "\n").split("\n")]
    lines = [line for line in lines if line]
    clean = "\n".join(lines)
    low, high = RUN_SUMMARY_LINES
    first, needed = RUN_SUMMARY_SHAPE[row]
    labels = ", ".join(dict.fromkeys([first, "Done:" if row == "work" else "Decide:", needed, "Next:"]))
    if len(clean) > RUN_SUMMARY_MAX:
        raise ValueError(f"a summary is at most {RUN_SUMMARY_MAX} characters, got {len(clean)}: "
                         f"cut {len(clean) - RUN_SUMMARY_MAX} characters")
    if len(lines) < low:
        raise ValueError(f"write every part on its own line ({labels}): the text has {len(lines)} line(s), "
                         f"it needs {low} to {high}")
    if len(lines) > high:
        raise ValueError(f"a summary has at most {high} lines, got {len(lines)}")
    if not lines[0].startswith(first):
        raise ValueError(f"the first line starts with '{first}'")
    if not any(line.startswith(needed) for line in lines):
        raise ValueError(f"the line '{needed}' is missing")
    if not any(_NEXT_LINE.match(line) for line in lines):
        raise ValueError("the line 'Next: <one command for the user>' is missing")
    found = _HASH.search(clean)
    if found:
        raise ValueError(f"leave out the commit hash {found.group(0)}")
    return clean


def set_summary(card: Card, text: str, by: str, at: str) -> Card:
    """Set the summary. A line "Next: ..." in it is the card's next step: it moves to the first line
    of the body, so the next step has one place and the card shows it once."""
    if not text or not text.strip():
        raise ValueError("a summary needs text")
    if len(text) > SUMMARY_MAX:
        raise ValueError(f"a summary is at most {SUMMARY_MAX} characters, got {len(text)}")
    lines = text.strip().split("\n")
    body = card.body
    for i, line in enumerate(lines):
        m = _NEXT_LINE.match(line)
        if m:
            body = _with_next_step(card.body, " ".join(m.group(1).split()))
            rest = "\n".join(lines[:i] + lines[i + 1:]).strip()
            lines = rest.split("\n") if rest else lines   # a summary needs text: then the line stays too
            break
    return _checked(_copy(card, summary="\n".join(lines), summary_updated=at, summary_by=by, body=body))


def archive(card: Card, outcome: str, on: date) -> Card:
    if card.stage != "done":
        raise ValueError(f"card {card.id!r} is in stage {card.stage!r}: move it to done before archiving")
    if card.archived is not None:
        raise ValueError(f"card {card.id!r} is already archived")
    text = " ".join((outcome or "").split())
    if not text:
        raise ValueError("archiving needs an outcome: what was done, the PRs, what was cleaned up")
    return _checked(_copy(card, archived=on.isoformat(), outcome=text, waiting_for=None, waiting_since=None))


def set_looked(card: Card, key: str) -> Card:
    """Mark what the user saw of the author's answers on a review (moves.look_key)."""
    if card.kind != "review":
        raise ValueError(f"card {card.id!r} is a {card.kind} card: only a review card can be marked as looked at")
    return _checked(_copy(card, looked=key))


def set_fit(card: Card, level: Optional[str], why: str) -> Card:
    """How well a review fits the user; None clears it. Only review cards have a fit."""
    if level is None:
        return _copy(card, fit=None, fit_why=None)
    if card.kind != "review":
        raise ValueError(f"card {card.id!r} is a {card.kind} card: only review cards have a fit")
    if level not in FITS:
        raise ValueError(f"fit must be one of {', '.join(FITS)}, got {level!r}")
    text = " ".join((why or "").split())[:FIT_WHY_MAX] or None
    return _checked(_copy(card, fit=level, fit_why=text))


def set_ci(card: Card, verdict: Optional[str], note: Optional[str], head: Optional[str]) -> Card:
    if verdict is None:
        return _copy(card, ci_verdict=None, ci_note=None, ci_head=None)
    return _checked(_copy(card, ci_verdict=verdict, ci_note=(note or "").strip()[:200] or None, ci_head=head))


def mutate(store: Store, card_id: str, fn: Callable[[Card], Card], now: datetime,
           expected_mtime_ns: Optional[int] = None, by: str = "session", guard_since: Optional[str] = None):
    card, mtime = store.load(card_id)
    if expected_mtime_ns is not None and expected_mtime_ns != mtime:
        raise ConflictError(f"card {card_id!r} changed since it was loaded")
    if guard_since is not None and card.updated > guard_since and card.updated_by not in ("refresher", "board"):
        # A refresh run must not overwrite what the user or a session changed while it ran.
        raise ConflictError("card changed during the refresh")
    new = fn(card)
    new.updated = iso_now(now)
    new.updated_by = by
    return new, store.save(new, mtime)
