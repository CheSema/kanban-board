"""Hourly review search: open PRs in the user's scopes become review cards in the "new" stage.

The scopes are component labels (comp-*). They come from the team's expertise list and
live in the local file review-interests.json, because the board cannot read that list itself.
- expert: PRs of any size;
- interested: only PRs that are easy to understand (few changed lines and files, tests not counted).

The search takes open, non-draft PRs not by the user and not by robots, created since the first run,
that no other person has reviewed yet. Bot reviews (the AI review bot reviews almost every PR) do not
count, so GitHub's `review:none` cannot be used. A suggested card that is still in "new" or
"to-review" moves to "taken" when another person reviews the PR. A review card in these stages,
suggested or requested, moves to "done" when its PR merges or closes: no review is needed.
"""
import copy
import fcntl
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from kanban import actions, activity, config
from kanban.actions import iso_now
from kanban.fsutil import atomic_write
from kanban.intake import _GH_NUMBER, _GH_REPO, _error_text, clean_title, norm_url
from kanban.model import Card, CardError
from kanban.paths import Paths
from kanban.prstatus import is_pr_url
from kanban.store import ConflictError, Store

INTERVAL = timedelta(hours=1)
OVERLAP = timedelta(minutes=10)    # a PR updated while the previous search ran
SEARCH_FIELDS = "url,title,author,repository,labels,createdAt"
OPEN_STAGES = ("new", "to-review")
_LABEL_RE = re.compile(r"^comp-[a-z0-9-]+$")
_LOGIN_RE = re.compile(r"^[A-Za-z0-9-]+(\[bot\])?$")


