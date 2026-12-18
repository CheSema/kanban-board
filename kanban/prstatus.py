"""PR status from GitHub via 'gh', cached on disk; at most one call per PR per TTL."""
import json
import re
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Callable, Iterable, Optional

from kanban import config
from kanban.fsutil import atomic_write
from kanban.model import Card, row_of
from kanban.paths import Paths

PR_URL_RE = re.compile(r"^https://github\.com/[^/\s]+/[^/\s]+/pull/\d+/?$")
ISSUE_URL_RE = re.compile(r"^https://github\.com/[^/\s]+/[^/\s]+/issues/\d+/?$")
_FAIL = {"FAILURE", "ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE"}
_PENDING_STATES = {"PENDING", "EXPECTED"}
_PR_PARTS = re.compile(r"^https://github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)/?$")
# Re-read intervals beyond the cache TTL: GitHub's GraphQL budget (5000 points an hour) is shared with
# everything else the user runs with `gh`.
TTL_DONE = 6 * 3600   # a merged or closed PR or issue rarely changes
TTL_SLOW = 3600       # links the caller marks slow (untriaged suggestions)
FETCH_WORKERS = 8     # links read from GitHub at the same time
THREADS_QUERY = (
    "query($owner: String!, $name: String!, $number: Int!) { repository(owner: $owner, name: $name) {"
    " pullRequest(number: $number) { author { login } isDraft headRefOid isInMergeQueue mergeQueueEntry { position }"
    " reviewThreads(first: 100) { nodes { isResolved"
    " opener: comments(first: 1) { nodes { author { __typename login } } }"
    " latest: comments(last: 1) { nodes { author { login } } } } }"
    " latestReviews(first: 50) { nodes { state author { __typename login } commit { oid } } } } } }")


@dataclass
class PRStatus:
    """Status of a watched GitHub PR or issue (kind "issue": review and checks stay empty)."""
    url: str
    state: str
    review: str
    checks: str
    fetched: float
    head: str = ""
    comments: int = 0
    reviews: int = 0
    kind: str = "pr"
    checks_total: int = 0
    checks_pending: int = 0
    checks_failed: int = 0
    # Open PRs: unresolved review threads where the PR author did not answer last (None: not read yet),
    # and the reviewers whose latest review requests changes.
    bot_threads: Optional[int] = None
    human_threads: Optional[int] = None
    changes_by: list = field(default_factory=list)
    head_ref: str = ""   # the PR's head branch
    open_threads: Optional[int] = None    # all unresolved review threads: they block the merge
    in_queue: bool = False                # in the merge queue
    queue_position: Optional[int] = None
    # The rounds of a review. bot_review: the verdict of the review bots: "approved" (the head commit),
    # "approved_old" (a commit before the last push), "changes", "commented", "" (none).
    bot_review: str = ""
    bot_answered: Optional[int] = None    # unresolved bot threads that the PR author answered: the bot's turn
    human_answered: Optional[int] = None  # unresolved human threads that the author answered: the reviewer's turn
    human_reviewers: list = field(default_factory=list)   # the people who reviewed, whatever they said
    draft: bool = False
    # The user as a reviewer of this PR (review cards): the user's latest review, whether the PR was
    # pushed after it, the user's unresolved threads, and how many of them somebody answered.
    my_review: str = ""
    my_review_old: bool = False
    my_threads: Optional[int] = None      # None: not read, or the user's login is not known
    my_answered: Optional[int] = None
    labels: list = field(default_factory=list)   # PR labels, lower case


def is_pr_url(url: str) -> bool:
    return bool(PR_URL_RE.match(url))


def is_issue_url(url: str) -> bool:
    return bool(ISSUE_URL_RE.match(url))


def gh_json(args: list) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True, timeout=30).stdout


def _check_counts(rollup: list) -> tuple:
    failed = sum(1 for c in rollup if c.get("conclusion") in _FAIL or c.get("state") in _FAIL)
    pending = sum(1 for c in rollup if (c.get("__typename") == "CheckRun" and c.get("status") != "COMPLETED")
                  or c.get("state") in _PENDING_STATES)
    return len(rollup), pending, failed


