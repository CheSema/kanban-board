import os
import unittest

from kanban import cardfile
from kanban.store import ConflictError, Store
from tests.helpers import make_card, temp_paths


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.store = Store(self.paths)

    def test_save_create_then_load(self):
        mtime = self.store.save(make_card(), None)
        card, loaded_mtime = self.store.load("test-card")
        self.assertEqual(card, make_card())
        self.assertEqual(mtime, loaded_mtime)

    def test_create_existing_raises_conflict(self):
        self.store.save(make_card(), None)
        with self.assertRaises(ConflictError):
            self.store.save(make_card(title="Other"), None)

    def test_save_with_stale_mtime_raises_conflict(self):
        first = self.store.save(make_card(), None)
        path = self.paths.cards_dir / "test-card.md"
        path.write_text(cardfile.serialize(make_card(title="Changed by Claude")), encoding="utf-8")
        os.utime(path, ns=(first + 1_000_000, first + 1_000_000))
        with self.assertRaises(ConflictError):
            self.store.save(make_card(title="Changed by the page"), first)
        self.assertEqual(self.store.load("test-card")[0].title, "Changed by Claude")

    def test_load_all_collects_errors_and_keeps_good_cards(self):
        self.store.save(make_card(), None)
        (self.paths.cards_dir / "broken.md").write_text("+++\ntitle = \n+++\n", encoding="utf-8")
        result = self.store.load_all()
        self.assertEqual([c.id for c, _ in result.cards], ["test-card"])
        self.assertEqual([e.card_id for e in result.errors], ["broken"])

    def test_bad_timestamp_and_unreadable_file_are_card_errors(self):
        from kanban import view
        from kanban.live import LiveRegistry
        from kanban.prstatus import PRStatusCache
        from datetime import datetime, timezone
        self.store.save(make_card(id="good"), None)
        text = cardfile.serialize(make_card(id="badtime", stage="done")).replace(
            'updated = "2026-12-14T10:00:00Z"', 'updated = "2026-12-14T10:00:00+00:00"')
        (self.paths.cards_dir / "badtime.md").write_text(text, encoding="utf-8")
        (self.paths.cards_dir / "adir.md").mkdir()
        result = self.store.load_all()
        self.assertEqual([c.id for c, _ in result.cards], ["good"])
        self.assertEqual(sorted(e.card_id for e in result.errors), ["adir", "badtime"])
        board = view.build(result, {}, LiveRegistry(self.paths), PRStatusCache(self.paths, run_gh=lambda a: ""),
                           view.Filters(), datetime(2026, 12, 14, tzinfo=timezone.utc))
        self.assertEqual(len(board["errors"]), 2)

    def test_invalid_id_rejected(self):
        for bad in ("../x", "A", "", "a/b"):
            with self.assertRaises(ValueError):
                self.store.load(bad)
            with self.assertRaises(ValueError):
                self.store.save(make_card(id=bad), None)
        self.assertFalse((self.paths.board_home / "x.md").exists())

    def test_new_id_slug_and_suffix(self):
        self.assertEqual(self.store.new_id("Fix S3 retries!"), "fix-s3-retries")
        self.store.save(make_card(id="fix-s3-retries"), None)
        self.assertEqual(self.store.new_id("Fix S3 retries!"), "fix-s3-retries-2")
        self.assertEqual(self.store.new_id("Настройка board"), "board")
        self.assertEqual(self.store.new_id("Настройка"), "card")

    def test_save_does_not_leave_tmp_file(self):
        self.store.save(make_card(), None)
        self.assertEqual(sorted(p.name for p in self.paths.cards_dir.iterdir() if p.name != ".lock"), ["test-card.md"])


if __name__ == "__main__":
    unittest.main()
