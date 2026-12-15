"""Daily intake: tasks assigned to the user become cards in the "new" stage.

GitHub issues and review requests come from `gh` directly; Slack and Linear items come from
one locked-down agent run (see intake_run). Every URL that ever became a card is remembered,
so a card the user deleted does not come back. The first run takes only recent items.
"""
import fcntl
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone, tzinfo
from typing import Callable, Optional
from urllib.parse import urlsplit

from kanban import activity, config
from kanban.actions import iso_now
from kanban.fsutil import atomic_write
from kanban.model import Card, CardError
from kanban.paths import Paths
from kanban.store import ConflictError, Store

INTAKE_TIME = time(8, 30)          # local
FIRST_RUN_DAYS = 30
TITLE_MAX = 120
_GH_NUMBER = re.compile(r"/(?:issues|pull)/(\d+)/?$")
_GH_REPO = re.compile(r"^https://github\.com/([^/\s]+/[^/\s]+)/")


def gh_issues_args(cfg) -> list:
    """`gh` arguments: the open issues assigned to the user (in the configured owner, when there is one)."""
    owner = [f"--owner={cfg.owner}"] if cfg.owner else []
    return ["search", "issues", "--assignee=@me", *owner, "--state=open", "--limit", "200",
            "--json", "url,title,repository,labels,updatedAt"]


def gh_reviews_args(cfg) -> list:
    owner = [f"--owner={cfg.owner}"] if cfg.owner else []
    return ["search", "prs", "--review-requested=@me", *owner, "--state=open", "--limit", "200",
            "--json", "url,title,repository,updatedAt"]


def _repo(raw: dict) -> str:
    """"owner/name" of a search result."""
    return _GH_REPO.match(raw["url"]).group(1)
_LINEAR_KEY = re.compile(r"^https://linear\.app/[^/]+/issue/([A-Za-z]+-\d+)")
URGENT_KINDS = ("crash", "security")   # the first-run age limit does not apply to these
PRIORITY_OF = {"security": "P0", "crash": "P1"}


@dataclass
class AgentResult:
    ok: bool
    items: list = field(default_factory=list)   # [{"url", "title", "why"}], already validated
    detail: str = ""
    cost: float = 0.0


@dataclass
class _Item:
    url: str
    title: str
    kind: str
    priority: str
    id_base: str
    body: str
    updated: Optional[datetime]
    stage: str = "new"   # the triage column; a review requested from the user goes to "to-review"


def clean_title(text: str) -> str:
    """One printable line: titles come from other people's text and must fit a card title."""
    return " ".join("".join(ch if ch.isprintable() or ch.isspace() else " " for ch in text).split())[:TITLE_MAX]


def norm_url(url: str) -> str:
    """The form URLs are compared in: no trailing '/', and Slack permalinks without the query
    (a thread reply link and the message link are the same task)."""
    url = url.strip()
    host = urlsplit(url).hostname or ""
    if host == "slack.com" or host.endswith(".slack.com"):
        url = url.split("#", 1)[0].split("?", 1)[0]
    return url.rstrip("/")


def _error_text(e: Exception) -> str:
    return " ".join(str(getattr(e, "stderr", None) or e).split())[-300:]


