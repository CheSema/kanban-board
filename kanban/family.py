"""PR families: a PR, its backports, its sync PR and the backports of the sync PR.

A change is often several PRs: the PR itself (in the default repository), a sync PR that carries it into
the sync repository (head branch: config sync_head), and for every release a backport PR of each of the
two (head branch: config backport_head). The board finds the sync PR on GitHub (SyncCache) and the
backports (BackportCache), so a card needs only the PR itself in its links. Sync and backport PRs that
somebody typed on the card are put into their family.
"""
import json
import re
import subprocess
import threading
from typing import Callable, Iterable, Optional

from kanban import config
from kanban.backports import release_states
from kanban.fsutil import atomic_write
from kanban.model import row_of
from kanban.paths import Paths
from kanban.prstatus import _PR_PARTS, _check_counts, _checks, gh_json, is_pr_url

TTL_OPEN = 600        # an open sync PR: its CI changes
TTL_NONE = 1800       # no sync PR yet: one comes some time after the PR is opened
TTL_DONE = 6 * 3600   # a merged or closed sync PR rarely changes


class SyncCache:
    """The sync PR of each PR of the default repository, found by its head branch and cached on disk."""

    def __init__(self, paths: Paths, run_gh: Callable[[list], str] = gh_json):
        self.paths, self.run_gh = paths, run_gh
        self.errors = {}
        self._lock = threading.Lock()
        self._entries = self._load()   # {PR url: {"fetched": time, "pr": {...} or None}}

    @property
    def _file(self):
        return self.paths.cache_dir / "sync-prs.json"

    def _load(self) -> dict:
        try:
            return json.loads(self._file.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return {}

    def cached(self, origin: str) -> Optional[dict]:
        """The sync PR of a PR ({"url", "number", "state", "checks", "total", "pending", "failed"}), or None:
        it has none, or it was never looked up (see known)."""
        entry = self._entries.get(origin.rstrip("/"))
        return None if entry is None else entry["pr"]

    def known(self, origin: str) -> bool:
        return origin.rstrip("/") in self._entries

    def _read(self, branch: str) -> Optional[dict]:
        found = json.loads(self.run_gh(["pr", "list", "--repo", config.get().sync_repo, "--head", branch,
                                        "--state", "all", "--limit", "5",
                                        "--json", "number,url,state,headRefName,statusCheckRollup"]))
        found = [raw for raw in found if raw.get("headRefName") == branch]
        if not found:
            return None
        raw = max(found, key=lambda r: r["number"])   # a branch that was used again: the newest PR
        rollup = raw.get("statusCheckRollup") or []
        total, pending, failed = _check_counts(rollup)
        return {"url": raw["url"], "number": raw["number"], "state": raw.get("state", ""), "checks": _checks(rollup),
                "total": total, "pending": pending, "failed": failed}

    @staticmethod
    def _ttl(entry: dict) -> float:
        pr = entry["pr"]
        return TTL_NONE if pr is None else (TTL_OPEN if pr["state"] == "OPEN" else TTL_DONE)

    def refresh(self, origins: Iterable[str], now: float, force: bool = False, slow: Iterable[str] = ()) -> None:
        """Look up the sync PR of every PR of the default repository among `origins` whose answer is old
        (slow: the PRs that are asked for every 6 hours only, whatever the last answer was)."""
        cfg = config.get()
        slow = {o.rstrip("/") for o in slow}
        prefix = f"https://github.com/{cfg.default_repo}/pull/"
        with self._lock:
            entries = dict(self._entries)
            changed = False
            for origin in sorted({o.rstrip("/") for o in origins}):
                m = _PR_PARTS.match(origin)
                branch = (cfg.sync_branch(m.group(3))
                          if m and cfg.default_repo and cfg.sync_repo and origin.startswith(prefix) else None)
                if branch is None:
                    continue
                old = entries.get(origin)
                if old is not None and not force and now - old["fetched"] <= (TTL_DONE if origin in slow else self._ttl(old)):
                    continue
                try:
                    pr = self._read(branch)
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError, OSError,
                        KeyError, TypeError, AttributeError) as e:
                    self.errors[origin] = getattr(e, "stderr", None) or str(e)
                    if old is not None:
                        entries[origin] = {"fetched": now, "pr": old["pr"]}   # try again after the interval
                        changed = True
                    continue
                self.errors.pop(origin, None)
                entries[origin] = {"fetched": now, "pr": pr}
                changed = True
            if changed:
                self._entries = entries
                atomic_write(self._file, json.dumps(entries))

    def fingerprint(self) -> list:
        """What the board shows of the sync PRs: a re-read that finds no change keeps it the same."""
        return sorted((o, [e["pr"][k] for k in ("url", "state", "checks", "failed", "pending")] if e["pr"] else None)
                      for o, e in self._entries.items())


