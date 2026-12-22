"""Refresher: decides when each card's summary is refreshed; the server runs a few refreshes at a time.

Triggers: a change on a linked PR or issue (debounced), two scheduled passes a day, and
requests (web button, TUI key, `board refresh`). The state lives in cache/refresh.json so a
server restart neither loses the queue nor leaves a run marked as running.
"""
import json
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone, tzinfo
from typing import Callable, Optional

from kanban import activity
from kanban.actions import iso_now
from kanban.fsutil import atomic_write
from kanban.model import PRIORITIES, CardError, row_of
from kanban.paths import Paths
from kanban.store import CARD_ID_RE

DEBOUNCE = 600            # wait this long after the last change of a linked PR/issue
DEBOUNCE_MAX = 3600       # but never longer than this after the first change
PASS_HOURS = (9, 15)      # local time of the scheduled passes
# The PR loop: work cards in these stages get a pass every 30 minutes in the day (user, 2026-12-15).
LOOP_STAGES = ("pr", "review", "merge-queue")
LOOP_PASS_SECONDS = 1800
LOOP_HOURS = range(8, 20)  # local time
DAILY_LIMIT = 200         # event + scheduled runs per local day; requests do not count (user, 2026-12-15)
ACTIVE_WINDOW = 1800      # a session written to in this window keeps its card itself
PER_CARD_LIMIT = 6            # automatic runs per card per day: an injected noisy link cannot drain the budget
KIND_ORDER = {"demand": 0, "event": 1, "scheduled": 2}
REASONS = {"demand": "on request", "scheduled": "scheduled pass", "loop": "PR loop pass"}


@dataclass(frozen=True)
class Job:
    """A refresh under way: started by start_job, ended by finish_job."""
    card_id: str
    kind: str
    reason: str


@dataclass
class RunResult:
    ok: bool
    detail: str
    cost_usd: float = 0.0


def _ts(iso: Optional[str]) -> Optional[float]:
    if not iso:
        return None
    return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