def _checks(rollup: list) -> str:
    if not rollup:
        return "none"
    pending = False
    for c in rollup:
        if c.get("conclusion") in _FAIL or c.get("state") in _FAIL:
            return "fail"
        if c.get("__typename") == "CheckRun" and c.get("status") != "COMPLETED":
            pending = True
        if c.get("state") in _PENDING_STATES:
            pending = True
    return "pending" if pending else "pass"


def _first_author(conn: dict) -> dict:
    nodes = (conn or {}).get("nodes") or []
    return (nodes[0].get("author") or {}) if nodes else {}


def _is_bot(author: dict) -> bool:
    login = author.get("login") or ""
    return author.get("__typename") == "Bot" or login.lower() in config.get().bots or login.endswith("[bot]")


def review_threads(answer: dict, me: str = "") -> dict:
    """Review state of a PR from the GraphQL answer: bot and human threads that wait for the PR
    author, reviewers requesting changes, all open (unresolved) threads, and the merge queue.

    A thread waits for the author while it is unresolved and the author did not write its last
    comment. Who opened the thread decides bot or human. Every unresolved thread blocks the merge.
    Also the rounds of the review: the verdict of the review bots, the threads that the author answered
    (the turn of the bot or of the reviewer), and the people who reviewed. With `me` (the user's GitHub
    login) also the user's own review of the PR: see PRStatus.my_review."""
    pr = answer["data"]["repository"]["pullRequest"]
    author = ((pr.get("author") or {}).get("login") or "").lower()
    bot = human = unresolved = bot_answered = human_answered = 0
    for t in pr["reviewThreads"]["nodes"]:
        if t.get("isResolved"):
            continue
        unresolved += 1
        by_bot = _is_bot(_first_author(t.get("opener")))
        if (_first_author(t.get("latest")).get("login") or "").lower() == author:
            # The author wrote last: now it is the turn of whoever opened the thread.
            bot_answered, human_answered = bot_answered + by_bot, human_answered + (not by_bot)
        elif by_bot:
            bot += 1
        else:
            human += 1
    reviews = [r for r in pr["latestReviews"]["nodes"] if (r.get("author") or {}).get("login")]
    changes = sorted({r["author"]["login"] for r in reviews if r.get("state") == "CHANGES_REQUESTED"} - {author})
    head = pr.get("headRefOid") or ""
    verdicts = set()
    for r in reviews:
        if not _is_bot(r["author"]):
            continue
        state = r.get("state")
        if state == "APPROVED":
            on_head = not head or ((r.get("commit") or {}).get("oid") or head) == head
            verdicts.add("approved" if on_head else "approved_old")
        elif state in ("CHANGES_REQUESTED", "COMMENTED"):
            verdicts.add("changes" if state == "CHANGES_REQUESTED" else "commented")
    bot_review = next((v for v in ("changes", "approved", "approved_old", "commented") if v in verdicts), "")
    people = sorted({r["author"]["login"] for r in reviews
                     if not _is_bot(r["author"]) and r["author"]["login"].lower() != author
                     and r.get("state") in ("APPROVED", "CHANGES_REQUESTED", "COMMENTED")})
    mine = {}
    me = me.lower()
    if me:
        own = [t for t in pr["reviewThreads"]["nodes"] if not t.get("isResolved")
               and (_first_author(t.get("opener")).get("login") or "").lower() == me]
        review = next((r for r in reviews if r["author"]["login"].lower() == me), None)
        mine = {"my_review": (review or {}).get("state") or "",
                "my_review_old": bool(review and head and ((review.get("commit") or {}).get("oid") or head) != head),
                "my_threads": len(own),
                "my_answered": sum(1 for t in own if (_first_author(t.get("latest")).get("login") or "").lower() != me)}
    entry = pr.get("mergeQueueEntry") or {}
    return {**mine, "bot_threads": bot, "human_threads": human, "changes_by": changes, "open_threads": unresolved,
            "in_queue": bool(pr.get("isInMergeQueue")), "queue_position": entry.get("position"),
            "bot_review": bot_review, "bot_answered": bot_answered, "human_answered": human_answered,
            "human_reviewers": people, "draft": bool(pr.get("isDraft"))}