def is_derived(url: str, status) -> bool:
    """A sync PR or a backport: the same change as another PR, carried to another repository or release.
    `status` is the PRStatus of the PR (its head branch says it); None: not known, so no."""
    if status is None or not status.head_ref:
        return False
    cfg = config.get()
    if re.match(cfg.backport_head, status.head_ref):
        return True
    m = _PR_PARTS.match(url.rstrip("/"))
    return bool(cfg.sync_head and cfg.sync_repo and m and f"{m.group(1)}/{m.group(2)}" == cfg.sync_repo
                and re.match(cfg.sync_head, status.head_ref))


def card_families(card, prs, syncs, backports) -> list:
    """The PR families of a work card, in the order of its links:
    {"url": the PR, "backports": [release states], "sync": None or {"url", "state", "checks", "failed",
    "pending", "total", "typed", "backports": [release states]}, "members": the card's own links that are
    part of the family (its sync PR and backports, typed by hand)}.
    A sync PR or a backport whose origin is not on the card is a family of its own. A review card has none:
    its PR is somebody else's."""
    if row_of(card.kind) != "work":
        return []
    cfg = config.get()
    links = list(dict.fromkeys(u.rstrip("/") for u in card.links if is_pr_url(u)))
    status = {u: prs.cached(u) for u in links}
    bp_head = re.compile(cfg.backport_head)
    sync_head = re.compile(cfg.sync_head) if cfg.sync_head and cfg.sync_repo and cfg.default_repo else None
    typed_sync, typed_bp = {}, {}   # sync link -> the PR it carries; backport link -> (its origin, entry)
    for u in links:
        s = status[u]
        owner, name, number = _PR_PARTS.match(u).groups()
        head = s.head_ref if s is not None else ""
        m = bp_head.match(head or "")
        if m:
            typed_bp[u] = (f"https://github.com/{owner}/{name}/pull/{m.group(3)}",
                           {"url": u, "number": int(number), "kind": m.group(1), "release": m.group(2),
                            "state": s.state, "checks": s.checks, "total": s.checks_total,
                            "pending": s.checks_pending, "failed": s.checks_failed})
        elif sync_head and f"{owner}/{name}" == cfg.sync_repo and (m := sync_head.match(head or "")):
            typed_sync[u] = f"https://github.com/{cfg.default_repo}/pull/{m.group(1)}"

    def backports_of(origin: str) -> tuple:
        found = {p["url"]: p for p in (backports.cached(origin) or [])}
        typed = [entry for o, entry in typed_bp.values() if o == origin]
        for entry in typed:
            found.setdefault(entry["url"], entry)   # what GitHub listed is the fresher one
        return release_states(list(found.values())), [entry["url"] for entry in typed]

    def sync_of(root: str) -> Optional[dict]:
        typed = next((u for u, carried in typed_sync.items() if carried == root), None)
        if typed is not None:
            s = status[typed]
            return {"url": typed, "state": s.state, "checks": s.checks, "total": s.checks_total,
                    "pending": s.checks_pending, "failed": s.checks_failed, "typed": True}
        found = syncs.cached(root)
        return None if found is None else dict(found, typed=False)

    out, taken = [], set()
    for root in links:
        if root in typed_bp or (root in typed_sync and typed_sync[root] in links):
            continue   # a member of another PR's family (or a backport without a home: below)
        family_backports, members = backports_of(root)
        sync = sync_of(root)
        if sync is not None:
            sync["backports"], typed = backports_of(sync["url"])
            members = ([sync["url"]] if sync["typed"] else []) + members + typed
        out.append({"url": root, "backports": family_backports, "sync": sync, "members": members})
        taken.update(members)
    for u in links:   # a backport of a PR that is not on the card
        if u in typed_bp and u not in taken:
            out.append({"url": u, "backports": [], "sync": None, "members": []})
    return out