class Refresher:
    def __init__(self, paths: Paths, store, index, prs, runner: Callable[[str], RunResult],
                 clock: Callable[[], datetime], tz: Optional[tzinfo] = None):
        self.paths, self.store, self.index, self.prs = paths, store, index, prs
        self.runner, self.clock, self.tz = runner, clock, tz
        self.state = self._load()
        self.state.setdefault("last_loop_pass", self.clock().timestamp())   # the first PR-loop pass in 30 minutes

    # ------------------------------------------------------------------ state

    @property
    def _file(self):
        return self.paths.cache_dir / "refresh.json"

    def _load(self) -> dict:
        try:
            state = json.loads(self._file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            state = {"day": "", "runs_today": 0, "last_pass": self.clock().timestamp(), "running": [], "cards": {}}
            atomic_write(self._file, json.dumps(state))
            return state
        running = state.get("running")
        running = [running] if isinstance(running, str) else list(running or [])   # a string: one run at a time
        state["running"] = []
        if running:
            for card_id in running:
                entry = state["cards"].setdefault(card_id, {"seen": {}, "at_refresh": {}, "pending": None,
                                                            "last": None})
                job = entry.pop("job", None) or entry.get("pending") or {}
                entry["last"] = {"time": self.clock().timestamp(), "result": "failed",
                                 "detail": "failed: interrupted (the board server stopped during the run)",
                                 "cost": 0.0, "reason": job.get("reason", "")}
                if job and not entry.get("pending"):
                    entry["pending"] = job   # it runs again
            atomic_write(self._file, json.dumps(state))
        return state

    def _save(self) -> None:
        atomic_write(self._file, json.dumps(self.state))

    def _entry(self, card_id: str) -> dict:
        return self.state["cards"].setdefault(card_id, {"seen": {}, "at_refresh": {}, "pending": None, "last": None})

    def _local(self, dt: datetime) -> datetime:
        return dt.astimezone(self.tz)

    # ------------------------------------------------------------------ inputs

    @staticmethod
    def _watched(card) -> list:
        return [u for u in ([card.source] if card.source else []) + list(card.links)]

    @staticmethod
    def _open(card) -> bool:
        return card.stage not in ("done", "deferred", "taken")   # taken: someone else did that review

    def _pend(self, card_id: str, kind: str, now: float, reason: str) -> None:
        entry = self._entry(card_id)
        current = entry.get("pending")
        if kind == "event":
            if current and current["kind"] == "demand":
                return
            if current and current["kind"] == "event":
                current["due"] = min(now + DEBOUNCE, current["first"] + DEBOUNCE_MAX)
                current["reason"] = reason
                return
            entry["pending"] = {"kind": "event", "first": now, "due": now + DEBOUNCE, "reason": reason}
        elif kind == "scheduled":
            if current is None:
                entry["pending"] = {"kind": "scheduled", "first": now, "due": now, "reason": reason}
        else:
            entry["pending"] = {"kind": "demand", "first": now, "due": now, "reason": reason}

    def observe(self) -> None:
        now = self.clock().timestamp()
        for card, _ in self.store.load_all().cards:
            if not self._open(card):
                continue
            entry = self._entry(card.id)
            seen_map = entry.setdefault("seen", {})
            for url in self._watched(card):
                fp = self.prs.link_fingerprint(url)
                if fp is None:
                    continue
                fp = list(fp)
                seen = seen_map.get(url)
                seen_map[url] = fp
                if seen is not None and seen != fp and card.stage != "new":   # untriaged: no paid event runs
                    self._pend(card.id, "event", now, f"changed: {url}")
        self._save()

    def _last_activity(self, card, sessions: dict) -> Optional[float]:
        times = [sessions[s.id].last_activity for s in card.sessions if s.id in sessions]
        return max(times) if times else None

    def _links_changed(self, card) -> bool:
        """A watched PR or issue changed since the last good refresh (Slack links cannot be watched)."""
        at_refresh = self._entry(card.id).get("at_refresh", {})
        for url in self._watched(card):
            fp = self.prs.link_fingerprint(url)
            if fp is not None and at_refresh.get(url) != list(fp):
                return True
        return False

    def _changed_since_summary(self, card, sessions: dict) -> bool:
        """Something a new summary would show changed. An old summary alone is no reason (user, 2026-12-14)."""
        summary_at = _ts(card.summary_updated)
        if summary_at is None:
            return True
        # A move by the board is no change of the user: the PR change behind it shows in _links_changed.
        if _ts(card.updated) > summary_at and card.updated_by not in ("refresher", "board"):
            return True
        activity = self._last_activity(card, sessions)
        if activity is not None and activity > summary_at:
            return True
        return self._links_changed(card)

    def _boundaries(self, around: datetime):
        local = self._local(around)
        for day in (local.date() - timedelta(days=1), local.date(), local.date() + timedelta(days=1)):
            for hour in PASS_HOURS:
                yield datetime.combine(day, time(hour), tzinfo=local.tzinfo)

    def _loop_pass(self, now: datetime) -> None:
        """Every 30 minutes in the day: the PR-loop cards where something changed since their summary."""
        stamp = now.timestamp()
        if self._local(now).hour not in LOOP_HOURS or stamp - self.state["last_loop_pass"] < LOOP_PASS_SECONDS:
            return
        sessions = self.index.refresh()
        for card, _ in self.store.load_all().cards:
            if (row_of(card.kind) == "work" and card.stage in LOOP_STAGES
                    and self._changed_since_summary(card, sessions)):
                self._pend(card.id, "scheduled", stamp, REASONS["loop"])
        self.state["last_loop_pass"] = stamp
        self._save()

    def schedule_passes(self) -> None:
        if self.state.get("paused"):
            return   # no pass while paused; the pass that was missed comes after the resume
        now = self.clock()
        self._loop_pass(now)
        latest = max(b for b in self._boundaries(now) if b <= self._local(now))
        if self.state["last_pass"] >= latest.timestamp():
            return
        sessions = self.index.refresh()
        stamp = now.timestamp()
        for card, _ in self.store.load_all().cards:
            if self._needs_summary(card, sessions):
                self._pend(card.id, "scheduled", stamp, REASONS["scheduled"])
        self.state["last_pass"] = stamp
        self._save()

    def _needs_summary(self, card, sessions: dict, closed_too: bool = False) -> bool:
        """A pass, or "refresh all" (closed_too: done, deferred and taken cards as well), would write a
        new summary for this card."""
        if card.stage == "new":
            # Untriaged cards: a first summary, then only when their PR or issue changed, and only
            # at a pass (no event runs): the review search adds many of them.
            return card.summary_updated is None or self._links_changed(card)
        return (closed_too or self._open(card)) and self._changed_since_summary(card, sessions)

    def take_requests(self) -> None:
        """Requests are files in cache/refresh-requests: a card id (refresh that card), `_all` (every card
        that needs a new summary), and the controls `_clear` (drop the waiting jobs), `_pause`, `_resume`."""
        folder = self.paths.cache_dir / "refresh-requests"
        if not folder.exists():
            return
        now = self.clock().timestamp()
        requests = sorted(folder.iterdir(), key=lambda r: (r.name != "_clear", r.name))   # the clear first:
        for request in requests:                                 # what is asked for with it, or after it, stays
            if request.name == "_clear":
                for entry in self.state["cards"].values():
                    entry["pending"] = None
                    entry.pop("blocked", None)
            elif request.name in ("_pause", "_resume"):
                self.state["paused"] = request.name == "_pause"
            elif request.name == "_all":
                sessions = self.index.refresh()
                for card, _ in self.store.load_all().cards:
                    # Also done and deferred cards (they get a summary only on request), when they changed.
                    if self._needs_summary(card, sessions, closed_too=True):
                        self._pend(card.id, "demand", now, REASONS["demand"])
            elif CARD_ID_RE.match(request.name) and self.store.exists(request.name):
                self._pend(request.name, "demand", now, REASONS["demand"])
            # Anything else (.DS_Store, a temp file left by a crash) is not a request.
            request.unlink(missing_ok=True)
        self._save()

    # ------------------------------------------------------------------ running

    def _new_day(self) -> None:
        today = self._local(self.clock()).date().isoformat()
        if self.state["day"] != today:
            self.state["day"], self.state["runs_today"] = today, 0

    def next_job(self):
        self._new_day()
        if self.state.get("paused"):
            return None   # the user paused the summaries: nothing starts; runs under way finish
        now = self.clock().timestamp()
        sessions = None
        due = []
        for card_id, entry in list(self.state["cards"].items()):
            job = entry.get("pending")
            if not job or job["due"] > now or card_id in self.state["running"]:
                continue   # a change during a run waits for that run to end
            if not self.store.exists(card_id):
                del self.state["cards"][card_id]   # the card was removed: drop its job
                continue
            entry.pop("blocked", None)
            try:
                card = self.store.load(card_id)[0]
            except (CardError, ValueError):
                entry["blocked"] = "invalid"   # reported on the card; other jobs go on
                continue
            if job["kind"] != "demand":
                if sessions is None:
                    sessions = self.index.refresh()
                activity = self._last_activity(card, sessions)
                if activity is not None and now - activity < ACTIVE_WINDOW:
                    entry["blocked"] = "waiting"
                    continue
                card_day = entry.get("runs_day") or {}
                if self.state["runs_today"] >= DAILY_LIMIT or (
                        card_day.get("day") == self.state["day"] and card_day.get("count", 0) >= PER_CARD_LIMIT):
                    entry["blocked"] = "limit"
                    continue
            # Inside one level: the user's priority first, untriaged cards last, so the daily limit
            # goes to the cards that matter; then the job that became due first.
            due.append((KIND_ORDER[job["kind"]], card.stage == "new", PRIORITIES.index(card.priority), job["due"],
                        card_id))
        self._save()
        if not due:
            return None
        card_id = min(due)[-1]
        return card_id, self.state["cards"][card_id]["pending"]["kind"]

    def start_job(self) -> Optional[Job]:
        """Take the next due job and mark its card running; None when nothing is due. The run counts
        against the daily limits now, so runs under way at the same time cannot pass them."""
        picked = self.next_job()
        if picked is None:
            return None
        card_id, kind = picked
        entry = self._entry(card_id)
        job = Job(card_id, kind, entry["pending"]["reason"])
        entry["job"], entry["pending"] = entry["pending"], None   # a change during the run queues a new job
        if kind != "demand":
            self.state["runs_today"] += 1
            card_day = entry.get("runs_day") or {}
            if card_day.get("day") != self.state["day"]:
                card_day = {"day": self.state["day"], "count": 0}
            card_day["count"] += 1
            entry["runs_day"] = card_day
        self.state["running"].append(card_id)
        self._save()
        return job

    def finish_job(self, job: Job, result: RunResult) -> None:
        """Record how a run ended and clear its running mark."""
        entry = self._entry(job.card_id)
        name = "ok" if result.ok else ("stopped" if result.detail.startswith("stopped") else "failed")
        entry["last"] = {"time": self.clock().timestamp(), "result": name, "detail": result.detail,
                         "cost": result.cost_usd, "reason": job.reason}
        entry.pop("job", None)
        if result.ok:
            # Only a good summary covers the current link state; after a failure the next pass retries.
            entry["at_refresh"] = self._current_fingerprints(job.card_id)
        if job.card_id in self.state["running"]:
            self.state["running"].remove(job.card_id)
        self._save()
        activity.record(self.paths, {"time": iso_now(self.clock()), "what": "refresh", "card": job.card_id,
                                     "result": name, "detail": result.detail, "cost": result.cost_usd,
                                     "reason": job.reason})

    def run_one(self) -> bool:
        """One job at a time, in this thread (the server runs several, see server.background_tick)."""
        job = self.start_job()
        if job is None:
            return False
        result = RunResult(False, "failed: the run did not finish")
        try:
            result = self.runner(job.card_id)
        except Exception as e:  # recorded on the card; the refresher goes on with the next job
            result = RunResult(False, f"failed: {e}")
        finally:
            self.finish_job(job, result)
        return True

    def _current_fingerprints(self, card_id: str) -> dict:
        try:
            card = self.store.load(card_id)[0]
        except (CardError, ValueError):
            return {}
        out = {}
        for url in self._watched(card):
            fp = self.prs.link_fingerprint(url)
            if fp is not None:
                out[url] = list(fp)
        return out

    # ------------------------------------------------------------------ status

    def status(self) -> dict:
        return status_from_state(self.state, self.clock(), self.tz)


def _next_pass(now: datetime, tz: Optional[tzinfo]) -> datetime:
    local = now.astimezone(tz)
    candidates = []
    for day in (local.date(), local.date() + timedelta(days=1)):
        for hour in PASS_HOURS:
            candidates.append(datetime.combine(day, time(hour), tzinfo=local.tzinfo))
    return min(b for b in candidates if b > local)


def status_from_state(state: dict, now: datetime, tz: Optional[tzinfo] = None) -> dict:
    cards = {}
    queue = 0
    running = state.get("running") or []
    running = [running] if isinstance(running, str) else list(running)
    for card_id, entry in state.get("cards", {}).items():
        job = entry.get("pending")
        if card_id in running:
            started = entry.get("job") or job or {}
            cards[card_id] = {"state": "running", "detail": "", "reason": started.get("reason", "")}
        elif job:
            queue += 1
            kind = entry.get("blocked") or "queued"
            detail = {"waiting": "a session on this card is active", "limit": "daily refresh limit reached",
                      "invalid": "the card file is invalid"}.get(kind, "")
            cards[card_id] = {"state": kind, "detail": detail, "reason": job["reason"]}
        elif entry.get("last"):
            last = entry["last"]
            cards[card_id] = {"state": last["result"], "detail": last["detail"], "reason": last.get("reason", "")}
    for card_id in running:
        cards.setdefault(card_id, {"state": "running", "detail": "", "reason": ""})
    return {"running": running, "queue": queue, "runs_today": state.get("runs_today", 0),
            "paused": bool(state.get("paused")), "limit": DAILY_LIMIT, "next_pass": _next_pass(now, tz).isoformat(), "cards": cards}


def read_status(paths: Paths, clock: Callable[[], datetime], tz: Optional[tzinfo] = None) -> dict:
    """The refresher status for readers outside the server (CLI, TUI): read only, changes nothing."""
    try:
        state = json.loads((paths.cache_dir / "refresh.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        state = {}
    return status_from_state(state, clock(), tz)