class PRStatusCache:
    def __init__(self, paths: Paths, run_gh: Callable[[list], str] = gh_json, ttl: float = 600):
        self.paths = paths
        self.run_gh = run_gh
        self.ttl = ttl
        self.me = lambda: ""   # the user's GitHub login, for the user's own reviews (the App sets it)
        self.errors = {}
        self._failed_at = {}
        self._refresh_lock = threading.Lock()
        self._entries = self._load()

    @property
    def _file(self):
        return self.paths.cache_dir / "prs.json"

    def _load(self) -> dict:
        try:
            return {u: PRStatus(**e) for u, e in json.loads(self._file.read_text(encoding="utf-8")).items()}
        except (FileNotFoundError, ValueError, TypeError):
            return {}

    def _save(self) -> None:
        atomic_write(self._file, json.dumps({u: asdict(e) for u, e in self._entries.items()}))

    def cached(self, url: str) -> Optional[PRStatus]:
        return self._entries.get(url.rstrip("/"))

    def _ttl(self, old: Optional[PRStatus], url: str, slow) -> float:
        if old is not None and old.state not in ("OPEN", ""):
            return TTL_DONE
        return TTL_SLOW if url in slow else self.ttl

    def _read(self, url: str, now: float, threads_for) -> PRStatus:
        """One link from GitHub (raises on a failed or bad answer)."""
        if is_issue_url(url):
            data = json.loads(self.run_gh(["issue", "view", url, "--json", "state,comments"]))
            return PRStatus(url=url, state=data.get("state", ""), review="", checks="", fetched=now,
                            comments=len(data.get("comments") or []), kind="issue")
        data = json.loads(self.run_gh(["pr", "view", url, "--json",
                                       "state,reviewDecision,statusCheckRollup,headRefOid,headRefName,"
                                       "comments,reviews,labels"]))
        threads = {}   # closed or merged, or not asked for: no review state to read
        if data.get("state") == "OPEN" and url in threads_for:
            owner, name, number = _PR_PARTS.match(url).groups()
            threads = review_threads(json.loads(self.run_gh(
                ["api", "graphql", "-f", f"query={THREADS_QUERY}", "-F", f"owner={owner}",
                 "-F", f"name={name}", "-F", f"number={number}"])), self.me())
        rollup = data.get("statusCheckRollup") or []
        total, pending, failed = _check_counts(rollup)
        return PRStatus(url=url, state=data.get("state", ""), review=data.get("reviewDecision") or "",
                        checks=_checks(rollup), fetched=now,
                        head=data.get("headRefOid") or "", comments=len(data.get("comments") or []),
                        reviews=len(data.get("reviews") or []), checks_total=total,
                        checks_pending=pending, checks_failed=failed,
                        head_ref=data.get("headRefName") or "",
                        labels=[(l.get("name") or "").lower() for l in data.get("labels") or []],
                        **threads)

    def refresh_stale(self, urls: Iterable[str], now: float, threads_for=frozenset(), slow=frozenset(),
                      force: bool = False) -> None:
        """Re-read the links whose entries are older than their interval; with `force`, every link that is
        not merged or closed ("read PRs now"). Review threads and the merge queue (one more GraphQL
        call) are read only for the open PRs in `threads_for`. FETCH_WORKERS links are read at a time."""
        with self._refresh_lock:   # one poll at a time; readers in other threads use the swapped-in dict
            entries = dict(self._entries)
            todo = []
            for url in sorted({u.rstrip("/") for u in urls if is_pr_url(u) or is_issue_url(u)}):
                old = entries.get(url)
                done = old is not None and old.state not in ("OPEN", "")
                if old is not None and (done or not force) and now - old.fetched <= self._ttl(old, url, slow):
                    continue
                if not force and now - self._failed_at.get(url, float("-inf")) <= self.ttl:
                    continue  # failed recently: do not call gh again for every refresh
                todo.append(url)
            if not todo:
                return

            def read(url):
                try:
                    return url, self._read(url, now, threads_for), None
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError, OSError,
                        KeyError, TypeError, AttributeError) as e:
                    return url, None, e
            with ThreadPoolExecutor(max_workers=min(FETCH_WORKERS, len(todo))) as pool:
                results = list(pool.map(read, todo))
            changed = False
            for url, status, error in results:
                if error is not None:
                    self.errors[url] = getattr(error, "stderr", None) or str(error)
                    self._failed_at[url] = now
                    continue
                self.errors.pop(url, None)
                self._failed_at.pop(url, None)
                entries[url] = status
                changed = True
            if changed:
                self._entries = entries
                self._save()

    def fingerprint(self) -> list:
        """What the board shows of all PRs; a re-check that finds no change keeps it the same."""
        return sorted((u, e.state, e.review, e.checks, e.bot_threads, e.human_threads, tuple(e.changes_by))
                      for u, e in self._entries.items())

    def link_fingerprint(self, url: str):
        """What counts as a change of a PR or issue: counts and states, never edit times."""
        e = self._entries.get(url.rstrip("/"))
        if e is None:
            return None
        return (e.state, e.head, e.review, e.checks, e.comments, e.reviews)


