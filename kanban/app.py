"""The board's single entry for reading and changing it; used by the CLI, the server and the TUI."""
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timezone
from typing import Callable, Optional

from kanban import actions, activity, config, intake, journal, newcard, report, view
from kanban.background import Background, Tabs
from kanban.backports import BackportCache
from kanban.family import SyncCache, card_families
from kanban.fsutil import atomic_write
from kanban.launcher import Launcher
from kanban.live import LiveRegistry
from kanban.model import DEFAULT_PRIORITY, SIDE_STAGES, Card, CardError, row_of, stages_of
from kanban.pages import card_pages
from kanban.paths import Paths
from kanban.moves import look_key
from kanban.prstatus import PRStatusCache, card_prs, failing_key, gh_json, is_issue_url, is_pr_url, pr_left
from kanban.refresher import read_status
from kanban.sessions import SessionIndex
from kanban.store import CARD_ID_RE, ConflictError, Store

_RUN_RE = re.compile(r"^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/actions/runs/(\d+)(?:/job/\d+)?$")
_OWN_CARD_PAGE = re.compile(r"^http://(?:127\.0\.0\.1|localhost)(?::\d+)?/card/([A-Za-z0-9._-]+)(?:[/?#].*)?$")   # a card's page on the board
_REPO_RE = re.compile(r"^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/(?:pull|issues)/\d+$")


def _repo_of(url: str):
    m = _REPO_RE.match(url)
    return m.group(1) if m else None


