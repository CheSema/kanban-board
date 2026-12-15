"""Opens Claude sessions in iTerm2 tabs through the it2 command line.

The tab runs an interactive login zsh, so Claude gets the same environment as a tab
the user opens by hand (~/.zshrc included), and `claude` is called by its absolute
path, found when the board starts the tab.
"""
import json
import os
import shlex
import shutil
import subprocess
import uuid
from typing import Callable, Optional

from kanban.live import LiveRecord
from kanban.model import Card
from kanban.naming import session_name
from kanban.sessions import SessionInfo

IT2 = os.path.expanduser("~/.config/iterm2/it2")   # iTerm2's command line tool


def run_checked(argv: list) -> None:
    try:
        subprocess.run(argv, check=True, capture_output=True, text=True, timeout=15)
    except subprocess.CalledProcessError as e:
        message = (e.stderr or e.stdout or "").strip() or f"exit status {e.returncode}"
        raise ValueError(f"{os.path.basename(argv[0])}: {message}") from None


def list_iterm_windows() -> list:
    out = subprocess.run([IT2, "window", "list", "--json"], check=True, capture_output=True, text=True,
                         timeout=15).stdout
    return json.loads(out or "[]")


def default_find_claude() -> Optional[str]:
    found = shutil.which("claude")
    if found:
        return found
    local = os.path.expanduser("~/.local/bin/claude")
    return local if os.access(local, os.X_OK) else None




def _check_uuid(session_id: str) -> None:
    try:
        uuid.UUID(session_id)
    except (ValueError, TypeError, AttributeError):
        raise ValueError(f"invalid session id {session_id!r}") from None


class Launcher:
    def __init__(self, run: Callable[[list], None] = run_checked,
                 find_claude: Callable[[], Optional[str]] = default_find_claude,
                 list_windows: Callable[[], list] = list_iterm_windows):
        self.run = run
        self.find_claude = find_claude
        self.list_windows = list_windows

    def _tab(self, shell_command: str) -> list:
        # iTerm2 has no "current window" while another app is in front, so name one:
        # the window with the most tabs, or a new window when none is open.
        command = "/bin/zsh -ilc " + shlex.quote(shell_command)
        windows = self.list_windows()
        if not windows:
            return [IT2, "window", "new", "--command", command]
        target = max(windows, key=lambda w: w.get("tabs", 0))
        return [IT2, "tab", "new", "--window", target["id"], "--command", command]

    def _claude(self) -> str:
        path = self.find_claude()
        if not path:
            raise ValueError("claude not found: not on PATH and not in ~/.local/bin")
        return path

    def open_session(self, session_id: str, info: Optional[SessionInfo], live: Optional[LiveRecord],
                     is_live: bool) -> str:
        """Focus the session's tab, or resume it in a new tab (the board hook names the tab after the card)."""
        _check_uuid(session_id)
        if is_live:
            if live is None or ":" not in live.iterm_session_id:
                raise ValueError("session is open in a terminal the board cannot focus")
            self.run([IT2, "session", "focus", live.iterm_session_id.split(":", 1)[1]])
            return "focused"
        if info is None:
            raise ValueError("session expired: its file was removed by Claude Code")
        claude = self._claude()
        self.run(self._tab(f"cd {shlex.quote(info.cwd)} && exec {shlex.quote(claude)} --resume {session_id}"))
        return "resumed"

    def new_session(self, card: Card, session_id: str) -> None:
        _check_uuid(session_id)
        claude = self._claude()
        name = session_name(card.id, card.title)
        self.run(self._tab(f"cd {shlex.quote(card.dir)} && exec {shlex.quote(claude)} --session-id {session_id} "
                           f"-n {shlex.quote(name)}"))   # the card brief comes from the board hook