def card_prs(card: Card) -> list:
    """The PRs of a card: its PR links, and for a review card the PR in its source (a review card is
    about that PR; the intake and the review search put it there)."""
    urls = [u.rstrip("/") for u in card.links if is_pr_url(u)]
    if row_of(card.kind) == "review" and card.source and is_pr_url(card.source) and card.source.rstrip("/") not in urls:
        urls.insert(0, card.source.rstrip("/"))
    return urls


def suggest(card: Card, statuses: list):
    pr_links = set(card_prs(card))
    by_url = {s.url: s for s in statuses}
    if not pr_links or not pr_links <= set(by_url):
        return None
    states = {by_url[u].state for u in pr_links}
    loop = ("pr", "review", "merge-queue")
    if row_of(card.kind) == "work" and card.stage in loop and states == {"MERGED"}:
        return ("backports", "all PRs merged")
    if row_of(card.kind) == "work" and card.stage in loop:
        # pr = the user's move, review = the reviewers' move, merge-queue = nobody's: the queue merges it
        # (user, 2026-12-14 and 2026-12-15).
        own = [by_url[u] for u in pr_links]
        pairs = sync_pairs(own)
        queueable = [s for s in own if s.state == "OPEN" and s.url not in pairs]   # a sync PR is not queued itself
        queued = bool(queueable) and all(s.in_queue for s in queueable)
        left = pr_left(card, own)
        if card.stage == "merge-queue":
            if queued or left is None:
                return None
            return ("pr", left["actionable"][0]) if left["actionable"] else ("review", "the PR left the merge queue")
        if queued:
            return ("merge-queue", "in the merge queue")
        if left is not None and card.stage == "pr" and not left["items"]:
            return ("review", "nothing left for you")
        if left is not None and card.stage == "review" and left["actionable"]:
            return ("pr", left["actionable"][0])
    if row_of(card.kind) == "review" and card.stage in ("posted", "merge-queue"):
        # The review is posted. The rest is the author's and the merge queue's: follow the PR to its end.
        if states <= {"MERGED", "CLOSED"}:
            return ("done", "PR merged" if states == {"MERGED"} else "PR closed")
        open_prs = [by_url[u] for u in pr_links if by_url[u].state == "OPEN"]
        queued = all(s.in_queue for s in open_prs)
        if card.stage == "posted" and queued:
            return ("merge-queue", "in the merge queue")
        if card.stage == "merge-queue" and not queued:
            return ("posted", "the PR left the merge queue")
    return None


def failing_key(statuses: Iterable) -> str:
    """What a CI verdict is about: head commit and failed-check count of each failing PR.

    A new push or a new failure changes the key, so an old verdict no longer applies."""
    return ",".join(sorted(f"{s.head}:{s.checks_failed}" for s in statuses))


