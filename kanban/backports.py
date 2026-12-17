"""Backports of a merged PR: the bot's cherry-pick and backport PRs, found on GitHub and cached.

For every release the bot opens a cherry-pick PR (head `cherrypick/<release>/<N>`); when it merges
(at once without conflicts, else after someone resolves them), a backport PR follows (head
`backport/<release>/<N>`) into the release branch. The pattern of these head branches is in the
config (backport_head). One `gh pr list` per merged PR finds them all with their checks.
"""
import json
import re
import subprocess
import threading
from typing import Callable, Iterable, Optional

from kanban import config
from kanban.fsutil import atomic_write
from kanban.paths import Paths
from kanban.prstatus import _PR_PARTS, _check_counts, _checks, gh_json

TTL = 600
TTL_SLOW = 6 * 3600   # PRs of done cards


class BackportCache:
    def __init__(self, paths: Paths, run_gh: Callable[[list], str] = gh_json, ttl: float = TTL):
        self.paths, self.run_gh, self.ttl = paths, run_gh, ttl
        self.errors = {}
        self._lock = threading.Lock()
        self._entries = self._load()   # {origin PR url: {"fetched": time, "prs": [entry, ...]}}

    @property
    def _file(self):
        return self.paths.cache_dir / "backports.json"

    def _load(self) -> dict:
        try:
            return json.loads(self._file.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return {}

    def cached(self, origin: str) -> Optional[list]:
        """The backport and cherry-pick PRs of a merged PR, or None when they were never read."""
        entry = self._entries.get(origin.rstrip("/"))
        return None if entry is None else entry["prs"]

    def _read(self, origin: str) -> list:
        owner, name, number = _PR_PARTS.match(origin).groups()
        found = json.loads(self.run_gh(["pr", "list", "--repo", f"{owner}/{name}", "--state", "all",
                                        "--search", f"{number} in:title", "--limit", "100",
                                        "--json", "number,url,state,headRefName,statusCheckRollup"]))
        head = re.compile(config.get().backport_head)
        prs = []
        for raw in found:
            m = head.match(raw.get("headRefName") or "")
            if not m or m.group(3) != number:
                continue   # a title that only contains the number
            rollup = raw.get("statusCheckRollup") or []
            total, pending, failed = _check_counts(rollup)
            prs.append({"url": raw["url"], "number": raw["number"], "kind": m.group(1), "release": m.group(2),
                        "state": raw.get("state", ""), "checks": _checks(rollup), "total": total,
                        "pending": pending, "failed": failed})
        return prs

    def refresh(self, origins: Iterable[str], now: float, force: bool = False, slow: Iterable[str] = ()) -> None:
        """Read again the merged PRs whose result is older than the interval (force: all of them; slow:
        the PRs that are read every 6 hours only)."""
        slow = {o.rstrip("/") for o in slow}
        with self._lock:
            entries = dict(self._entries)
            changed = False
            for origin in sorted({o.rstrip("/") for o in origins if _PR_PARTS.match(o.rstrip("/"))}):
                old = entries.get(origin)
                if old is not None and not force and now - old["fetched"] <= (TTL_SLOW if origin in slow else self.ttl):
                    continue
                try:
                    prs = self._read(origin)
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError, OSError,
                        KeyError, TypeError, AttributeError) as e:
                    self.errors[origin] = getattr(e, "stderr", None) or str(e)
                    if old is not None:
                        entries[origin] = {"fetched": now, "prs": old["prs"]}   # try again after the interval
                        changed = True
                    continue
                self.errors.pop(origin, None)
                entries[origin] = {"fetched": now, "prs": prs}
                changed = True
            if changed:
                self._entries = entries
                atomic_write(self._file, json.dumps(entries))

    def fingerprint(self) -> list:
        """What the board shows of the backports: a re-read that finds no change keeps it the same."""
        return sorted((o, [(p["url"], p["state"], p["checks"], p["failed"], p["pending"]) for p in e["prs"]])
                      for o, e in self._entries.items())


def _version(release: str) -> tuple:
    return tuple(int(x) for x in release.split("."))


def release_states(prs: list) -> list:
    """One state per release, newest release first: {"release", "text", "tone", "url"}.
    tone: todo (the user must act), wait, done."""
    by_release = {}
    for p in sorted(prs, key=lambda p: p["number"]):
        by_release.setdefault(p["release"], {})[p["kind"]] = p   # the newest PR of each kind
    out = []
    for release in sorted(by_release, key=_version, reverse=True):
        backport, cherry = by_release[release].get("backport"), by_release[release].get("cherrypick")
        if backport is not None:
            p = backport
            if p["state"] == "MERGED":
                text, tone = "merged", "done"
            elif p["state"] != "OPEN":
                text, tone = "declined", "done"
            elif p["checks"] == "fail":
                text, tone = f"{p['failed']} failed" + (f", {p['pending']} running" if p["pending"] else ""), "todo"
            elif p["checks"] == "pending":
                text, tone = f"CI running, {p['pending']} of {p['total']} left", "wait"
            elif p["checks"] == "pass":
                text, tone = "green: merge it", "todo"
            else:
                text, tone = "open", "wait"
        else:
            p = cherry
            if p["state"] == "OPEN":
                text, tone = "resolve conflicts", "todo"   # without conflicts the bot merges it at once
            elif p["state"] == "MERGED":
                text, tone = "backport PR not created yet", "wait"
            else:
                text, tone = "declined", "done"
        out.append({"release": release, "text": text, "tone": tone, "url": p["url"]})
    return out
