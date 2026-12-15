"""Card files on disk: load, validate, and write with conflict detection.

Board cards live in cards/; archived cards move to archive/ and leave the board. An archived
card keeps its id: a new card cannot take it.
"""
import fcntl
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field

from kanban import cardfile, journal
from kanban.model import Card, CardError, validate
from kanban.paths import Paths

CARD_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


class ConflictError(Exception):
    """The card file changed since it was read, or already exists on create."""


@dataclass
class LoadResult:
    cards: list = field(default_factory=list)   # list of (Card, mtime_ns)
    errors: list = field(default_factory=list)  # list of CardError


def check_id(card_id: str) -> str:
    if not isinstance(card_id, str) or not CARD_ID_RE.match(card_id):
        raise ValueError(f"invalid card id {card_id!r}: use a-z, 0-9 and '-', at most 64 characters")
    return card_id


class Store:
    def __init__(self, paths: Paths):
        self.paths = paths
        self._archived_cache = (None, frozenset())   # (archive dir mtime_ns, session ids)

    def _path(self, card_id: str):
        return self.paths.cards_dir / f"{check_id(card_id)}.md"

    def _archived_path(self, card_id: str):
        return self.paths.archive_dir / f"{check_id(card_id)}.md"

    @contextmanager
    def _locked(self):
        self.paths.cards_dir.mkdir(parents=True, exist_ok=True)
        with open(self.paths.cards_dir / ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def exists(self, card_id: str) -> bool:
        return self._path(card_id).exists()

    def taken(self, card_id: str) -> bool:
        """The id belongs to a card on the board or in the archive: a new card cannot use it."""
        return self._path(card_id).exists() or self._archived_path(card_id).exists()

    def load(self, card_id: str):
        return self._load_file(self._path(card_id), card_id)

    def load_archived(self, card_id: str):
        return self._load_file(self._archived_path(card_id), card_id)

    def file_of(self, card_id: str):
        """The file of a board card, else of an archived card."""
        for path in (self._path(card_id), self._archived_path(card_id)):
            if path.exists():
                return path
        raise ValueError(f"no card {card_id!r}")

    def _load_file(self, path, card_id: str):
        try:
            mtime = path.stat().st_mtime_ns
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise ValueError(f"no card {card_id!r}") from None
        except UnicodeDecodeError as e:
            raise CardError(card_id, f"file is not UTF-8: {e}") from None
        except OSError as e:
            raise CardError(card_id, f"cannot read the card file: {e.strerror or e}") from None
        return cardfile.parse(text, card_id), mtime

    def load_all(self) -> LoadResult:
        result = LoadResult()
        if not self.paths.cards_dir.exists():
            return result
        for path in sorted(self.paths.cards_dir.glob("*.md")):
            card_id = path.stem
            if not CARD_ID_RE.match(card_id):
                result.errors.append(CardError(card_id, "file name is not a valid card id"))
                continue
            try:
                result.cards.append(self.load(card_id))
            except CardError as e:
                result.errors.append(e)
            except ValueError:
                continue  # removed between glob and read
        return result

    def load_all_archived(self) -> LoadResult:
        result = LoadResult()
        if not self.paths.archive_dir.exists():
            return result
        for path in sorted(self.paths.archive_dir.glob("*.md")):
            if not CARD_ID_RE.match(path.stem):
                continue
            try:
                result.cards.append(self.load_archived(path.stem))
            except CardError as e:
                result.errors.append(e)
            except ValueError:
                continue
        return result

    def archived_session_ids(self) -> frozenset:
        """Sessions linked to archived cards: they are not 'unlinked'. Cached by the directory mtime."""
        try:
            mtime = self.paths.archive_dir.stat().st_mtime_ns
        except FileNotFoundError:
            return frozenset()
        if self._archived_cache[0] != mtime:
            ids = frozenset(s.id for c, _ in self.load_all_archived().cards for s in c.sessions)
            self._archived_cache = (mtime, ids)
        return self._archived_cache[1]

    def archive(self, card: Card, expected_mtime_ns: int) -> None:
        """Move a card, already marked archived, from the board to the archive."""
        if card.archived is None:
            raise ValueError(f"card {card.id!r} is not marked archived")
        path, target = self._path(card.id), self._archived_path(card.id)
        validate(card)
        text = cardfile.serialize(card)
        with self._locked():
            try:
                current = path.stat().st_mtime_ns
            except FileNotFoundError:
                raise ConflictError(f"card {card.id!r} was removed since it was loaded") from None
            if current != expected_mtime_ns:
                raise ConflictError(f"card {card.id!r} changed since it was loaded")
            if target.exists():
                raise ConflictError(f"card {card.id!r} is already in the archive")
            target.parent.mkdir(parents=True, exist_ok=True)
            old = self._old_card(path, card.id)
            tmp = target.with_name(target.name + ".tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, target)
            path.unlink()
            if old is not None:
                journal.record_card(self.paths, old, card)

    def _old_card(self, path, card_id: str):
        """The card as it is on disk, for the journal (None: the file is not a valid card; the
        write that repairs it is then not journaled)."""
        try:
            return self._load_file(path, card_id)[0]
        except (CardError, ValueError, OSError):
            return None

    def save(self, card: Card, expected_mtime_ns) -> int:
        path = self._path(card.id)
        validate(card)
        text = cardfile.serialize(card)
        with self._locked():
            if expected_mtime_ns is None:
                if path.exists():
                    raise ConflictError(f"card {card.id!r} already exists")
                if self._archived_path(card.id).exists():
                    raise ConflictError(f"card id {card.id!r} belongs to an archived card")
            else:
                try:
                    current = path.stat().st_mtime_ns
                except FileNotFoundError:
                    raise ConflictError(f"card {card.id!r} was removed since it was loaded") from None
                if current != expected_mtime_ns:
                    raise ConflictError(f"card {card.id!r} changed since it was loaded")
            old = None if expected_mtime_ns is None else self._old_card(path, card.id)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, path)
            if old is not None or expected_mtime_ns is None:
                journal.record_card(self.paths, old, card)
            return path.stat().st_mtime_ns

    def new_id(self, title: str) -> str:
        base = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:56].strip("-") or "card"
        candidate, n = base, 1
        while self.taken(candidate):
            n += 1
            candidate = f"{base}-{n}"
        return candidate
