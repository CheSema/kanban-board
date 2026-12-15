"""A short log of background runs (refresh runs and intake runs) for the Activity panel.

One JSON object per line in cache/activity.jsonl, oldest first:
{"time": ISO UTC, "what": "refresh" | "intake", "card": id or None,
 "result": "ok" | "failed" | "stopped" | "errors", "detail": str, "cost": USD, "reason": str}
The server and 'board intake --now' both write it, so writes hold a lock.
"""
import fcntl
import json

from kanban.fsutil import atomic_write
from kanban.paths import Paths

KEEP = 200     # lines kept in the file
SHOW = 20      # entries the panel shows
DETAIL_MAX = 1000


def _file(paths: Paths):
    return paths.cache_dir / "activity.jsonl"


def record(paths: Paths, entry: dict) -> None:
    entry = dict(entry, detail=str(entry.get("detail") or "")[:DETAIL_MAX])
    paths.cache_dir.mkdir(parents=True, exist_ok=True)
    with open(paths.cache_dir / "activity.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            try:
                lines = _file(paths).read_text(encoding="utf-8").splitlines()
            except FileNotFoundError:
                lines = []
            lines = lines[-(KEEP - 1):] + [json.dumps(entry, ensure_ascii=False)]
            atomic_write(_file(paths), "\n".join(lines) + "\n")
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def recent(paths: Paths, n: int = SHOW) -> list:
    """The last n entries, newest first. A line that is not an entry is shown as such, not hidden."""
    try:
        lines = _file(paths).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    out = []
    for line in reversed(lines[-n:]):
        try:
            entry = json.loads(line)
            if not isinstance(entry, dict):
                raise ValueError
        except ValueError:
            entry = {"time": "", "what": "?", "card": None, "result": "unreadable", "detail": line[:200],
                     "cost": 0.0, "reason": ""}
        out.append(entry)
    return out