def _gh_time(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_test(path: str) -> bool:
    return path.startswith("tests/") or "/tests/" in path or path.rsplit("/", 1)[-1].startswith("gtest_")


@dataclass(frozen=True)
class Interests:
    login: str
    expert: tuple
    interested: tuple
    max_lines: int
    max_files: int
    exclude_authors: frozenset
    first_run_days: int

    @classmethod
    def load(cls, path) -> "Interests":
        data = json.loads(path.read_text(encoding="utf-8"))
        login = data["login"]
        if not isinstance(login, str) or not _LOGIN_RE.match(login):
            raise ValueError(f"{path.name}: login {login!r} is not a GitHub login")
        lists = {}
        for name in ("expert", "interested"):
            labels = data.get(name, [])
            if not isinstance(labels, list) or not all(isinstance(l, str) and _LABEL_RE.match(l) for l in labels):
                raise ValueError(f"{path.name}: {name} must be a list of comp-* labels")
            lists[name] = tuple(labels)
        excluded = data.get("exclude_authors", [])
        if not isinstance(excluded, list) or not all(isinstance(a, str) for a in excluded):
            raise ValueError(f"{path.name}: exclude_authors must be a list of logins")
        numbers = {}
        for name, default in (("interested_max_lines", 400), ("interested_max_files", 10), ("first_run_days", 7)):
            value = data.get(name, default)
            if not isinstance(value, int) or value < 1:
                raise ValueError(f"{path.name}: {name} must be a positive integer")
            numbers[name] = value
        return cls(login=login, expert=lists["expert"], interested=lists["interested"],
                   max_lines=numbers["interested_max_lines"], max_files=numbers["interested_max_files"],
                   exclude_authors=frozenset(a.lower() for a in excluded), first_run_days=numbers["first_run_days"])


def review_priority(scope: str, labels) -> str:
    """P2 for a critical bugfix; P3 for an expert bugfix or performance PR, which the team's review
    process reviews first; P4 for the rest. Requested reviews are P1 (user, 2026-12-14)."""
    names = {l.lower() for l in labels}
    if "pr-critical-bugfix" in names:
        return "P2"
    if scope == "expert" and names & {"pr-bugfix", "pr-performance"}:
        return "P3"
    return "P4"


def _card_id_base(raw: dict) -> str:
    cfg = config.get()
    repo = _GH_REPO.match(raw["url"]).group(1)
    number = _GH_NUMBER.search(raw["url"]).group(1)
    return f"rev-{number}" if repo == cfg.default_repo else f"rev-{cfg.id_prefix(repo)}-{number}"


class ReviewSearch:
    def __init__(self, paths: Paths, store: Store, gh: Callable[[list], str], clock: Callable[[], datetime]):
        self.paths, self.store, self.gh, self.clock = paths, store, gh, clock
        self.state = self._load()

    @property
    def _file(self):
        return self.paths.cache_dir / "review-search.json"

    @property
    def request_file(self):
        return self.paths.cache_dir / "review-search-request"

    def _load(self) -> dict:
        try:
            return json.loads(self._file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"since": None, "last_run": None, "seen": [], "last_result": None}

    def _save(self) -> None:
        atomic_write(self._file, json.dumps(self.state))

    def due(self) -> bool:
        self.state = self._load()
        if self.request_file.exists() or self.state.get("last_run") is None:
            return True
        return self.clock().timestamp() - self.state["last_run"] >= INTERVAL.total_seconds()

    def run(self) -> dict:
        self.paths.cache_dir.mkdir(parents=True, exist_ok=True)
        with open(self.paths.cache_dir / "review-search.lock", "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {"skipped": "another review search is running"}
            try:
                self.state = self._load()
                now = self.clock()
                self.request_file.unlink(missing_ok=True)
                result = None
                try:
                    result = self._run(now)
                    return result
                except Exception as e:
                    result = {"created": [], "taken": [], "closed": [], "mine": [],
                              "errors": [f"review search stopped: {_error_text(e)}"]}
                    raise
                finally:
                    # Recorded whatever happened: a failing search waits for the next hour, it does not loop.
                    self.state["last_run"] = now.timestamp()
                    self.state["last_result"] = dict(result, time=iso_now(now))
                    self._save()
                    activity.record(self.paths, self._activity_entry(now, result))
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    @staticmethod
    def _activity_entry(now: datetime, result: dict) -> dict:
        detail = f"{len(result['created'])} suggested" + (f": {', '.join(result['created'])}" if result["created"] else "")
        if result["taken"]:
            detail += f"; taken by others: {', '.join(result['taken'])}"
        if result.get("closed"):
            detail += f"; PR merged or closed: {', '.join(result['closed'])}"
        if result.get("mine"):
            detail += f"; now yours (assigned or requested): {', '.join(result['mine'])}"
        if result["errors"]:
            detail += "; " + "; ".join(result["errors"])
        return {"time": iso_now(now), "what": "reviews", "card": None, "result": "errors" if result["errors"] else "ok",
                "detail": detail, "cost": 0.0, "reason": ""}

    def _search(self, interests: Interests, labels: tuple, since: datetime, created_since: datetime) -> list:
        owner = ["--owner", config.get().owner] if config.get().owner else []
        return json.loads(self.gh(["search", "prs", *owner, "--state", "open", "--limit", "200",
                                   "--json", SEARCH_FIELDS, "--", "label:" + ",".join(labels),
                                   f"updated:>={_gh_time(since)}", f"created:>={_gh_time(created_since)}",
                                   f"-author:{interests.login}", "draft:false"]))

    def _pr(self, url: str) -> dict:
        return json.loads(self.gh(["pr", "view", url, "--json", "state,author,reviews,files"]))

    @staticmethod
    def _other_reviewers(data: dict, interests: Interests) -> list:
        """People other than the user and the PR author who reviewed it; bots do not count."""
        not_others = {interests.login.lower(), ((data.get("author") or {}).get("login") or "").lower()}
        logins = {(r.get("author") or {}).get("login") or "" for r in data.get("reviews") or []}
        return sorted(l for l in logins if l and l.lower() not in not_others
                      and l.lower() not in interests.exclude_authors and not l.lower().endswith("[bot]"))

    @staticmethod
    def _size(data: dict) -> tuple:
        code = [f for f in data.get("files") or [] if not _is_test(f.get("path", ""))]
        return sum(f.get("additions", 0) + f.get("deletions", 0) for f in code), len(code)

    def _run(self, now: datetime) -> dict:
        interests = Interests.load(self.paths.review_interests)   # a missing or bad file stops the run, reported
        first = self.state.get("since") is None
        if first:
            self.state["since"] = _gh_time(now - timedelta(days=interests.first_run_days))
        created_since = datetime.strptime(self.state["since"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        last = self.state.get("last_run")
        since = created_since if first or last is None else datetime.fromtimestamp(last, timezone.utc) - OVERLAP
        errors, created = [], []

        candidates = {}   # url -> (raw, scope); an expert match wins over an interested one
        for scope, labels in (("expert", interests.expert), ("interested", interests.interested)):
            if not labels:
                continue
            try:
                for raw in self._search(interests, labels, since, created_since):
                    candidates.setdefault(norm_url(raw["url"]), (raw, scope))
            except Exception as e:   # reported; the other search and the sweep still run
                errors.append(f"{scope} search: {_error_text(e)}")

        known = set()
        for card, _ in [*self.store.load_all().cards, *self.store.load_all_archived().cards]:
            known.update(norm_url(u) for u in [*card.links, *([card.source] if card.source else [])])
        seen = set(self.state.get("seen", []))
        stamp = iso_now(now)
        for url, (raw, scope) in candidates.items():
            if url in known or url in seen:
                continue
            author = raw.get("author") or {}
            if author.get("is_bot") or (author.get("login") or "").lower() in interests.exclude_authors:
                seen.add(url)
                continue
            try:
                data = self._pr(raw["url"])
            except Exception as e:   # not marked seen: the next search tries it again
                errors.append(f"{url}: {_error_text(e)}")
                continue
            if self._other_reviewers(data, interests):
                seen.add(url)   # someone already took it
                continue
            scope_labels = interests.expert if scope == "expert" else interests.interested
            hit = sorted({l.get("name") for l in raw.get("labels") or []} & set(scope_labels))
            why = f"expert: {', '.join(hit)}"
            if scope == "interested":
                lines, files = self._size(data)
                if lines > interests.max_lines or files > interests.max_files:
                    seen.add(url)
                    continue
                why = f"interested: {', '.join(hit)}; {lines} changed lines in {files} files without tests"
            title = clean_title(raw["title"])
            card_id, n = _card_id_base(raw), 1
            base = card_id
            while self.store.taken(card_id):
                n += 1
                card_id = f"{base}-{n}"
            card = Card(id=card_id, title=title, kind="review", stage="new",
                        priority=review_priority(scope, [l.get("name") or "" for l in raw.get("labels") or []]),
                        dir=config.get().default_dir, links=[], sessions=[],
                        created=stamp, updated=stamp, body=f"Suggested review ({why}).\n", source=raw["url"],
                        origin="suggested", updated_by="refresher")
            try:
                self.store.save(card, None)
            except (CardError, ValueError, ConflictError) as e:
                errors.append(f"{card_id}: {e}")
                continue
            seen.add(url)
            created.append(card_id)
        self.state["seen"] = sorted(seen)
        taken, closed, mine = self._sweep(interests, now, errors)
        return {"created": created, "taken": taken, "closed": closed, "mine": mine, "errors": errors}

    def _sweep(self, interests: Interests, now: datetime, errors: list) -> tuple:
        """Review cards that nobody started (in "new" or "to-review"), when the review is no longer the
        user's to do, or became the user's. Returns (taken, closed, mine):
        - a review, suggested or requested, whose PR merged or closed moves to "done": no review is needed;
        - a suggested review of a PR that the user is assigned to, or where their review is requested,
          becomes the user's: it moves to "to-review" and is no longer "suggested" (requested: P1);
        - a suggested review that a colleague reviewed moves to "taken" (a requested one stays: the
          request to the user still stands)."""
        taken, closed, mine = [], [], []
        me = interests.login.lower()
        for card, _ in self.store.load_all().cards:
            if card.kind != "review" or card.stage not in OPEN_STAGES or not card.source or not is_pr_url(card.source):
                continue
            try:
                data = json.loads(self.gh(["pr", "view", card.source, "--json",
                                           "state,author,reviews,assignees,reviewRequests"]))
            except Exception as e:
                errors.append(f"{card.id}: {_error_text(e)}")
                continue
            state = data.get("state", "")
            suggested = card.origin == "suggested"
            requested = any((r.get("login") or "").lower() == me for r in data.get("reviewRequests") or [])
            assigned = any((a.get("login") or "").lower() == me for a in data.get("assignees") or [])
            others = self._other_reviewers(data, interests) if suggested else []
            day = now.date().isoformat()
            priority = None
            if state in ("MERGED", "CLOSED"):
                stage, note, moved = "done", f"Closed {day}: the PR is {state.lower()}; no review from you.", closed
            elif suggested and (requested or assigned):
                why = "your review is requested" if requested else "you are assigned to the PR"
                stage, note, moved = "to-review", f"Yours since {day}: {why}.", mine
                priority = "P1" if requested else None   # as every review requested from the user
            elif others:
                stage, note, moved = "taken", f"Taken {day}: reviewed by {', '.join(others)}.", taken
            else:
                continue

            def move(c, stage=stage, note=note, priority=priority, own=moved is mine):
                new = actions.move(c, stage) if c.stage != stage else copy.deepcopy(c)
                new.body = new.body.rstrip("\n") + f"\n{note}\n"
                if own:
                    new.origin = None          # the user's review now: a colleague's review does not take it
                    new.priority = priority or new.priority
                return new
            try:
                actions.mutate(self.store, card.id, move, now, by="refresher")
            except (CardError, ValueError, ConflictError) as e:
                errors.append(f"{card.id}: {e}")
                continue
            moved.append(card.id)
        return taken, closed, mine