def has_security_label(statuses: Iterable) -> bool:
    """A PR among the statuses (None: not read yet) carries a security label (see config)."""
    cfg = config.get()
    for s in statuses:
        if s is not None and cfg.not_security_label not in s.labels and cfg.security_labels.intersection(s.labels):
            return True
    return False


def _pr_number(url: str) -> int:
    return int(_PR_PARTS.match(url).group(3))


def sync_pairs(statuses: list) -> dict:
    """{sync PR url: the PR it carries} for the sync PRs whose origin PR is among the statuses: the two
    are one change. A sync PR lives in the configured sync repository, and its head branch names
    the number of a PR of the default repository (config: sync_head, sync_repo, default_repo)."""
    cfg = config.get()
    if not (cfg.sync_head and cfg.sync_repo and cfg.default_repo):
        return {}
    head = re.compile(cfg.sync_head)
    sync_prefix, origin_prefix = (f"https://github.com/{repo}/pull/" for repo in (cfg.sync_repo, cfg.default_repo))
    urls = {s.url.rstrip("/") for s in statuses}
    pairs = {}
    for s in statuses:
        m = head.match(s.head_ref or "")
        if m and s.url.startswith(sync_prefix) and origin_prefix + m.group(1) in urls:
            pairs[s.url.rstrip("/")] = origin_prefix + m.group(1)
    return pairs


def pr_ref(url: str) -> str:
    """The short reference of a PR, from the repository table of the config: "#N", "private#N", "name#N"."""
    return config.get().ref(url)


