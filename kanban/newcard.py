"""A new card from its source: the user gives one address, the board fills in the rest.

A GitHub issue or PR is read with `gh` and gets its title, kind, priority and card id by the rules
of the intake. A Slack thread cannot be read by the board itself: its card starts with a placeholder
title, and the first refresh run (which may read that one thread) sets the real title and the summary.
"""
import json
import re
from typing import Callable
from urllib.parse import urlsplit

from kanban import intake
from kanban.intake import PRIORITY_OF, clean_title, norm_url
from kanban.model import DEFAULT_PRIORITY
from kanban.prstatus import is_issue_url, is_pr_url
from kanban.store import Store

PLACEHOLDER_TITLE = "Slack thread"   # a refresh run may replace exactly this title


_GH_PAGE = re.compile(r"^(https://github\.com/[^/\s]+/[^/\s]+/(?:pull|issues)/\d+)(?:[/?#].*)?$")


def page_source(url: str) -> str:
    """The source a browser page stands for: the issue or PR of any of its sub-pages (/files, a comment
    anchor), else the address itself in the form sources are compared in."""
    m = _GH_PAGE.match((url or "").strip())
    return m.group(1) if m else norm_url(url or "")


def can_make(url: str) -> bool:
    """from_source can make a card from this address."""
    host = urlsplit(url).hostname or ""
    return is_issue_url(url) or is_pr_url(url) or ((host == "slack.com" or host.endswith(".slack.com")) and "/archives/" in url)


def _existing(store: Store, url: str):
    for card, _ in store.load_all().cards:
        if url in {norm_url(u) for u in [*card.links, *([card.source] if card.source else [])]}:
            return card.id
    return None


def _free_id(store: Store, base: str) -> str:
    candidate, n = base, 1
    while store.taken(candidate):
        n += 1
        candidate = f"{base}-{n}"
    return candidate


def from_source(url: str, gh: Callable[[list], str], store: Store, cfg) -> dict:
    """The fields of a new card for the source `url`, or {"exists": card id} when a card has it.
    ValueError: not an address the board can make a card from."""
    url = norm_url(url or "")
    host = urlsplit(url).hostname or ""
    if not url.startswith(("http://", "https://")) or not host:
        raise ValueError("give the address of a GitHub issue, a PR or a Slack thread, or a title")
    found = _existing(store, url)
    if found:
        return {"exists": found}
    if is_issue_url(url):
        item = intake._github_issue(json.loads(gh(["issue", "view", url, "--json", "url,title,labels"])))
        return {"id": _free_id(store, item.id_base), "title": clean_title(item.title), "kind": item.kind,
                "priority": item.priority, "stage": "backlog", "source": url, "links": []}
    if is_pr_url(url):
        raw = json.loads(gh(["pr", "view", url, "--json", "url,title,labels,author,state"]))
        me = gh(["api", "user", "--jq", ".login"]).strip()
        if (raw.get("author") or {}).get("login") != me:
            item = intake._github_review(raw)   # someone else's PR: the user wants to review it
            return {"id": _free_id(store, item.id_base), "title": clean_title(item.title), "kind": "review",
                    "priority": DEFAULT_PRIORITY, "stage": "to-review", "source": url, "links": []}
        labels = {l.get("name", "").lower() for l in raw.get("labels") or []}
        kind = "crash" if labels & cfg.crash_labels else ("feature" if "feature" in labels else "fix")
        base = f"{cfg.id_prefix(intake._repo(raw))}-{intake._GH_NUMBER.search(url).group(1)}"
        return {"id": _free_id(store, base), "title": clean_title(raw["title"]), "kind": kind,
                "priority": PRIORITY_OF.get(kind, DEFAULT_PRIORITY), "stage": "pr" if raw.get("state") == "OPEN" else "backlog",
                "source": None, "links": [url]}
    if host == "slack.com" or host.endswith(".slack.com"):
        return {"id": _free_id(store, "slack-thread"), "title": PLACEHOLDER_TITLE, "kind": "fix",
                "priority": DEFAULT_PRIORITY, "stage": "backlog", "source": url, "links": []}
    raise ValueError("the board can make a card from a GitHub issue, a PR or a Slack thread; for another page give a title")
