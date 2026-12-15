"""Test utilities: temporary board paths and card factories."""
import shutil
import tempfile
import unittest
from pathlib import Path

from kanban import config
from kanban.config import Config, RepoRule
from kanban.model import Card, SessionLink
from kanban.paths import Paths

DEFAULT_DIR = "/work/app"
# A made-up organisation: one public repository, its private twin with sync PRs, and two issue trackers.
TEST_CONFIG = Config(
    owner="example-org", default_repo="example-org/app",
    repos={"example-org/app": RepoRule(prefix="ch", label="#{n}"),
           "example-org/app-private": RepoRule(prefix="priv", label="private#{n}", security=True),
           "example-org/escalations": RepoRule(prefix="esc", label="ESC {n}", kind="escalation"),
           "example-org/incidents": RepoRule(prefix="inc", label="INC {n}", kind="incident")},
    security_title=r"^\[SECURITY\]\s*", security_labels=frozenset({"security", "sec-team", "sec-high"}),
    not_security_label="sec-false", crash_labels=frozenset({"crash", "crash-auto", "crash-live"}),
    sync_head=r"^sync/pr/(\d+)$", sync_repo="example-org/app-private", bots=frozenset({"review-bot"}),
    ci_reports={"example-org/app": "https://ci.example.com/report.html"},
    default_dir=DEFAULT_DIR, memory_dir="/work/memory")


def temp_paths(tc: unittest.TestCase) -> Paths:
    root = Path(tempfile.mkdtemp(prefix="kanban-test-"))
    tc.addCleanup(shutil.rmtree, root, ignore_errors=True)
    paths = Paths(board_home=root / "board", claude_home=root / "claude")
    for d in (paths.cards_dir, paths.live_dir, paths.cache_dir, paths.projects_dir, paths.claude_sessions_dir):
        d.mkdir(parents=True, exist_ok=True)
    config.use(TEST_CONFIG)                    # never the user's own config.json
    tc.addCleanup(config.use, TEST_CONFIG)
    return paths


def make_session(n: int = 1, **overrides) -> SessionLink:
    fields = dict(
        id=f"00000000-0000-4000-8000-{n:012d}",
        title=f"Session {n}",
        role=f"role {n}",
        current=True,
        linked="2026-12-14T10:00:00Z",
    )
    fields.update(overrides)
    return SessionLink(**fields)


def make_card(**overrides) -> Card:
    fields = dict(
        id="test-card",
        title="Test card",
        kind="fix",
        stage="backlog",
        priority="P1",
        dir=DEFAULT_DIR,
        links=[],
        sessions=[],
        created="2026-12-14T10:00:00Z",
        updated="2026-12-14T10:00:00Z",
        body="Next step\n",
    )
    fields.update(overrides)
    return Card(**fields)