def _count(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def pr_left(card: Card, statuses: list) -> Optional[dict]:
    """What is left for the user on the card's open PRs, or None when it has none.

    items: everything not done yet, as short lines; actionable: the items that need the user (not
    "CI running" or "not read yet"); commands: the actionable items as commands for "My move";
    text: one line for the card. A CI failure judged unrelated with 'board ci' counts as done."""
    pairs = sync_pairs(statuses)
    # A sync PR right after its public PR.
    open_prs = sorted((s for s in statuses if s.kind == "pr" and s.state == "OPEN"),
                      key=lambda s: (_pr_number(pairs.get(s.url, s.url)), s.url in pairs))
    if not open_prs:
        return None
    failing = [s for s in open_prs if s.checks == "fail"]
    verdict = card.ci_verdict if failing and card.ci_verdict and card.ci_head == failing_key(failing) else None
    items, actionable, commands = [], [], []

    def add(text: str, needs_user: bool, command: str = "") -> None:
        items.append(text)
        if needs_user:
            actionable.append(text)
            commands.append(command)

    for s in open_prs:
        pre = "sync PR: " if s.url in pairs else (f"#{_pr_number(s.url)}: " if len(open_prs) > 1 else "")
        if s.checks == "pending":
            add(pre + (f"CI running ({s.checks_pending} of {s.checks_total})" if s.checks_total else "CI running"), False)
        elif s.checks == "fail" and verdict != "unrelated":
            failed = f"{s.checks_failed} failed" if s.checks_failed else "failed"
            add(pre + f"fix CI: {failed}" + (" (related)" if verdict == "related" else ", not judged"), True,
                f"{'Fix' if verdict == 'related' else 'Check'} the CI failure on {pr_ref(s.url)}")
        if s.bot_threads is None or s.human_threads is None:
            add(pre + "review threads not read yet", False)
        else:
            if s.bot_threads:
                add(pre + "answer " + _count(s.bot_threads, "bot thread"), True,
                    f"Answer {_count(s.bot_threads, 'bot thread')} on {pr_ref(s.url)}")
            if s.human_threads:
                add(pre + "answer " + _count(s.human_threads, "review thread"), True,
                    f"Answer {_count(s.human_threads, 'review thread')} on {pr_ref(s.url)}")
        if s.changes_by:
            add(pre + "changes requested by " + ", ".join(s.changes_by), True,
                f"Address the changes {', '.join(s.changes_by)} requested on {pr_ref(s.url)}")
    blocking = sum(s.open_threads or 0 for s in open_prs)
    if items:
        text = " · ".join(items)
    elif all(s.in_queue for s in open_prs):
        text = ", ".join(pr_state_label(s) for s in open_prs)
    elif all(s.review == "APPROVED" for s in open_prs):
        text = f"approved — {_count(blocking, 'open discussion')} block merge" if blocking else "approved — ready to merge"
    else:
        text = "nothing left for you — waiting for review" + (f"; {_count(blocking, 'open discussion')}" if blocking else "")
    return {"items": items, "actionable": actionable, "commands": commands, "text": text}


def pr_status_rows(card: Card, statuses: list) -> list:
    """The card's status block for its open PRs: a "CI" row and a "Review" row, each
    {"label", "parts": [{"pr", "text", "tone", "title"}]}. One part per fact; `pr` names the PR when the
    card has several open ones ("sync" for a sync PR). tone: todo (the user must act), wait, done."""
    pairs = sync_pairs(statuses)
    open_prs = sorted((s for s in statuses if s.kind == "pr" and s.state == "OPEN"),
                      key=lambda s: (_pr_number(pairs.get(s.url, s.url)), s.url in pairs))
    if not open_prs:
        return []
    failing = [s for s in open_prs if s.checks == "fail"]
    verdict = card.ci_verdict if failing and card.ci_verdict and card.ci_head == failing_key(failing) else None
    ci, review = [], []
    for s in open_prs:
        sync = s.url in pairs
        tag = "sync" if sync else (pr_ref(s.url) if len(open_prs) > 1 else "")

        def part(text: str, tone: str, title: str = "") -> dict:
            return {"pr": tag, "text": text, "tone": tone, "title": title}

        if s.checks == "pending":
            ci.append(part(f"running, {s.checks_pending} of {s.checks_total} left" if s.checks_total else "running", "wait"))
        elif s.checks == "fail":
            failed = f"{s.checks_failed} failed" if s.checks_failed else "failed"
            running = f", {s.checks_pending} running" if s.checks_pending else ""
            if verdict == "unrelated":
                ci.append(part(f"{failed}, unrelated{running}", "done", card.ci_note or ""))
            else:
                ci.append(part(f"{failed}, {'related' if verdict == 'related' else 'not judged'}{running}", "todo",
                               card.ci_note or "" if verdict else ""))
        elif s.checks == "pass":
            ci.append(part("green", "done"))
        if s.in_queue:
            review.append(part(pr_state_label(s), "done"))
            continue
        if s.bot_threads is None or s.human_threads is None:
            if not sync:
                review.append(part("threads not read yet", "wait"))
            continue
        todo = []
        if s.bot_threads:
            todo.append(part(_count(s.bot_threads, "bot thread") + " to answer", "todo"))
        if s.human_threads:
            todo.append(part(_count(s.human_threads, "review thread") + " to answer", "todo"))
        if s.changes_by:
            todo.append(part("changes requested by " + ", ".join(s.changes_by), "todo"))
        if todo:
            review += todo
        elif not sync:   # nobody reviews a sync PR
            blocking = s.open_threads or 0
            if s.review == "APPROVED":
                review.append(part(f"approved, {_count(blocking, 'open discussion')} block merge", "wait") if blocking
                              else part("approved", "done"))
            else:
                review.append(part("waiting for review" + (f", {_count(blocking, 'open discussion')}" if blocking else ""),
                                   "wait"))
    return [{"label": label, "parts": parts} for label, parts in (("CI", ci), ("Review", review)) if parts]


def pr_state_label(s: PRStatus) -> str:
    """One short state of a PR for the board: merged, in the merge queue, approved, blocked by open discussions."""
    if s.state != "OPEN":
        return s.state.lower()
    if s.in_queue:
        return f"in merge queue (#{s.queue_position})" if s.queue_position else "in merge queue"
    blocking = s.open_threads or 0
    if s.review == "APPROVED":
        return f"approved; {_count(blocking, 'open discussion')} block merge" if blocking else "approved"
    if blocking:
        return _count(blocking, "open discussion")
    if s.review == "CHANGES_REQUESTED":
        return "changes requested"
    return "open"
