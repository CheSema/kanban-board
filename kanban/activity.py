"""A short log of background runs (refresh runs and intake runs) for the Activity panel.

One JSON object per line in cache/activity.jsonl, oldest first:
{"time": ISO UTC, "what": "refresh" | "intake", "card": id or None,
 "result": "ok" | "failed" | "stopped" | "errors", "detail": str, "cost": USD, "reason": str}
The server and 'board intake --now' both write it, so writes hold a lock.

The log is short (KEEP lines), so the cost of the runs is also counted per month in cache/costs.json:
{"YYYY-MM": {"since": the time of the first run counted, "by": {what: {"runs": n, "cost": USD}}}}.
The month is the one of the user's time zone. The cost is what the run reported (`claude -p`).
"""
import fcntl
import json
from datetime import datetime, timezone, tzinfo
from typing import Optional

from kanban.fsutil import atomic_write
from kanban.paths import Paths

KEEP = 200     # lines kept in the file
SHOW = 20      # entries the panel shows
DETAIL_MAX = 1000


def _file(paths: Paths):
    return paths.cache_dir / "activity.jsonl"


def _costs_file(paths: Paths):
    return paths.cache_dir / "costs.json"


def _count(costs: dict, entry: dict, tz: Optional[tzinfo]) -> None:
    """Add one run to the month it ran in (the month of the time zone tz; None: the local one)."""
    try:
        when = datetime.strptime(entry["time"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (KeyError, TypeError, ValueError):
        return   # a line without a time cannot be put into a month
    month = costs.setdefault(when.astimezone(tz).strftime("%Y-%m"), {"since": entry["time"], "by": {}})
    month["since"] = min(month["since"], entry["time"])
    kind = month["by"].setdefault(str(entry.get("what") or "?"), {"runs": 0, "cost": 0.0})
    kind["runs"] += 1
    kind["cost"] += float(entry.get("cost") or 0)


def _costs(paths: Paths, lines: list, tz: Optional[tzinfo]) -> dict:
    """The counts per month; the first time, from what the short log still holds."""
    try:
        return json.loads(_costs_file(paths).read_text(encoding="utf-8"))
    except FileNotFoundError:
        costs = {}
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                _count(costs, entry, tz)
        return costs


def record(paths: Paths, entry: dict, tz: Optional[tzinfo] = None) -> None:
    entry = dict(entry, detail=str(entry.get("detail") or "")[:DETAIL_MAX])
    paths.cache_dir.mkdir(parents=True, exist_ok=True)
    with open(paths.cache_dir / "activity.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            try:
                lines = _file(paths).read_text(encoding="utf-8").splitlines()
            except FileNotFoundError:
                lines = []
            costs = _costs(paths, lines, tz)
            _count(costs, entry, tz)
            atomic_write(_costs_file(paths), json.dumps(costs))
            lines = lines[-(KEEP - 1):] + [json.dumps(entry, ensure_ascii=False)]
            atomic_write(_file(paths), "\n".join(lines) + "\n")
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def month_cost(paths: Paths, now: datetime) -> dict:
    """What the board's own runs cost in the month of `now` (an aware time: its zone says which month):
    {"month": "YYYY-MM", "since": the first run counted or None, "total": USD, "by": {what: {"runs", "cost"}}}."""
    try:
        lines = _file(paths).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        lines = []
    name = now.strftime("%Y-%m")
    month = _costs(paths, lines, now.tzinfo).get(name) or {"since": None, "by": {}}
    return {"month": name, "since": month["since"], "total": sum(k["cost"] for k in month["by"].values()),
            "by": month["by"]}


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
