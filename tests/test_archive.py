import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timezone

from kanban import actions, cli
from kanban.app import App
from kanban.model import CardError
from kanban.store import ConflictError, Store
from tests.helpers import make_card, make_session, temp_paths

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
PR = "https://github.com/example-org/app/pull/1"


class ArchiveActionTest(unittest.TestCase):
    def test_archive_needs_done_and_an_outcome(self):
        with self.assertRaisesRegex(ValueError, "move it to done"):
            actions.archive(make_card(stage="watch"), "Fixed", date(2026, 12, 14))
        with self.assertRaisesRegex(ValueError, "needs an outcome"):
            actions.archive(make_card(stage="done"), "  \n ", date(2026, 12, 14))

    def test_archive_sets_date_one_line_outcome_and_clears_waiting(self):
        card = make_card(stage="done", waiting_for="deploy", waiting_since="2026-12-01")
        new = actions.archive(card, "Fixed by PR 1;\n backports merged.", date(2026, 12, 14))
        self.assertEqual((new.archived, new.outcome, new.waiting_for), ("2026-12-14", "Fixed by PR 1; backports merged.", None))

    def test_an_archived_card_must_be_done(self):
        from kanban.model import validate
        with self.assertRaises(CardError):
            validate(make_card(stage="pr", archived="2026-12-14", outcome="x"))
        with self.assertRaises(CardError):
            validate(make_card(stage="done", archived="2026-12-14"))


class ArchiveStoreTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.store = Store(self.paths)
        self.mtime = self.store.save(make_card(stage="done", sessions=[make_session(1)]), None)

    def archived(self):
        card, _ = self.store.load("test-card")
        return actions.archive(card, "Fixed", date(2026, 12, 14))

    def test_archive_moves_the_file_off_the_board(self):
        self.store.archive(self.archived(), self.mtime)
        self.assertEqual(self.store.load_all().cards, [])
        with self.assertRaises(ValueError):
            self.store.load("test-card")
        self.assertEqual(self.store.load_archived("test-card")[0].outcome, "Fixed")
        self.assertEqual(self.store.file_of("test-card"), self.paths.archive_dir / "test-card.md")
        self.assertEqual(self.store.archived_session_ids(), frozenset({make_session(1).id}))

    def test_archive_refuses_a_changed_card(self):
        new = self.archived()
        card, mtime = self.store.load("test-card")
        card.body = "changed by someone\n"
        self.store.save(card, mtime)
        with self.assertRaises(ConflictError):
            self.store.archive(new, self.mtime)
        self.assertTrue(self.store.exists("test-card"))
        self.assertFalse((self.paths.archive_dir / "test-card.md").exists())

    def test_archived_id_is_not_reused(self):
        self.store.archive(self.archived(), self.mtime)
        with self.assertRaises(ConflictError):
            self.store.save(make_card(), None)
        self.assertEqual(self.store.new_id("Test card"), "test-card-2")


class ArchiveCliTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.app = App(self.paths, run_gh=lambda a: "{}", clock=lambda: NOW)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(list(argv), app=self.app)
        return code, out.getvalue(), err.getvalue()

    def test_archive_writes_the_log_line_and_keeps_show(self):
        self.run_cli("new", "Fix S3 retries", "--kind", "fix", "--id", "s3", "--link", PR)
        code, _, err = self.run_cli("archive", "s3", "Fixed")
        self.assertEqual(code, 1)
        self.assertIn("move it to done", err)
        self.run_cli("move", "s3", "done")
        self.assertEqual(self.run_cli("archive", "s3", f"Fixed by {PR}; worktrees removed.")[:2], (0, "2026-12-14\n"))
        self.assertEqual(self.paths.archive_log.read_text(),
                         f"- [2026-12-14] DONE: Fix S3 retries. Fixed by {PR}; worktrees removed.\n")
        self.assertEqual(self.run_cli("list")[1], "")
        self.assertEqual(self.run_cli("list", "--archived")[1], "2026-12-14\tP2\ts3\tFix S3 retries\n")
        code, out, _ = self.run_cli("show", "s3")
        self.assertEqual(code, 0)
        self.assertIn('outcome = "Fixed by', out)

    def test_sessions_of_archived_cards_are_not_unlinked(self):
        from kanban.sessions import SessionInfo
        s = make_session(1)
        self.app.store.save(make_card(stage="done", sessions=[s]), None)
        self.run_cli("archive", "test-card", "Fixed")
        info = SessionInfo(id=s.id, cwd="/w", title="T", last_activity=NOW.timestamp(), pr_urls=frozenset(), path=None)
        self.app.index.refresh = lambda: {s.id: info}
        self.assertEqual(self.app.board()["unlinked"], [])

    def test_refresh_run_may_not_archive(self):
        import os
        from unittest import mock
        self.app.store.save(make_card(stage="done"), None)
        env = {"KANBAN_REFRESH": "1", "KANBAN_REFRESH_CARD": "test-card", "KANBAN_REFRESH_START": "2026-12-14T00:00:00Z"}
        with mock.patch.dict(os.environ, env):
            with self.assertRaisesRegex(ValueError, "not allowed in a refresh run"):
                self.app.act("archive", {"card": "test-card", "outcome": "x"})


if __name__ == "__main__":
    unittest.main()
