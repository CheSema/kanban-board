"""The first prompt of a new session: what the session starts to do at once, without the user.

Only a review card has one: the user asks for the same things at the start of every review (the
context, the motivation and the design, an explanation with schemas, the findings as drafts).
The text is `review-prompt.md` in the board home, or the default next to this file. `{pr}` in it is
the source link of the card. Nothing else of the card goes into the text: the title, the body and
the summary can hold text from GitHub, and that text must not become a prompt.
"""
from pathlib import Path
from typing import Optional

from kanban.model import Card, row_of
from kanban.paths import Paths
from kanban.prstatus import is_pr_url

DEFAULT = Path(__file__).resolve().parent / "review_prompt.md"
OWN_NAME = "review-prompt.md"
PLACE = "{pr}"


def has_first_prompt(card: Card) -> bool:
    """A new session of this card starts with a first prompt, unless the user asks for an empty one."""
    return row_of(card.kind) == "review" and bool(card.source) and is_pr_url(card.source)


def first_prompt(paths: Paths, card: Card) -> Optional[str]:
    """The first prompt for a new session of the card, or None: the session waits for the user."""
    if not has_first_prompt(card):
        return None
    own = paths.board_home / OWN_NAME
    source = own if own.exists() else DEFAULT
    text = source.read_text(encoding="utf-8").strip()
    if PLACE not in text:
        raise ValueError(f"{source}: the text has no {PLACE} for the link of the pull request")
    if text.startswith("-"):
        raise ValueError(f"{source}: the text must not start with '-': the command line reads it as an option")
    return text.replace(PLACE, card.source)