def _parse_time(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    return datetime.strptime(value.replace(".000Z", "Z")[:20], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _github_issue(raw: dict) -> _Item:
    """A card for an assigned issue. The repository table and the labels of the config decide its
    card id, kind and priority."""
    cfg = config.get()
    repo = _repo(raw)
    number = _GH_NUMBER.search(raw["url"]).group(1)
    labels = {l.get("name", "").lower() for l in raw.get("labels") or []}
    title = raw["title"]
    kind = cfg.kind_of(repo)
    if kind == "fix" and "feature" in labels:
        kind = "feature"
    if kind in ("fix", "feature") and labels & cfg.crash_labels:
        kind = "crash"
    tag = re.compile(cfg.security_title, re.IGNORECASE) if cfg.security_title else None
    if cfg.rule(repo).security and ((tag and tag.match(title)) or labels & cfg.security_labels):
        kind = "security"
        # The kind already says it; a title that is only the tag keeps it, so the card has a title.
        title = (tag.sub("", title, count=1) if tag else title) or title
    return _Item(raw["url"], title, kind, PRIORITY_OF.get(kind, "P2"), f"{cfg.id_prefix(repo)}-{number}",
                 "New from GitHub: assigned to you.\n", _parse_time(raw.get("updatedAt")))


def _github_review(raw: dict) -> _Item:
    cfg = config.get()
    repo = _repo(raw)
    number = _GH_NUMBER.search(raw["url"]).group(1)
    prefix = "rev" if repo == cfg.default_repo else f"rev-{cfg.id_prefix(repo)}"
    # A review requested from the user: P1, above every suggested review (user, 2026-12-14).
    return _Item(raw["url"], raw["title"], "review", "P1", f"{prefix}-{number}",
                 "New from GitHub: your review is requested.\n", _parse_time(raw.get("updatedAt")), stage="to-review")


def _agent_item(raw: dict) -> _Item:
    url = raw["url"]
    m = _LINEAR_KEY.match(url)
    source = "Linear" if m else "Slack"
    id_base = m.group(1).lower() if m else ""
    return _Item(url, raw["title"], "fix", "P2", id_base, f"New from {source}: {raw.get('why') or ''}".rstrip() + "\n",
                 None)


def _activity_entry(now: datetime, result: dict) -> dict:
    created, errors = result["created"], result["errors"]
    detail = f"{len(created)} new" + (f": {', '.join(created)}" if created else "")
    if result.get("skipped_old"):
        detail += f"; {result['skipped_old']} older than {FIRST_RUN_DAYS} days skipped"
    if errors:
        detail += "; " + "; ".join(errors)
    return {"time": iso_now(now), "what": "intake", "card": None, "result": "errors" if errors else "ok",
            "detail": detail, "cost": result.get("cost", 0.0), "reason": ""}


class Intake:
    def __init__(self, paths: Paths, store: Store, gh: Callable[[list], str], agent: Callable[[], AgentResult],
                 clock: Callable[[], datetime], tz: Optional[tzinfo] = None):
        self.paths, self.store, self.gh, self.agent, self.clock, self.tz = paths, store, gh, agent, clock, tz
        self.state = self._load()

    @property
    def _file(self):
        return self.paths.cache_dir / "intake.json"

    @property
    def request_file(self):
        return self.paths.cache_dir / "intake-request"

    def _load(self) -> dict:
        try:
            return json.loads(self._file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"seen": [], "last_run": None, "first_done": False, "last_result": None}

    def _save(self) -> None:
        atomic_write(self._file, json.dumps(self.state))

    def due(self) -> bool:
        self.state = self._load()   # 'board intake --now' or another process may have run since
        if self.request_file.exists() or self.state.get("last_run") is None:
            return True
        local = self.clock().astimezone(self.tz)
        boundary = datetime.combine(local.date(), INTAKE_TIME, tzinfo=local.tzinfo)
        if boundary > local:
            boundary -= timedelta(days=1)
        return self.state["last_run"] < boundary.timestamp()

    def _unique_id(self, base: str, title: str) -> str:
        base = base or self.store.new_id(title)
        candidate, n = base, 1
        while self.store.taken(candidate):
            n += 1
            candidate = f"{base}-{n}"
        return candidate

    def run(self) -> dict:
        self.paths.cache_dir.mkdir(parents=True, exist_ok=True)
        with open(self.paths.cache_dir / "intake.lock", "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {"skipped": "another intake is running"}
            try:
                self.state = self._load()   # what the other runs remembered, not what this object read earlier
                now = self.clock()
                self.request_file.unlink(missing_ok=True)
                result = None
                try:
                    result = self._run(now)
                    return result
                except Exception as e:
                    result = {"created": [], "errors": [f"intake stopped: {_error_text(e)}"], "cost": 0.0}
                    raise
                finally:
                    # Recorded whatever happened: a failing run must not start again (and pay again) every tick.
                    self.state["last_run"] = now.timestamp()
                    self._save()
                    activity.record(self.paths, _activity_entry(now, result))
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _run(self, now: datetime) -> dict:
        errors, items = [], []
        github_ok = True
        cfg = config.get()
        for args, convert, label in ((gh_issues_args(cfg), _github_issue, "GitHub issues"),
                                     (gh_reviews_args(cfg), _github_review, "GitHub review requests")):
            try:
                items += [convert(raw) for raw in json.loads(self.gh(args))]
            except Exception as e:  # reported; the other sources still run
                github_ok = False
                errors.append(f"{label}: {_error_text(e)}")
        cost = 0.0
        try:
            result = self.agent()
            cost = result.cost
            if result.ok:
                items += [_agent_item(raw) for raw in result.items]
            if result.detail:   # a failure, or items it dropped, or sources it could not read
                errors.append(f"Slack/Linear: {result.detail}")
        except Exception as e:
            errors.append(f"Slack/Linear: {_error_text(e)}")

        known = set()
        for card, _ in [*self.store.load_all().cards, *self.store.load_all_archived().cards]:
            known.update(norm_url(u) for u in [*card.links, *([card.source] if card.source else [])])
        seen = set(self.state["seen"])
        first = not self.state.get("first_done")
        cutoff = now - timedelta(days=FIRST_RUN_DAYS)
        created, skipped_old = [], 0
        stamp = iso_now(now)
        try:
            for item in items:
                url = norm_url(item.url)
                if url in known:
                    seen.add(url)   # a card has it: it must not come back if the user removes that link
                    continue
                if url in seen:
                    continue
                if first and item.updated is not None and item.updated < cutoff and item.kind not in URGENT_KINDS:
                    seen.add(url)
                    skipped_old += 1
                    continue
                title = clean_title(item.title)
                card_id = self._unique_id(item.id_base, title)
                card = Card(id=card_id, title=title, kind=item.kind, stage=item.stage, priority=item.priority,
                            dir=config.get().default_dir, links=[], sessions=[], created=stamp, updated=stamp, body=item.body,
                            source=item.url, updated_by="refresher")
                try:
                    self.store.save(card, None)
                except (CardError, ValueError, ConflictError) as e:
                    errors.append(f"{card_id}: {e}")   # one bad item; the others still become cards
                    continue
                seen.add(url)
                created.append(card_id)
        finally:
            if github_ok:
                self.state["first_done"] = True   # the cutoff applies until GitHub could be read once
            self.state["seen"] = sorted(seen)
            self.state["last_result"] = {"time": stamp, "created": created, "skipped_old": skipped_old,
                                         "errors": errors, "cost": cost}
        return self.state["last_result"]
