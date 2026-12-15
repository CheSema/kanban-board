"""Session names that match their cards: "<card-id>: <role>".

Claude Code shows the name in the prompt box, the /resume list and the terminal title.
The hook sets it through hookSpecificOutput.sessionTitle and remembers the last name it set
for each session, so a name the user sets with /rename stays until the link or the role changes.
"""
import uuid
from typing import Iterable, Optional

from kanban.fsutil import atomic_write
from kanban.paths import Paths


def session_name(card_id: str, role: str) -> str:
    return f"{card_id}: {' '.join(role.split())}"


def card_for(cards: Iterable, session_id: str):
    """(card, link) of the session's main card, or None when no card links it.

    A session on several cards takes the card it was linked to first; current links come
    before old ones.
    """
    found = [((not s.current, s.linked, card.id), card, s)
             for card in cards for s in card.sessions if s.id == session_id]
    if not found:
        return None
    _, card, link = min(found, key=lambda t: t[0])
    return card, link


def name_for(cards: Iterable, session_id: str) -> Optional[str]:
    """The name of a session from its main card, or None when no card links it.
    An empty role falls back to the card title."""
    found = card_for(cards, session_id)
    if found is None:
        return None
    card, link = found
    return session_name(card.id, link.role if link.role.strip() else card.title)


class AppliedNames:
    """The last name the hook set for each session: one small file per session, so hooks
    of different sessions never write the same file."""

    def __init__(self, paths: Paths):
        self.dir = paths.cache_dir / "session-names"

    def _file(self, session_id: str):
        if str(uuid.UUID(session_id)) != session_id:
            raise ValueError(f"session id {session_id!r} is not a UUID")
        return self.dir / session_id

    def get(self, session_id: str) -> Optional[str]:
        try:
            return self._file(session_id).read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    def set(self, session_id: str, name: str) -> None:
        atomic_write(self._file(session_id), name)
