"""Explicit records of open Claude sessions, written by the SessionStart/SessionEnd hooks.

A record says a session started in a Claude process and an iTerm2 tab. It is live only
while that process runs and Claude's own file ~/.claude/sessions/<pid>.json still names
the session. A record that fails these checks is stale and is reported, never guessed away.
"""
import json
import os
import uuid
from dataclasses import asdict, dataclass
from typing import Callable, Optional

from kanban.fsutil import atomic_write
from kanban.paths import Paths


@dataclass
class LiveRecord:
    session_id: str
    cwd: str
    iterm_session_id: str
    pid: int
    started: str
    ended_by_clear: bool = False


def default_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class LiveRegistry:
    def __init__(self, paths: Paths, pid_alive: Callable[[int], bool] = default_pid_alive):
        self.paths = paths
        self.pid_alive = pid_alive

    def _path(self, session_id: str):
        try:
            uuid.UUID(session_id)
        except (ValueError, TypeError, AttributeError):
            raise ValueError(f"invalid session id {session_id!r}") from None
        return self.paths.live_dir / f"{session_id}.json"

    def _write(self, rec: LiveRecord) -> None:
        atomic_write(self._path(rec.session_id), json.dumps(asdict(rec)))

    def get(self, session_id: str) -> Optional[LiveRecord]:
        try:
            return LiveRecord(**json.loads(self._path(session_id).read_text(encoding="utf-8")))
        except FileNotFoundError:
            return None

    def records(self) -> list:
        out = []
        if not self.paths.live_dir.exists():
            return out
        for path in sorted(self.paths.live_dir.glob("*.json")):
            try:
                out.append(LiveRecord(**json.loads(path.read_text(encoding="utf-8"))))
            except FileNotFoundError:
                continue
        return out

    def _claude_names(self, rec: LiveRecord) -> bool:
        try:
            data = json.loads((self.paths.claude_sessions_dir / f"{rec.pid}.json").read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return False
        return data.get("sessionId") == rec.session_id

    def _is_live_record(self, rec: LiveRecord) -> bool:
        return not rec.ended_by_clear and self.pid_alive(rec.pid) and self._claude_names(rec)

    def is_live(self, session_id: str) -> bool:
        rec = self.get(session_id)
        return rec is not None and self._is_live_record(rec)

    def stale_records(self) -> list:
        return [r for r in self.records()
                if (r.ended_by_clear and not self.pid_alive(r.pid))
                or (not r.ended_by_clear and not self._is_live_record(r))]

    def start(self, rec: LiveRecord) -> None:
        self._path(rec.session_id)
        if rec.iterm_session_id:
            for old in self.records():
                if old.iterm_session_id == rec.iterm_session_id and old.session_id != rec.session_id \
                        and not old.ended_by_clear and not self._is_live_record(old):
                    self._path(old.session_id).unlink(missing_ok=True)
        self._write(rec)

    def end(self, session_id: str, reason: str, pid: int = 0) -> None:
        """The session's process `pid` ended (0: unknown). A record that another process of the same
        session wrote stays: a session resumed in a new tab starts before its old process has ended."""
        rec = self.get(session_id)
        if rec is None or (pid and rec.pid and rec.pid != pid):
            return
        if reason == "clear":
            rec.ended_by_clear = True
            self._write(rec)
        else:
            self._path(session_id).unlink(missing_ok=True)

    def take_cleared(self, pid: int) -> Optional[LiveRecord]:
        cleared = [r for r in self.records() if r.ended_by_clear and r.pid == pid]
        if not cleared:
            return None
        rec = max(cleared, key=lambda r: r.started)
        self._path(rec.session_id).unlink(missing_ok=True)
        return rec

    def running_sessions(self) -> dict:
        """Session ID -> PID for every running Claude process, from Claude's own session files.

        Covers sessions that started before the hooks were installed, so the board
        never resumes a session that is open in another tab.
        """
        out = {}
        if not self.paths.claude_sessions_dir.exists():
            return out
        for path in self.paths.claude_sessions_dir.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (FileNotFoundError, ValueError):
                continue
            pid, sid = data.get("pid"), data.get("sessionId")
            if isinstance(pid, int) and isinstance(sid, str) and self.pid_alive(pid):
                out[sid] = pid
        return out

    def claude_running(self, session_id: str) -> Optional[int]:
        return self.running_sessions().get(session_id)

    LAUNCH_TTL_SECONDS = 30

    def _launch_marker(self, session_id: str):
        return self._path(session_id).with_suffix(".launching")

    def claim_launch(self, session_id: str, now: float) -> bool:
        """Claim the right to start a process on this session; False while another start is in flight.

        Between the click and the moment Claude writes its own session file, the session does not
        look live; this marker closes that window for every process (web, TUI, CLI).
        """
        marker = self._launch_marker(session_id)
        marker.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                try:
                    claimed = float(marker.read_text(encoding="utf-8") or 0)
                except (FileNotFoundError, ValueError):
                    claimed = 0.0
                if now - claimed <= self.LAUNCH_TTL_SECONDS:
                    return False
                marker.unlink(missing_ok=True)  # expired claim: remove it, then race for a fresh one
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(repr(now))
            return True
        return False

    def release_launch(self, session_id: str) -> None:
        self._launch_marker(session_id).unlink(missing_ok=True)

    def forget_stale(self) -> int:
        """Remove records whose Claude process is gone (evidence, not a guess); return how many."""
        removed = 0
        for rec in self.records():
            if not self.pid_alive(rec.pid):
                self._path(rec.session_id).unlink(missing_ok=True)
                removed += 1
        return removed
