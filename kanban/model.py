"""Card data model, stages and validation rules."""
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

# "new": found by the daily intake, not looked at yet (user, 2026-12-14).
WORK_STAGES = ("new", "backlog", "investigate", "design", "code", "pr", "review", "merge-queue", "backports", "watch",
               "done")
# "taken": a suggested review that a colleague reviewed first (user, 2026-12-14 and 2026-12-15).
REVIEW_STAGES = ("new", "to-review", "reviewing", "findings-drafted", "posted", "merge-queue", "done", "taken")
SIDE_STAGES = ("blocked", "deferred")
KINDS = ("fix", "feature", "crash", "review", "incident", "escalation", "security")
# P0 most urgent, every urgent security issue; P1 low-emergency security, crashes, issues needing more
# attention; P2 default; P3 better to do; P4 maybe some time (user, 2026-12-14).
PRIORITIES = ("P0", "P1", "P2", "P3", "P4")
DEFAULT_PRIORITY = "P2"
UPDATERS = ("session", "refresher", "web", "board")   # board: a move the board made by itself, from facts of GitHub
ORIGINS = ("suggested",)
# How well a review fits the user, judged by the refresher from the PR and the user's areas:
# must = the user has to review it, best = core of the user's expert areas, ok = in the areas but
# others can review it as well, no = not for the user.
FITS = ("must", "best", "ok", "no")
FIT_WHY_MAX = 200


class CardError(Exception):
    """A card that cannot be read or does not follow the rules."""

    def __init__(self, card_id: str, message: str):
        super().__init__(f"{card_id}: {message}")
        self.card_id = card_id
        self.message = message


@dataclass
class SessionLink:
    id: str
    title: str
    role: str
    current: bool = True
    linked: str = ""


@dataclass
class Card:
    id: str
    title: str
    kind: str
    stage: str
    priority: str
    dir: str
    links: list
    sessions: list
    created: str
    updated: str
    body: str
    waiting_for: Optional[str] = None
    waiting_since: Optional[str] = None
    blocked_by: Optional[str] = None
    deferred_until: Optional[str] = None
    deferred_reason: Optional[str] = None
    resume_stage: Optional[str] = None
    deadline: Optional[str] = None
    memory: Optional[str] = None
    source: Optional[str] = None
    summary: Optional[str] = None
    summary_updated: Optional[str] = None
    summary_by: Optional[str] = None
    updated_by: Optional[str] = None
    ci_verdict: Optional[str] = None   # related | unrelated: a judgment of the current CI failure
    ci_note: Optional[str] = None
    ci_head: Optional[str] = None      # 'head:failed-count' of the failing PRs the verdict is about
    origin: Optional[str] = None     # "suggested": found by the review search, not requested from the user
    fit: Optional[str] = None        # review cards: one of FITS
    fit_why: Optional[str] = None
    looked: Optional[str] = None       # review cards: what the user saw of the author's answers (moves.look_key)
    archived: Optional[str] = None   # date the card was archived
    outcome: Optional[str] = None    # the annotation written when it was archived


def row_of(kind: str) -> str:
    return "review" if kind == "review" else "work"


def row_stages(kind: str) -> tuple:
    return REVIEW_STAGES if row_of(kind) == "review" else WORK_STAGES


def next_step(body: str) -> str:
    """The next step of a card: the first line of its body with text (a list item without its box)."""
    for line in (body or "").splitlines():
        line = line.strip()
        if line:
            for prefix in ("- [ ] ", "- [x] ", "- [X] "):
                if line.startswith(prefix):
                    return line[len(prefix):]
            return line
    return ""


def stages_of(kind: str) -> tuple:
    return row_stages(kind) + SIDE_STAGES


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_LINK_RE = re.compile(r"^https?://[^\s/]+\S*$")


def _check_date(card: Card, name: str) -> None:
    value = getattr(card, name)
    if value is None:
        return
    try:
        if not _DATE_RE.match(value):
            raise ValueError
        date.fromisoformat(value)
    except ValueError:
        raise CardError(card.id, f"{name} must be a date YYYY-MM-DD, got {value!r}") from None


def validate(card: Card) -> None:
    """Raise CardError when the card breaks a rule."""
    if not card.title or "\n" in card.title:
        raise CardError(card.id, "title must be one non-empty line")
    if card.kind not in KINDS:
        raise CardError(card.id, f"kind must be one of {', '.join(KINDS)}, got {card.kind!r}")
    if card.priority not in PRIORITIES:
        raise CardError(card.id, f"priority must be one of {', '.join(PRIORITIES)}, got {card.priority!r}")
    if card.stage not in stages_of(card.kind):
        raise CardError(card.id, f"stage {card.stage!r} is not a stage of kind {card.kind!r}")
    if card.stage == "blocked" and not card.blocked_by:
        raise CardError(card.id, "stage blocked requires blocked_by")
    if card.stage in SIDE_STAGES and not card.resume_stage:
        raise CardError(card.id, f"stage {card.stage} requires resume_stage")
    if card.resume_stage is not None and card.resume_stage not in row_stages(card.kind):
        raise CardError(card.id, f"resume_stage {card.resume_stage!r} is not a row stage of kind {card.kind!r}")
    for name in ("deadline", "deferred_until", "waiting_since", "archived"):
        _check_date(card, name)
    if card.origin is not None and card.origin not in ORIGINS:
        raise CardError(card.id, f"origin must be one of {', '.join(ORIGINS)}, got {card.origin!r}")
    if card.archived is not None and card.stage != "done":
        raise CardError(card.id, "only a done card can be archived")
    if (card.archived is None) != (card.outcome is None):
        raise CardError(card.id, "archived and outcome go together")
    if card.source is not None and not _LINK_RE.match(card.source):
        raise CardError(card.id, f"source {card.source!r} is not an http(s) URL")
    if card.fit is not None and card.fit not in FITS:
        raise CardError(card.id, f"fit must be one of {', '.join(FITS)}, got {card.fit!r}")
    if card.fit is None and card.fit_why is not None:
        raise CardError(card.id, "fit_why needs fit")
    if card.fit_why is not None and len(card.fit_why) > FIT_WHY_MAX:
        raise CardError(card.id, f"fit_why is longer than {FIT_WHY_MAX} characters")
    if card.ci_verdict is not None and card.ci_verdict not in ("related", "unrelated"):
        raise CardError(card.id, f"ci_verdict must be related or unrelated, got {card.ci_verdict!r}")
    if card.summary is not None and card.summary_updated is None:
        raise CardError(card.id, "summary needs summary_updated")
    for name in ("summary_by", "updated_by"):
        value = getattr(card, name)
        if value is not None and value not in UPDATERS:
            raise CardError(card.id, f"{name} must be one of {', '.join(UPDATERS)}, got {value!r}")
    times = ["created", "updated"] + (["summary_updated"] if card.summary_updated is not None else [])
    for name in times:
        value = getattr(card, name)
        try:
            datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
        except (ValueError, TypeError):
            raise CardError(card.id, f"{name} must be a UTC time YYYY-MM-DDTHH:MM:SSZ, got {value!r}") from None
    for link in card.links:
        # Only web links: a javascript: or data: link would run script in the board page.
        if not _LINK_RE.match(link):
            raise CardError(card.id, f"link {link!r} is not an http(s) URL")
    seen = set()
    for s in card.sessions:
        try:
            uuid.UUID(s.id)
        except ValueError:
            raise CardError(card.id, f"session id {s.id!r} is not a UUID") from None
        if s.id in seen:
            raise CardError(card.id, f"session {s.id} is linked twice")
        seen.add(s.id)
