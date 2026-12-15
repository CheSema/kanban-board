"""Index of Claude Code session files: title, directory, PR links, last activity.

The title is the one Claude Code generates; the name is the one set by /rename, -n or the
board hook. Links take the title as their role, so a role never repeats a board name.

Files are read incrementally: only bytes added since the last refresh are parsed,
and a last line without a newline waits for the next refresh.
"""
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from kanban.fsutil import atomic_write
from kanban.paths import Paths


@dataclass(frozen=True)
class SessionInfo:
    id: str
    cwd: str
    title: str
    last_activity: float
    pr_urls: frozenset
    path: Path
    name: str = ""


@dataclass
class _FileState:
    inode: int
    offset: int = 0
    mtime: float = 0.0
    cwd: str = ""
    title: str = ""
    custom_title: str = ""
    pr_urls: list = field(default_factory=list)
    bad_lines: int = 0


class SessionIndex:
    def __init__(self, paths: Paths):
        self.paths = paths
        self.bytes_read = 0
        self._states = self._load_cache()
        self._infos = {}

    @property
    def _cache_file(self) -> Path:
        return self.paths.cache_dir / "sessions.json"

    def _load_cache(self) -> dict:
        try:
            raw = json.loads(self._cache_file.read_text(encoding="utf-8"))
            return {path: _FileState(**state) for path, state in raw.items()}
        except (FileNotFoundError, ValueError, TypeError):
            return {}

    def _save_cache(self) -> None:
        atomic_write(self._cache_file, json.dumps({p: s.__dict__ for p, s in self._states.items()}))

    @property
    def bad_lines(self) -> int:
        return sum(s.bad_lines for s in self._states.values())

    def _read_new(self, path: Path, state: _FileState) -> None:
        with open(path, "rb") as f:
            f.seek(state.offset)
            data = f.read()
        end = data.rfind(b"\n")
        if end < 0:
            return
        chunk = data[:end + 1]
        self.bytes_read += len(chunk)
        state.offset += len(chunk)
        for line in chunk.splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                state.bad_lines += 1
                continue
            if not isinstance(rec, dict):
                state.bad_lines += 1
                continue
            if not state.cwd and isinstance(rec.get("cwd"), str):
                state.cwd = rec["cwd"]
            kind = rec.get("type")
            if kind == "ai-title" and isinstance(rec.get("aiTitle"), str):
                state.title = rec["aiTitle"]
            elif kind == "custom-title" and isinstance(rec.get("customTitle"), str):
                state.custom_title = rec["customTitle"]
            elif kind == "pr-link" and isinstance(rec.get("prUrl"), str) and rec["prUrl"] not in state.pr_urls:
                state.pr_urls.append(rec["prUrl"])

    def refresh(self) -> dict:
        seen = {}
        changed = False
        for path in self.paths.projects_dir.glob("*/*.jsonl"):
            key = str(path)
            try:
                st = path.stat()
            except FileNotFoundError:
                continue
            state = self._states.get(key)
            if state is None or state.inode != st.st_ino or st.st_size < state.offset:
                state = _FileState(inode=st.st_ino)
                changed = True
            if st.st_size > state.offset:
                self._read_new(path, state)
                changed = True
            if state.mtime != st.st_mtime:
                state.mtime = st.st_mtime
                changed = True
            seen[key] = state
        if set(seen) != set(self._states):
            changed = True
        self._states = seen
        if changed:
            self._save_cache()
        self._infos = {
            Path(p).stem: SessionInfo(id=Path(p).stem, cwd=s.cwd, title=s.title, last_activity=s.mtime,
                                      pr_urls=frozenset(s.pr_urls), path=Path(p), name=s.custom_title)
            for p, s in self._states.items()
        }
        return dict(self._infos)

    def get(self, session_id: str) -> Optional[SessionInfo]:
        return self._infos.get(session_id)
