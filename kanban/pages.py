"""The web pages of a card for the members of the session's iTerm2 workgroup (the row above the chat).

Each browser member shows the URL in its own session variable; the board hook sets them when a
linked session starts and after /task. A member the workgroup does not have is skipped.
"""
import json
import uuid

from kanban import config
from kanban.fsutil import atomic_write
from kanban.model import row_of
from kanban.paths import Paths
from kanban.prstatus import _PR_PARTS, PRStatusCache, card_prs, is_issue_url, is_pr_url, sync_pairs

BOARD_URL = "http://127.0.0.1:4747"   # where the board server listens
# (member name, session variable, key of card_pages). "Browser" is the member from before 2026-12-15.
MEMBERS = (("Card", "user.cardURL", "card"), ("Source", "user.sourceURL", "source"), ("PR", "user.prURL", "pr"),
           ("Files", "user.filesURL", "files"), ("CI", "user.ciURL", "ci"), ("Browser", "user.browserURL", "browser"))
# What a member says when the card has nothing for it (the board's page /card/<id>/none/<key>):
# (headline, what the link field is for). The page goes to the real page by itself when the card gets it.
NOTHING = {"source": ("This card has no source.", "the issue, incident or Slack thread"),
           "pr": ("This card has no PR yet.", "the PR"),
           "files": ("No changes to show: this card has no PR yet.", "the PR"),
           "ci": ("No CI report to show: this card has no PR yet.", "the PR")}


def _ci_page(pr: str, reports: dict) -> str:
    """The CI report of the PR's last commit (config: ci_reports); GitHub's checks page for a repository
    without a report page."""
    owner, name, number = _PR_PARTS.match(pr).groups()
    base = reports.get(f"{owner}/{name}")
    return f"{base}?PR={number}&sha=latest&name_0=PR" if base else f"{pr}/checks"


def card_pages(card, prs: PRStatusCache) -> dict:
    """card: the board's page of the card; source: its issue, incident or Slack thread; pr: its PR (the
    first open one, else the newest; never a sync PR when its public PR is on the card); files and ci:
    that PR's changes and its CI report; browser (the general member): the source, else the PR, else the
    card page. A member with nothing to show gets the board's page that says so (NOTHING), not another
    member's page. A review card is about the PR in its source: that is its PR, and its source page is
    the issue linked on the card, when it has one, else that PR."""
    page = f"{BOARD_URL}/card/{card.id}"
    links = card_prs(card)
    statuses = {u: prs.cached(u) for u in links}
    pairs = sync_pairs([s for s in statuses.values() if s is not None])
    own = [u for u in links if u not in pairs]
    open_prs = [u for u in own if statuses[u] is not None and statuses[u].state == "OPEN"]
    pr = (open_prs or own[::-1] or [None])[0]
    source = card.source
    if row_of(card.kind) == "review" and source and is_pr_url(source):
        source = next((u for u in card.links if is_issue_url(u)), source)
    return {"card": page, "source": source or f"{page}/none/source", "pr": pr or f"{page}/none/pr",
            "files": f"{pr}/files" if pr else f"{page}/none/files",
            "ci": _ci_page(pr, config.get().ci_reports) if pr else f"{page}/none/ci",
            "browser": source or pr or page}


class SentPages:
    """The pages the hook last sent to the workgroup members of a session's tab: one small file per
    session. A later prompt sends only the pages that changed, so a tab the user moved stays there."""

    def __init__(self, paths: Paths):
        self.dir = paths.cache_dir / "session-pages"

    def _file(self, session_id: str):
        if str(uuid.UUID(session_id)) != session_id:
            raise ValueError(f"session id {session_id!r} is not a UUID")
        return self.dir / session_id

    def get(self, session_id: str) -> dict:
        """{"iterm": the tab, "pages": {member: url}, "form": the spelling of the last full send ("" or
        "#"), "workgroup": False when the tab is in none}; {} when nothing was sent."""
        try:
            return json.loads(self._file(session_id).read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return {}

    def set(self, session_id: str, iterm_session: str, pages: dict, workgroup: bool = True, form: str = "") -> None:
        atomic_write(self._file(session_id), json.dumps({"iterm": iterm_session, "pages": pages, "workgroup": workgroup,
                                                         "form": form}))