class App:
    def __init__(self, paths: Paths, launcher: Optional[Launcher] = None, run_gh=None,
                 clock: Optional[Callable[[], datetime]] = None, actor: str = "session",
                 background: Optional[Background] = None):
        self.paths = paths
        self.actor = actor
        self.store = Store(paths)
        self.index = SessionIndex(paths)
        self.registry = LiveRegistry(paths)
        self.prs = PRStatusCache(paths, run_gh) if run_gh else PRStatusCache(paths)
        self.prs.me = self._my_login
        self.backports = BackportCache(paths, run_gh) if run_gh else BackportCache(paths)
        self.syncs = SyncCache(paths, run_gh) if run_gh else SyncCache(paths)
        self.launcher = launcher or Launcher()
        # Claude Code's list of sessions (background.py). None: the board shows no session states
        # and treats every session as one that does not run in the background.
        self.background = background
        self._listing = (float("-inf"), {}, "")   # (read at, session id -> Listed, error)
        # Held for the whole read: readers at the same time share one `claude agents`, and a reset
        # (a session was stopped) waits for a read in flight, so that read cannot bring the old list back.
        self._listing_lock = threading.Lock()
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.gh = run_gh or gh_json   # runs `gh <args>` and returns its output
        self._lock = threading.Lock()
        self.pr_wake = threading.Event()   # set by "read PRs now": the server's PR poller wakes at once

    def _my_login(self) -> str:
        """The user's GitHub login, from the review interests file ("" when there is none): the board
        needs it to follow the user's own reviews."""
        from kanban.review_search import Interests
        try:
            return Interests.load(self.paths.review_interests).login
        except (OSError, ValueError):
            return ""

    def pr_left(self, card_id: str):
        """What is left for the user on the card's open PRs, from the cached poll (None: no open PR, a review
        card, or an archived card)."""
        if not self.store.exists(card_id):
            return None   # archived: 'board show' still prints it
        card, _ = self.store.load(card_id)
        if row_of(card.kind) != "work":
            return None
        statuses = [s for s in (self.prs.cached(u) for u in card.links if is_pr_url(u)) if s is not None]
        return pr_left(card, statuses)

    def read_link(self, card_id: str, url: str, what: str = "") -> str:
        """Read a GitHub page that is on the card, with fixed `gh` flags.

        The refresh run gets only this command, not raw `gh`: raw `gh` contacts any host named
        in a URL, which prompt-injected text could use to send data out.
        """
        card, _ = self.store.load(card_id)
        url = url.rstrip("/")
        links = [*card.links, *([card.source] if card.source else [])]
        if os.environ.get("KANBAN_REFRESH") == "1":
            # Only the links the card had when the run started: a link the run added cannot widen its reads.
            links = json.loads(os.environ.get("KANBAN_REFRESH_LINKS", "[]"))
        on_card = {u.rstrip("/") for u in links}
        if what == "run":
            m = _RUN_RE.match(url)
            repos = {r.lower() for r in (_repo_of(u) for u in on_card) if r}
            if not m or m.group(1).lower() not in repos:
                raise ValueError("a run URL must belong to a repository linked on this card")
            return self.gh(["run", "view", m.group(2), "--repo", m.group(1)])
        if url not in on_card:
            raise ValueError(f"{url} is not a link of card {card_id!r}")
        if is_pr_url(url):
            args = {"": ["pr", "view", url, "--comments"], "comments": ["pr", "view", url, "--comments"],
                    "checks": ["pr", "checks", url], "diff": ["pr", "diff", url],
                    "files": ["pr", "diff", url, "--name-only"]}.get(what)
        elif is_issue_url(url):
            args = {"": ["issue", "view", url, "--comments"], "comments": ["issue", "view", url, "--comments"]}.get(what)
        else:
            raise ValueError("only GitHub PR and issue links can be read")
        if args is None:
            raise ValueError(f"cannot read {what!r} of {url}")
        try:
            return self.gh(args)
        except subprocess.CalledProcessError as e:
            # `gh pr checks` exits 8 while checks run and 1 when some failed, and still prints the table.
            if args[:2] == ["pr", "checks"] and e.returncode in (1, 8) and e.output:
                return e.output
            raise

    def _intake_status(self):
        try:
            return json.loads((self.paths.cache_dir / "intake.json").read_text(encoding="utf-8")).get("last_result")
        except (FileNotFoundError, ValueError):
            return None

    def request_refresh(self, card_id: Optional[str]) -> dict:
        """Ask the refresher in the board server to refresh a card (None: all cards) now."""
        name = "_all"
        if card_id is not None:
            if not self.store.exists(card_id):
                raise ValueError(f"no card {card_id!r}")
            name = card_id
        atomic_write(self.paths.cache_dir / "refresh-requests" / name, actions.iso_now(self.clock()))
        return {"ok": True, "requested": name}

    def request_refresh_stage(self, row: str, stage: str) -> dict:
        """Ask the refresher to refresh every card of one column now."""
        if row not in ("work", "review") or stage not in stages_of("review" if row == "review" else "fix"):
            raise ValueError(f"no column {stage!r} in the {row!r} row")
        cards = [c.id for c, _ in self.store.load_all().cards if row_of(c.kind) == row and c.stage == stage]
        for card_id in cards:
            atomic_write(self.paths.cache_dir / "refresh-requests" / card_id, actions.iso_now(self.clock()))
        return {"ok": True, "requested": f"{row}/{stage}", "count": len(cards)}

    SUMMARY_CONTROLS = {"pause": "_pause", "resume": "_resume", "clear": "_clear"}

    def control_summaries(self, what: str) -> dict:
        """Pause or resume the background summary runs, or drop the waiting ones (the refresher in the
        board server reads the request at its next step)."""
        if what not in self.SUMMARY_CONTROLS:
            raise ValueError("summaries: 'do' is pause, resume or clear")
        folder = self.paths.cache_dir / "refresh-requests"
        if what in ("pause", "resume"):   # the last word counts
            (folder / self.SUMMARY_CONTROLS["resume" if what == "pause" else "pause"]).unlink(missing_ok=True)
        atomic_write(folder / self.SUMMARY_CONTROLS[what], actions.iso_now(self.clock()))
        return {"ok": True, "requested": what}

    # Review cards nobody has taken up yet: their PRs are re-read hourly, not every 10 minutes.
    SLOW_REVIEW_STAGES = ("new", "taken")

    def card_for(self, url: str) -> dict:
        """The card of a browser page, for the Chrome extension: the card that has the page's issue, PR or
        Slack thread, the user's move on it, and whether a card can be made. When several cards have the
        page, the best one is `card` and the rest are `others`: a card with the page as its source comes
        before a card that links it, and that before a card where the page is a sync PR or a backport of one
        of its PRs; then an open card before a done one; then the card that changed last."""
        source = newcard.page_source(url)
        own = _OWN_CARD_PAGE.match(url or "")   # the board's own page of a card
        board = self.board()
        found = []
        for row in board["rows"]:
            for column in row["columns"]:
                for c in column["cards"]:
                    if own:
                        if c["id"] == own.group(1):
                            found.append(((0, False, ""), c))
                        continue
                    if not source:
                        continue
                    is_source = bool(c["source"]) and intake.norm_url(c["source"]) == source
                    if is_source or source in {intake.norm_url(l["url"]) for l in c["links"]}:
                        found.append(((0 if is_source else 1, c["stage"] == "done", c["updated"] or ""), c))
                    elif source in self._family_urls(c):   # a sync PR or a backport that the board found
                        found.append(((2, c["stage"] == "done", c["updated"] or ""), c))
        # Rank, open first, then the newest change (a later time sorts first).
        found.sort(key=lambda f: f[0][2], reverse=True)
        found.sort(key=lambda f: f[0][:2])
        card = found[0][1] if found else None
        move = next((m["action"] for m in board["my_move"] if card and m["id"] == card["id"]), None)
        return {"source": source, "card": card, "move": move,
                "others": [{"id": c["id"], "title": c["title"], "stage": c["stage"]} for _, c in found[1:]],
                "stages": list(stages_of(card["kind"])) if card else [],
                "can_create": card is None and newcard.can_make(source), "my_move": board["my_move"][:8]}

    @staticmethod
    def _family_urls(card_view: dict) -> set:
        """The sync PRs and the backports in the PR families of a card (view)."""
        urls = set()
        for family in card_view["families"]:
            urls.update(b["url"] for b in family["backports"])
            if family["sync"] is not None:
                urls.add(family["sync"]["url"])
                urls.update(b["url"] for b in family["sync"]["backports"])
        return {intake.norm_url(u) for u in urls}

    def pages(self, card_id: str) -> dict:
        """The pages of a card for the members of an iTerm2 workgroup (kanban/pages.py). KeyError: no such card."""
        if not self.store.exists(card_id):
            raise KeyError(card_id)
        return card_pages(self.store.load(card_id)[0], self.prs)

    def report(self, since: Optional[str] = None, until: Optional[str] = None) -> dict:
        """The work report for since..until (YYYY-MM-DD, both included; default: this week from Monday):
        `compact` is the weekly update (lines with links, and as Markdown and plain text), `markdown` the
        details per card."""
        first, last = report.default_period(self.clock().astimezone())
        try:
            first = date.fromisoformat(since) if since else first
            last = date.fromisoformat(until) if until else last
        except ValueError:
            raise ValueError("dates are YYYY-MM-DD") from None
        if last < first:
            raise ValueError("the period ends before it starts")
        compact = report.compact(self.paths, self.store, self.prs, first, last)
        return {"since": first.isoformat(), "until": last.isoformat(),
                "compact": dict(compact, markdown=report.to_markdown(compact), text=report.to_text(compact)),
                "markdown": report.build(self.paths, self.store, first, last)}   # the details

    def _journal_pr_changes(self, own: list, before: dict) -> None:
        """What GitHub changed on the PRs of the user's work cards since the last read: for the report."""
        stamp = actions.iso_now(self.clock())
        for card, url in own:
            old, new = before.get(url), self.prs.cached(url)
            if old is None or new is None:
                continue   # the first read is no change
            changes = []
            if new.state != old.state:
                changes.append({"MERGED": "merged", "CLOSED": "closed", "OPEN": "reopened"}.get(new.state, new.state.lower()))
            if new.review != old.review and new.review in ("APPROVED", "CHANGES_REQUESTED"):
                changes.append("approved" if new.review == "APPROVED" else "changes requested")
            if new.in_queue and not old.in_queue:
                changes.append("entered the merge queue")
            if changes:
                journal.record(self.paths, {"time": stamp, "card": card.id, "title": card.title, "kind": card.kind,
                                            "by": "github",
                                            "events": [{"what": "pr", "url": url, "change": c} for c in changes]})

    def refresh_prs(self, force: bool = False) -> None:
        """Re-read stale PR and issue links (force: every open one now, for "read PRs now")."""
        urls, threads_for, slow = [], set(), set()
        cards = [card for card, _ in self.store.load_all().cards]
        for card in cards:
            card_urls = [u.rstrip("/") for u in [*card.links, *([card.source] if card.source else [])]]
            urls += card_urls
            if row_of(card.kind) == "work":
                threads_for.update(card_urls)   # the "Left" line needs the review threads
            elif card.stage in self.SLOW_REVIEW_STAGES:
                slow.update(card_urls)
            elif card.stage in ("posted", "merge-queue"):
                threads_for.update(card_urls)   # a posted review follows its PR into the merge queue
        own = [(card, u.rstrip("/")) for card in cards if row_of(card.kind) == "work" for u in card.links if is_pr_url(u)]
        before = {url: self.prs.cached(url) for _, url in own}
        self.prs.refresh_stale(urls, time.time(), threads_for=threads_for, slow=slow - threads_for, force=force)
        self._journal_pr_changes(own, before)
        self._refresh_families(cards, force)

    def _refresh_families(self, cards: list, force: bool) -> None:
        """The PR families of the work cards (kanban/family.py): look up the sync PR of every PR, then the
        bot's cherry-pick and backport PRs of every merged PR and merged sync PR. PRs that are only on done
        cards are read every 6 hours."""
        now = time.time()
        work = [card for card in cards if row_of(card.kind) == "work"]
        closed = ("done", "deferred")
        pr_links = lambda group: {u.rstrip("/") for card in group for u in card.links if is_pr_url(u)}
        active = pr_links(c for c in work if c.stage not in closed)
        every = pr_links(work)
        self.syncs.refresh(every, now, force=force, slow=every - active)
        merged, merged_active = set(), set()

        class NoBackports:   # only the PRs and their sync PRs matter here
            cached = staticmethod(lambda url: None)
        for card in work:
            for family in card_families(card, self.prs, self.syncs, NoBackports):
                s = self.prs.cached(family["url"])
                found = [family["url"]] if s is not None and s.state == "MERGED" else []
                if family["sync"] is not None and family["sync"]["state"] == "MERGED":
                    found.append(family["sync"]["url"])
                merged.update(found)
                if card.stage not in closed:
                    merged_active.update(found)
        self.backports.refresh(merged, now, force=force, slow=merged - merged_active)

    def board(self, filters: view.Filters = view.Filters(), refresh_prs: bool = False) -> dict:
        if refresh_prs:
            self.refresh_prs()
        listing, listing_error = self.sessions_listed()
        with self._lock:
            sessions = self.index.refresh()
            loaded = self.store.load_all()
            result = view.build(loaded, sessions, self.registry, self.prs, filters, self.clock(), self.index.bad_lines,
                                refresh=read_status(self.paths, self.clock),
                                archived_sessions=self.store.archived_session_ids(), intake=self._intake_status(),
                                backports=self.backports, syncs=self.syncs,
                                states={sid: x.state for sid, x in listing.items()},
                                closable=frozenset(sid for sid, x in listing.items() if x.closable),
                                auto_moves=self._auto_moves())
            # The background sessions of the board's cards, for "Close sessions".
            mine = [listing[sid] for sid in self._linked_sessions(loaded) if sid in listing and listing[sid].closable]
            result["background"] = {"total": len(mine), "working": sum(1 for x in mine if x.state == "working")}
            # What the board's own runs (summaries, task search) cost this month, for the status line.
            result["spend"] = activity.month_cost(self.paths, self.clock().astimezone())
            result["version"] = hashlib.sha1(f"{result['version']} {result['spend']['total']:.2f}".encode()).hexdigest()
            if listing_error:
                result["errors"].append({"card": "", "message": f"session states: {listing_error}"})
            return result

    def _auto_moves_file(self):
        return self.paths.cache_dir / "auto-moves.json"

    AUTO_MOVE_FIELDS = ("key", "from", "to", "reason", "time")

    def _auto_moves(self) -> dict:
        """Card id -> the last move the board made by itself: {"key": "<from>><to>", "from", "to", "reason", "time"}.
        The file is a cache: an unreadable file or entry counts as no record (the cost: a card that the
        user moved back can move once more), and the next pass writes a good file."""
        try:
            data = json.loads(self._auto_moves_file().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except ValueError as e:
            print(f"board: {self._auto_moves_file()} is not readable ({e}): it counts as empty", file=sys.stderr)
            return {}
        if not isinstance(data, dict):
            return {}
        return {card: rec for card, rec in data.items()
                if isinstance(rec, dict) and all(isinstance(rec.get(f), str) for f in self.AUTO_MOVE_FIELDS)}

    def apply_suggestions(self) -> list:
        """Apply the stage suggestions that are facts of GitHub (a PR merged, entered or left the merge
        queue, nothing is left for the user, ...): the list of (card, from, to, reason) that moved.
        Called after the PR states are read. A suggestion that is the user's decision stays a button.

        The board makes a move once for each fact. When the card is back in the stage it came from and
        the same suggestion holds, somebody moved it back: the board leaves it there, and the suggestion
        stays a button. The fact is new again when the suggestion was gone in between.

        A card whose refresh run works now waits for the next pass: the run reads the card and writes it
        back, and a move in between would look to it like a change of the user."""
        board = self.board()
        cards = [c for row in board["rows"] for col in row["columns"] for c in col["cards"]]
        on_board = {c["id"] for c in cards}
        read = self._auto_moves()
        records = {card: rec for card, rec in read.items() if card in on_board}   # a card that is gone needs none
        dirty = records != read
        moved = []
        try:
            for card in cards:
                sug, last = card["suggestion"], records.get(card["id"])
                if not sug or not sug.get("auto"):
                    if last and card["stage"] != last["to"]:
                        del records[card["id"]]   # the fact is gone and the card is elsewhere: the next one is new
                        dirty = True
                    continue
                key = f"{card['stage']}>{sug['stage']}"
                if last and last["key"] == key:
                    continue                      # the board made this move, and the card was moved back
                if (card.get("refresh") or {}).get("state") == "running":
                    continue
                try:
                    actions.mutate(self.store, card["id"], lambda c, to=sug["stage"]: actions.move(c, to), self.clock(),
                                   int(card["mtime_ns"]), by="board")
                except (ConflictError, CardError, ValueError, KeyError):
                    continue                      # the card changed since the board was read: the next pass decides
                records[card["id"]] = {"key": key, "from": card["stage"], "to": sug["stage"], "reason": sug["reason"],
                                       "time": actions.iso_now(self.clock())}
                # At once, not after the loop: a failure later in the pass must not lose the record of this move.
                atomic_write(self._auto_moves_file(), json.dumps(records))
                dirty = False
                moved.append((card["id"], card["stage"], sug["stage"], sug["reason"]))
        finally:
            if dirty:
                atomic_write(self._auto_moves_file(), json.dumps(records))
        return moved

    @staticmethod
    def _linked_sessions(loaded) -> set:
        return {s.id for card, _ in loaded.cards for s in card.sessions}

    def close_sessions(self, session_id: Optional[str] = None, keep_tabs: bool = False) -> tuple:
        """Stop one background session, or every background session that a card links (None).
        The conversations stay: "Open session" continues them. Returns (how many were stopped, how many
        were kept for their tab, how many were kept for their work).
        `keep_tabs`, with "every": only the detached sessions that do nothing now. A session that an
        iTerm2 tab shows stays, with its tab. A session that works now stays too: the user closes a tab
        to let the session go on.
        ValueError: the session list cannot be read (an empty list would look like "nothing to close"),
        no card links the session, or a session or its tab did not close: the others are closed first."""
        if self.background is None:
            raise ValueError("this board cannot reach Claude Code's sessions")
        linked = self._linked_sessions(self.store.load_all())
        if session_id is not None:
            if session_id not in linked:
                raise ValueError("no card links this session: the board closes only the sessions of its cards")
            ids = [session_id]
        else:
            listing, error = self.sessions_listed(fresh=True)
            if error:
                raise ValueError(f"Claude Code's session list cannot be read: {error}")
            ids = sorted(sid for sid in linked if sid in listing and listing[sid].closable)
        stopped, kept, working, failed = 0, 0, 0, []
        tabs = Tabs(self.paths)
        if keep_tabs and session_id is None:
            # Asked before anything stops: when iTerm2 does not answer, nobody knows which sessions the
            # user has open, so nothing is closed.
            shown = {sid for sid in ids if tabs.get(sid) and self.launcher.tab_exists(tabs.get(sid))}
            busy = {sid for sid in ids if sid not in shown and listing[sid].state == "working"}
            ids, kept, working = [sid for sid in ids if sid not in shown | busy], len(shown), len(busy)
        try:
            for sid in ids:
                tab = tabs.get(sid)   # before the stop: the tab takes itself off the record when its session ends
                try:
                    stopped += 1 if self.background.stop(sid) else 0
                except (ValueError, OSError, subprocess.SubprocessError) as e:
                    failed.append(f"{sid[:8]}: {e}")
                    continue
                if tab:
                    try:
                        if self.launcher.tab_exists(tab):
                            self.launcher.close_tab(tab)   # it shows only a shell prompt now
                    except ValueError as e:
                        failed.append(f"{sid[:8]}: the session stopped, but its tab did not close: {e}")
                    tabs.forget(sid, tab)
        finally:
            self._forget_listing()   # the next board reads the list again, also after a failure
        if failed:
            raise ValueError(f"{stopped} closed, {len(failed)} with a problem: " + "; ".join(failed))
        return stopped, kept, working

    def _start_marker(self, card_id: str):
        if not CARD_ID_RE.match(card_id):
            raise ValueError(f"invalid card id {card_id!r}")
        return self.paths.cache_dir / "starting" / card_id

    def _claim_start(self, card_id: str, now: float) -> bool:
        """Claim the right to open a tab with a new session of the card; False while another start is
        young. A file, not memory: the server, the CLI and the terminal board are different processes."""
        marker = self._start_marker(card_id)
        marker.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                try:
                    claimed = float(marker.read_text(encoding="utf-8") or 0)
                except (FileNotFoundError, ValueError):
                    claimed = 0.0
                if now - claimed < self.START_SECONDS:
                    return False
                marker.unlink(missing_ok=True)   # an old claim: remove it, then try for a new one
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(repr(now))
            return True
        return False

    LISTING_SECONDS = 5   # how long the board trusts one reading of Claude Code's session list
    START_SECONDS = 10    # how long "New session" is refused for a card after it opened a tab for it

    def sessions_listed(self, fresh: bool = False) -> tuple:
        """(session id -> Listed, error text) from Claude Code's list of sessions; ({}, "") without it.
        A reading serves LISTING_SECONDS: the page asks for the board every few seconds."""
        if self.background is None:
            return {}, ""
        with self._listing_lock:
            read_at, listing, error = self._listing
            if fresh or time.monotonic() - read_at > self.LISTING_SECONDS:
                try:
                    listing, error = self.background.listing(), ""
                except (ValueError, OSError, subprocess.SubprocessError) as e:
                    listing, error = {}, str(e)
                self._listing = (time.monotonic(), listing, error)
            return listing, error

    def _forget_listing(self) -> None:
        """The list changed (a session was stopped): the next reader asks Claude Code again."""
        with self._listing_lock:
            self._listing = (float("-inf"), {}, "")

    def _writer(self):
        """Who writes, and since when a refresh run must not overwrite others' changes."""
        if os.environ.get("KANBAN_REFRESH") == "1":
            start = os.environ.get("KANBAN_REFRESH_START")
            if not start:
                raise ValueError("a refresh run needs KANBAN_REFRESH_START")
            return "refresher", start
        return self.actor, None

    @staticmethod
    def _stage_pair(card) -> tuple:
        """(the stage, the stage the card is really in): a blocked or deferred card is still in the
        stage it returns to, so a block is no way around the user's stages."""
        return card.stage, (card.resume_stage if card.stage in SIDE_STAGES and card.resume_stage else card.stage)

    def _mutate(self, params: dict, fn) -> dict:
        expected = params.get("mtime_ns")
        if expected is not None:
            if not isinstance(expected, (str, int)) or not str(expected).isdigit():
                raise ValueError("mtime_ns must be the integer string from the board")
            expected = int(expected)
        by, guard = self._writer()
        if by == "refresher":
            change = fn

            def fn(card):
                # Whatever the action (move, resume, ...): a refresh run never takes a card into or out of
                # the stages that are the user's decision.
                new = change(card)
                before, after = self._stage_pair(card), self._stage_pair(new)
                if before != after and set(before + after) & self.USER_STAGES:
                    raise ValueError(f"moving a card from '{card.stage}' to '{new.stage}' is the user's decision")
                return new
        card, mtime = actions.mutate(self.store, params["card"], fn, self.clock(), expected, by=by, guard_since=guard)
        return {"ok": True, "card": card.id, "mtime_ns": str(mtime)}

    def _archive(self, card_id: str, outcome: str, now: datetime) -> dict:
        """Take a done card off the board and write its outcome to the brain's archive.md."""
        card, mtime = self.store.load(card_id)
        new = actions.archive(card, outcome, now.date())
        new.updated = actions.iso_now(now)
        new.updated_by = self._writer()[0]
        self.store.archive(new, mtime)
        with open(self.paths.archive_log, "a", encoding="utf-8") as f:
            f.write(f"- [{new.archived}] DONE: {new.title}. {new.outcome}\n")
        return {"ok": True, "card": card_id, "archived": new.archived}

    def _session_title(self, session_id: str) -> Optional[str]:
        with self._lock:
            self.index.refresh()
        info = self.index.get(session_id)
        return info.title if info and info.title else None

    # Stages only the user moves a card into or out of: "new" is their triage, "taken" a suggested review
    # someone else did (the review search also sets it), "deferred" their decision to wait. The check
    # is in _mutate, on the stage before and after any action of a refresh run.
    USER_STAGES = frozenset({"new", "taken", "deferred"})
    REFRESH_ACTIONS = ("summary", "move", "resume", "wait", "unwait", "set", "source", "ci", "fit")
    REFRESH_FIELDS = ("body", "links")

    def _check_refresh_scope(self, action: str, params: dict) -> None:
        """A refresh run reads untrusted text; it may only touch its own card, and only a few fields."""
        if os.environ.get("KANBAN_REFRESH") != "1":
            return
        pinned = os.environ.get("KANBAN_REFRESH_CARD")
        if not pinned:
            raise ValueError("a refresh run needs KANBAN_REFRESH_CARD")
        if action not in self.REFRESH_ACTIONS:
            raise ValueError(f"'{action}' is not allowed in a refresh run")
        if params.get("card") != pinned:
            raise ValueError(f"a refresh run may only change card {pinned!r}")
        if action == "set":
            extra = set(params.get("fields", {})) - set(self.REFRESH_FIELDS)
            if "title" in extra and self.store.load(pinned)[0].title == newcard.PLACEHOLDER_TITLE:
                extra.discard("title")   # a card made from a Slack thread: the run names it
            if extra:
                raise ValueError(f"a refresh run may not set {', '.join(sorted(extra))}")

    def act(self, action: str, params: dict) -> dict:
        self._check_refresh_scope(action, params)
        p = params
        now = self.clock()
        if action == "new":
            source = (p.get("source") or "").strip() or None
            if source and not p.get("title"):
                # Only the source: the board reads it and fills in the title, kind, priority and id.
                fields = newcard.from_source(source, self.gh, self.store, config.get())
                if "exists" in fields:
                    return {"ok": True, "card": fields["exists"], "exists": True}
                p = {**fields, **{k: v for k, v in p.items() if v}}   # what the user gave wins
                source = fields["source"]
            if not p.get("title"):
                raise ValueError("a new card needs a title or a source")
            kind = p.get("kind") or "fix"
            card_id = p.get("id") or self.store.new_id(p["title"])
            stamp = actions.iso_now(now)
            card = Card(id=card_id, title=p["title"], kind=kind,
                        stage=p.get("stage") or ("to-review" if row_of(kind) == "review" else "backlog"),
                        priority=p.get("priority") or DEFAULT_PRIORITY, dir=p.get("dir") or config.get().default_dir,
                        links=list(p.get("links") or []), sessions=[], created=stamp, updated=stamp,
                        body=p.get("body") or "", source=source, updated_by=self._writer()[0])
            actions._checked(card)
            mtime = self.store.save(card, None)
            if source or card.links:
                self.request_refresh(card_id)   # the summary (and a Slack thread's title) comes by itself
            return {"ok": True, "card": card_id, "mtime_ns": str(mtime)}
        if action == "move":
            return self._mutate(p, lambda c: actions.move(
                c, p["stage"], blocked_by=p.get("blocked_by"), deferred_until=p.get("deferred_until"),
                deferred_reason=p.get("deferred_reason")))
        if action == "resume":
            return self._mutate(p, actions.resume)
        if action == "wait":
            return self._mutate(p, lambda c: actions.set_waiting(c, p["text"], now.date()))
        if action == "unwait":
            return self._mutate(p, actions.clear_waiting)
        if action == "link":
            title = self._session_title(p["session_id"])
            return self._mutate(p, lambda c: actions.link(c, p["session_id"], title, actions.iso_now(now)))
        if action == "unlink":
            return self._mutate(p, lambda c: actions.unlink(c, p["session_id"]))
        if action == "role":
            return self._mutate(p, lambda c: actions.set_role(c, p["session_id"], p["role"]))
        if action == "retire":
            return self._mutate(p, lambda c: actions.set_current(c, p["session_id"], False))
        if action == "restore":
            return self._mutate(p, lambda c: actions.set_current(c, p["session_id"], True))
        if action == "set":
            return self._mutate(p, lambda c: actions.set_fields(c, **p["fields"]))
        if action == "source":
            return self._mutate(p, lambda c: actions.set_source(c, p.get("url")))
        if action == "add-link":
            # A pasted address of a sub-page (/files, a comment) is the link of its issue or PR.
            url = newcard.page_source(p.get("url") or "")
            return self._mutate(p, lambda c: actions.add_link(c, url))
        if action == "summary":
            by = self._writer()[0]
            # A background run keeps the fixed shape; a session may write as it likes.
            return self._mutate(p, lambda c: actions.set_summary(
                c, actions.run_summary(p["text"], row_of(c.kind)) if by == "refresher" else p["text"], by,
                actions.iso_now(now)))
        if action == "looked":
            # The user saw the author's answers on a review and has nothing to add now.
            card = self.store.load(p["card"])[0]
            s = next((x for x in (self.prs.cached(u) for u in card_prs(card)) if x is not None and x.state == "OPEN"), None)
            if s is None or s.my_threads is None:
                raise ValueError("the board has not read your review of this PR yet")
            return self._mutate(p, lambda c: actions.set_looked(c, look_key(s)))
        if action == "fit":
            level = None if p["level"] == "clear" else p["level"]
            return self._mutate(p, lambda c: actions.set_fit(c, level, p.get("why") or ""))
        if action == "ci":
            verdict = p["verdict"]
            if verdict == "clear":
                return self._mutate(p, lambda c: actions.set_ci(c, None, None, None))
            card, _ = self.store.load(p["card"])
            failing = [s for s in (self.prs.cached(u) for u in card.links if is_pr_url(u))
                       if s is not None and s.state == "OPEN" and s.checks == "fail"]
            if not failing:
                raise ValueError("no failing checks are known on this card's open PRs")
            head = failing_key(failing)
            return self._mutate(p, lambda c: actions.set_ci(c, verdict, p.get("note"), head))
        if action == "prs":
            # Ask the board server to re-read every open PR and issue now.
            atomic_write(self.paths.cache_dir / "prs-request", actions.iso_now(now))
            self.pr_wake.set()   # in the server process; from the CLI the poller sees the file within 15 s
            return {"ok": True, "requested": "prs"}
        if action == "intake":
            # Ask the board server to run the intake and the review search now ("Check new").
            atomic_write(self.paths.cache_dir / "intake-request", actions.iso_now(now))
            atomic_write(self.paths.cache_dir / "review-search-request", actions.iso_now(now))
            return {"ok": True, "requested": "intake"}
        if action == "reviews":
            atomic_write(self.paths.cache_dir / "review-search-request", actions.iso_now(now))
            return {"ok": True, "requested": "reviews"}
        if action == "refresh":
            if p.get("stage"):
                return self.request_refresh_stage(p.get("row") or "work", p["stage"])
            return self.request_refresh(None if p.get("all") else p["card"])
        if action == "summaries":
            return self.control_summaries(p.get("do") or "")
        if action == "archive":
            return self._archive(p["card"], p["outcome"], now)
        if action == "open":
            sid = p["session_id"]
            with self._lock:
                self.index.refresh()
            is_live = sid in self.registry.running_sessions()
            if not is_live and not self.registry.claim_launch(sid, now.timestamp()):
                raise ValueError("session is starting; try again in a few seconds")
            try:
                listing, error = self.sessions_listed(fresh=True)
                if error:
                    # Without the list the board cannot tell a background session from one in a plain tab.
                    raise ValueError(f"Claude Code's session list cannot be read: {error}")
                result = self.launcher.open_session(sid, self.index.get(sid),
                                                    self.registry.get(sid) if is_live else None, is_live,
                                                    listing.get(sid), Tabs(self.paths).get(sid))
            except Exception:
                if not is_live:
                    self.registry.release_launch(sid)
                raise
            if result == "focused" and not is_live:
                self.registry.release_launch(sid)   # a focus starts no process: the next click may come at once
            return {"ok": True, "result": result}
        if action == "close":
            # Stop a background session, or all of the board's cards ("all"). Nothing is lost: the
            # conversation stays, and "Open session" continues it.
            # "keep_tabs" ("Close detached"): only the sessions that no iTerm2 tab shows and that do nothing now.
            keep = bool(p.get("all") and p.get("keep_tabs"))
            stopped, kept, working = self.close_sessions(None if p.get("all") else p["session_id"], keep)
            return {"ok": True, "count": stopped, **({"kept": kept, "working": working} if keep else {})}
        if action == "start":
            # The new tab starts the session in the background and links it to the card (attach.py):
            # Claude Code chooses the id of a background session, so the board cannot link it before.
            card = self.store.load(p["card"])[0]
            # A double click must not start two sessions: the tab needs a few seconds to start and link one.
            if not self._claim_start(card.id, now.timestamp()):
                raise ValueError("a session for this card is starting; try again in a few seconds")
            try:
                self.launcher.new_session(card, bool(p.get("empty")))
            except Exception:
                self._start_marker(card.id).unlink(missing_ok=True)   # no tab opened: the next click may try again
                raise
            return {"ok": True, "result": "started"}
        raise ValueError(f"unknown action {action!r}")
