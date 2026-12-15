"""Every file location of the board, in one place, so tests can redirect them."""
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Paths:
    board_home: Path
    claude_home: Path

    @classmethod
    def default(cls) -> "Paths":
        board = os.environ.get("KANBAN_BOARD_HOME") or "~/.orch/brain/board"
        claude = os.environ.get("KANBAN_CLAUDE_HOME") or "~/.claude"
        return cls(Path(board).expanduser(), Path(claude).expanduser())

    @property
    def cards_dir(self) -> Path:
        return self.board_home / "cards"

    @property
    def archive_dir(self) -> Path:
        """Archived cards: done, cleaned up, and off the board."""
        return self.board_home / "archive"

    @property
    def archive_log(self) -> Path:
        """The brain's archive.md: one dated line per archived card."""
        return self.board_home.parent / "archive.md"

    @property
    def review_interests(self) -> Path:
        """The user's review scopes (component labels); local, not in the repository."""
        return self.board_home / "review-interests.json"

    @property
    def live_dir(self) -> Path:
        return self.board_home / "live"

    @property
    def cache_dir(self) -> Path:
        return self.board_home / "cache"

    @property
    def hook_log(self) -> Path:
        return self.board_home / "hook.log"

    @property
    def server_log(self) -> Path:
        return self.board_home / "server.log"

    @property
    def projects_dir(self) -> Path:
        return self.claude_home / "projects"

    @property
    def claude_sessions_dir(self) -> Path:
        return self.claude_home / "sessions"
