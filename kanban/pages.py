"""The web pages of a card for the members of the session's iTerm2 workgroup (the row above the chat).

Each browser member shows the URL in its own session variable; the board hook sets them when a
linked session starts and after /task. A member the workgroup does not have is skipped.
"""
from kanban import config
from kanban.model import row_of
from kanban.prstatus import _PR_PARTS, PRStatusCache, card_prs, is_issue_url, is_pr_url, sync_pairs

BOARD_URL = "http://127.0.0.1:4747"   # where the board server listens
# (member name, session variable, key of card_pages). "Browser" is the member from before 2026-12-15.
MEMBERS = (("Card", "user.cardURL", "card"), ("Source", "user.sourceURL", "source"), ("PR", "user.prURL", "pr"),
           ("Files", "user.filesURL", "files"), ("CI", "user.ciURL", "ci"), ("Browser", "user.browserURL", "source"))


def _ci_page(pr: str, reports: dict) -> str:
    """The CI report of the PR's last commit (config: ci_reports); GitHub's checks page for a repository
    without a report page."""
    owner, name, number = _PR_PARTS.match(pr).groups()
    base = reports.get(f"{owner}/{name}")
    return f"{base}?PR={number}&sha=latest&name_0=PR" if base else f"{pr}/checks"


def card_pages(card, prs: PRStatusCache) -> dict:
    """card: the board's page of the card; source: its issue, incident or Slack thread; pr: its PR (the
    first open one, else the newest; never a sync PR when its public PR is on the card); files and ci:
    that PR's changes and its CI report. What a card does not have falls back to the PR, then to the card page.
    A review card is about the PR in its source: that is its PR, and its source page is the issue
    linked on the card, when it has one."""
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
    return {"card": page, "source": source or pr or page, "pr": pr or page,
            "files": f"{pr}/files" if pr else page, "ci": _ci_page(pr, config.get().ci_reports) if pr else page}
