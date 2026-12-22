"""Claude Code background sessions: a session that runs without a terminal tab (`claude --bg`).

The board starts every session this way, and a tab only attaches to it (`claude attach`), so the
session goes on when the tab closes. `claude agents --json --all` lists the sessions and their states;
it is the one source for both.

A background session gets the environment of Claude Code's background service, which is the
environment of the command that started the service. So the board never starts a session from its
server: the tab does it, from a login shell (see attach.py).
"""
import json
import os
import re
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass
from typing import Callable, Optional

from kanban.fsutil import atomic_write
from kanban.paths import Paths

STARTED_RE = re.compile(r"backgrounded · ([0-9a-f]{8})\b")
# What the card shows for a session, from Claude Code's words for it.
STATES = {"working": "working", "busy": "working", "blocked": "waits", "done": "idle", "idle": "idle",
          "stopped": "stopped"}


def default_find_claude() -> Optional[str]:
    found = shutil.which("claude")
    if found:
        return found
    local = os.path.expanduser("~/.local/bin/claude")
    return local if os.access(local, os.X_OK) else None


def run_claude(argv: list, cwd: Optional[str] = None, timeout: float = 60) -> str:
    try:
        # No input: `claude --bg <prompt>` adds what it reads from a pipe to the prompt.
        return subprocess.run(argv, check=True, capture_output=True, text=True, timeout=timeout, cwd=cwd,
                              stdin=subprocess.DEVNULL).stdout
    except subprocess.CalledProcessError as e:
        message = (e.stderr or e.stdout or "").strip() or f"exit status {e.returncode}"
        raise ValueError(f"claude: {message}") from None


@dataclass(frozen=True)
class Listed:
    """A session in Claude Code's list. `short` is the id that `claude attach` takes ("" for a session
    that runs in a plain tab)."""
    session_id: str
    background: bool
    short: str
    state: str   # "working", "waits" (for the user), "idle", "stopped", or "" when Claude Code does not say

    @property
    def closable(self) -> bool:
        """It is in the background and not stopped: `claude stop` has something to do."""
        return self.background and self.state != "stopped"


def _listed(entry: dict) -> Optional[Listed]:
    sid = entry.get("sessionId")
    if not isinstance(sid, str):
        return None
    background = entry.get("kind") == "background"
    # A background session has a state; a session in a plain tab has only busy or idle.
    word = entry.get("state") if background else entry.get("status")
    state = STATES.get(word or "", "")
    if background and state == "working" and entry.get("status") == "idle":
        state = "idle"   # seen for a session that was stopped and opened again: no turn runs
    return Listed(session_id=sid, background=background, short=str(entry.get("id") or "") if background else "",
                  state=state)


class Background:
    LIST_TIMEOUT = 10     # seconds for one reading of the list: every board request waits for it
    LIST_TRIES = 10       # how often `start` looks for its new session in the list
    LIST_WAIT = 0.3       # seconds between two looks

    def __init__(self, find_claude: Callable[[], Optional[str]] = default_find_claude,
                 run: Callable[..., str] = run_claude, sleep: Callable[[float], None] = time.sleep):
        self.find_claude = find_claude
        self.run = run
        self.sleep = sleep

    def _claude(self) -> str:
        path = self.find_claude()
        if not path:
            raise ValueError("claude not found: not on PATH and not in ~/.local/bin")
        return path

    def listing(self) -> dict:
        """Session id -> Listed, for every session Claude Code knows: running in a tab, in the
        background, and background sessions that ended but are not removed."""
        out = self.run([self._claude(), "agents", "--json", "--all"], timeout=self.LIST_TIMEOUT)
        entries = json.loads(out or "[]")
        if not isinstance(entries, list):
            raise ValueError("claude agents --json: not a list")
        found = {}
        for entry in entries:
            listed = _listed(entry) if isinstance(entry, dict) else None
            if listed is not None:
                found[listed.session_id] = listed
        return found

    def start(self, cwd: str, name: str, prompt: Optional[str] = None) -> Listed:
        """Start a new background session in `cwd`. Claude Code chooses its id. With a prompt the
        session starts to work at once; without one it waits for the user."""
        out = self.run([self._claude(), "--bg", "-n", name] + ([prompt] if prompt else []), cwd)
        m = STARTED_RE.search(out)
        if not m:
            raise ValueError(f"claude --bg did not report a session: {out.strip()[:200]}")
        # The session exists now. The list can be a moment behind: look again before giving up, because
        # a session that is not found here runs on with no card and no tab.
        for attempt in range(self.LIST_TRIES):
            if attempt:
                self.sleep(self.LIST_WAIT)
            for listed in self.listing().values():
                if listed.background and listed.short == m.group(1):
                    return listed
        raise ValueError(f"claude --bg started session {m.group(1)}, but claude agents does not list it. "
                         f"It runs without a card: `claude stop {m.group(1)}` stops it")

    def wake(self, cwd: str, session_id: str) -> Listed:
        """Continue a session that does not run, in the background, under the same id."""
        out = self.run([self._claude(), "--bg", "--resume", session_id], cwd)
        listed = self.listing().get(session_id)
        if listed is None or not listed.background:
            # Claude Code starts a copy when the session runs somewhere else: that is not this session.
            raise ValueError(f"claude --bg --resume did not continue {session_id}: {out.strip()[:200]}")
        return listed

    def stop(self, session_id: str) -> bool:
        """Stop a background session. Its conversation stays: `wake` continues it. False: it was stopped."""
        listed = self.listing().get(session_id)
        if listed is None or not listed.background:
            raise ValueError(f"session {session_id} is not in the background")
        if not listed.closable:
            return False
        self.run([self._claude(), "stop", listed.short])
        return True


class Tabs:
    """The iTerm2 tab that is attached to a session: one small file per session, written by the tab
    itself (attach.py). A background session does not know its tab, so the hook and the board read it
    here. The tab can be closed: a reader must be ready for an id that iTerm2 no longer has."""

    def __init__(self, paths: Paths):
        self.dir = paths.cache_dir / "session-tabs"

    def _file(self, session_id: str):
        if str(uuid.UUID(session_id)) != session_id:
            raise ValueError(f"session id {session_id!r} is not a UUID")
        return self.dir / session_id

    def get(self, session_id: str) -> str:
        try:
            return self._file(session_id).read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return ""

    def set(self, session_id: str, iterm_session: str) -> None:
        atomic_write(self._file(session_id), iterm_session)

    def forget(self, session_id: str, iterm_session: str) -> None:
        """The tab is gone. A newer tab of the same session stays."""
        if self.get(session_id) == iterm_session:
            self._file(session_id).unlink(missing_ok=True)

    def forget_tab(self, iterm_session: str) -> None:
        """The tab shows no session any more (it detached, or its session stopped)."""
        if not self.dir.exists():
            return
        for path in self.dir.iterdir():
            try:
                if path.read_text(encoding="utf-8").strip() == iterm_session:
                    path.unlink(missing_ok=True)
            except FileNotFoundError:
                continue
