"""Opens Claude sessions in iTerm2 tabs through the it2 command line.

A session runs in the background (background.py); a tab only attaches to it. The tab runs an
interactive login zsh with `board attach` (attach.py), so Claude gets the same environment as a tab
the user opens by hand (~/.zshrc included). The session goes on when the tab closes.
"""
import json
import os
import shlex
import subprocess
import uuid
from typing import Callable, Optional

from kanban.background import Listed
from kanban.live import LiveRecord
from kanban.model import Card
from kanban.sessions import SessionInfo

IT2 = os.path.expanduser("~/.config/iterm2/it2")   # iTerm2's command line tool
BOARD = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "board")


def run_checked(argv: list) -> None:
    try:
        subprocess.run(argv, check=True, capture_output=True, text=True, timeout=15)
    except subprocess.CalledProcessError as e:
        message = (e.stderr or e.stdout or "").strip() or f"exit status {e.returncode}"
        raise ValueError(f"{os.path.basename(argv[0])}: {message}") from None
    except (OSError, subprocess.TimeoutExpired) as e:   # the tool is missing, or iTerm2 does not answer
        raise ValueError(f"{os.path.basename(argv[0])}: {e}") from None


def list_iterm_windows() -> list:
    out = subprocess.run([IT2, "window", "list", "--json"], check=True, capture_output=True, text=True,
                         timeout=15).stdout
    return json.loads(out or "[]")


def iterm_tab_exists(iterm_session: str) -> bool:
    """Asks iTerm2 for a variable of the session. `it2 session list` does not serve here: it names only
    the member of a workgroup that is in front, and the chat is not in front while the user reads the card.
    ValueError: iTerm2 did not answer, so nobody knows; "no" would open a second tab on the session."""
    try:
        return subprocess.run([IT2, "session", "get-var", "session.name", "--session", iterm_session],
                              capture_output=True, timeout=15).returncode == 0
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ValueError(f"it2: {e}") from None


def _check_uuid(session_id: str) -> None:
    """Only the canonical form: `uuid.UUID` also takes braces, a `urn:` prefix and spaces around the id,
    and the id goes into a shell command."""
    try:
        canonical = str(uuid.UUID(session_id)) == session_id
    except (ValueError, TypeError, AttributeError):
        canonical = False
    if not canonical:
        raise ValueError(f"invalid session id {session_id!r}")


class Launcher:
    def __init__(self, run: Callable[[list], None] = run_checked,
                 list_windows: Callable[[], list] = list_iterm_windows,
                 tab_exists: Callable[[str], bool] = iterm_tab_exists):
        self.run = run
        self.list_windows = list_windows
        self.tab_exists = tab_exists

    def _tab(self, shell_command: str) -> list:
        # iTerm2 has no "current window" while another app is in front, so name one:
        # the window with the most tabs, or a new window when none is open.
        command = "/bin/zsh -ilc " + shlex.quote(shell_command)
        windows = self.list_windows()
        if not windows:
            return [IT2, "window", "new", "--command", command]
        target = max(windows, key=lambda w: w.get("tabs", 0))
        return [IT2, "tab", "new", "--window", target["id"], "--command", command]

    def _attach(self, cwd: str, what: str) -> list:
        """A new tab that runs `board attach`: it starts or wakes the session, then attaches to it.
        When the tab shows the session no more (it detached, the session stopped), `board detached`
        takes the tab off the record, so "Open session" does not focus a tab with only a shell."""
        go = f"cd {shlex.quote(cwd)} && " if cwd else ""
        board = shlex.quote(BOARD)
        return self._tab(f"{go}{board} attach {what}; {board} detached")

    def close_tab(self, iterm_session: str) -> None:
        self.run([IT2, "session", "close", "--force", "--session", iterm_session])

    def open_session(self, session_id: str, info: Optional[SessionInfo], live: Optional[LiveRecord],
                     is_live: bool, listed: Optional[Listed] = None, tab: str = "") -> str:
        """Bring the session to the user: focus the tab that shows it, or attach a new tab to it.
        `listed`: the session in Claude Code's list; `tab`: the tab that last attached to it."""
        _check_uuid(session_id)
        if listed is not None and listed.background:
            if tab and self.tab_exists(tab):
                self.run([IT2, "session", "focus", tab])
                return "focused"
            self.run(self._attach(info.cwd if info else "", shlex.quote(session_id)))
            return "attached"
        if is_live:   # it runs in a plain tab, not in the background
            if live is None or ":" not in live.iterm_session_id:
                raise ValueError("session is open in a terminal the board cannot focus")
            self.run([IT2, "session", "focus", live.iterm_session_id.split(":", 1)[1]])
            return "focused"
        if info is None:
            raise ValueError("session expired: its file was removed by Claude Code")
        self.run(self._attach(info.cwd, shlex.quote(session_id)))   # the tab continues it in the background
        return "resumed"

    def new_session(self, card: Card, empty: bool = False) -> None:
        """A new tab that starts a background session for the card and links it (the card brief comes
        from the board hook). `empty`: without the first prompt that a review card has."""
        self.run(self._attach(card.dir, f"--card {shlex.quote(card.id)}" + (" --empty" if empty else "")))
