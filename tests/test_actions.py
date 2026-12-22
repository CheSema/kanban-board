import unittest
from datetime import date, datetime, timezone

from kanban import actions
from kanban.store import ConflictError, Store
from tests.helpers import make_card, make_session, temp_paths

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)


class ActionsTest(unittest.TestCase):
    def test_move_to_blocked_stores_resume_stage(self):
        card = actions.move(make_card(stage="pr"), "blocked", blocked_by="waits for #1")
        self.assertEqual((card.stage, card.resume_stage, card.blocked_by), ("blocked", "pr", "waits for #1"))

    def test_blocked_needs_blocked_by(self):
        with self.assertRaises(ValueError):
            actions.move(make_card(stage="pr"), "blocked")

    def test_blocked_to_deferred_keeps_resume_stage(self):
        card = actions.move(make_card(stage="pr"), "blocked", blocked_by="x")
        card = actions.move(card, "deferred", deferred_until="2027-01-10", deferred_reason="after holidays")
        self.assertEqual((card.stage, card.resume_stage, card.blocked_by), ("deferred", "pr", None))
        self.assertEqual((card.deferred_until, card.deferred_reason), ("2027-01-10", "after holidays"))

    def test_resume_returns_to_resume_stage_and_clears_fields(self):
        card = actions.move(make_card(stage="code"), "deferred", deferred_until="2027-01-10", deferred_reason="r")
        card = actions.resume(card)
        self.assertEqual(card.stage, "code")
        self.assertEqual((card.resume_stage, card.deferred_until, card.deferred_reason, card.blocked_by), (None, None, None, None))
        with self.assertRaises(ValueError):
            actions.resume(card)

    def test_move_to_other_row_stage_rejected(self):
        with self.assertRaises(ValueError):
            actions.move(make_card(kind="fix"), "findings-drafted")

    def test_set_waiting_keeps_since_for_same_text(self):
        card = actions.set_waiting(make_card(), "CI on #1", date(2026, 12, 11))
        card = actions.set_waiting(card, "CI on #1", date(2026, 12, 14))
        self.assertEqual(card.waiting_since, "2026-12-11")
        card = actions.set_waiting(card, "review by alesapin", date(2026, 12, 14))
        self.assertEqual(card.waiting_since, "2026-12-14")
        card = actions.clear_waiting(card)
        self.assertEqual((card.waiting_for, card.waiting_since), (None, None))

    def test_link_idempotent_and_relink_sets_current(self):
        sid = make_session(1).id
        card = actions.link(make_card(), sid, "Title", "2026-12-14T10:00:00Z")
        card = actions.link(card, sid, "Title", "2026-12-14T11:00:00Z")
        self.assertEqual(len(card.sessions), 1)
        card = actions.set_current(card, sid, False)
        card = actions.link(card, sid, "Title", "2026-12-14T12:00:00Z")
        self.assertTrue(card.sessions[0].current)
        card = actions.unlink(card, sid)
        self.assertEqual(card.sessions, [])

    def test_set_role_unknown_session_rejected(self):
        with self.assertRaises(ValueError):
            actions.set_role(make_card(), make_session(9).id, "role")
        card = actions.set_role(make_card(sessions=[make_session(1)]), make_session(1).id, "бэкпорт 26.6")
        self.assertEqual(card.sessions[0].role, "бэкпорт 26.6")

    def test_set_fields_kind_change_needs_valid_stage(self):
        with self.assertRaises(ValueError):
            actions.set_fields(make_card(kind="fix", stage="code"), kind="review")
        card = actions.set_fields(make_card(kind="fix", stage="done"), kind="review", priority="P0")
        self.assertEqual((card.kind, card.priority), ("review", "P0"))

    def test_next_line_of_a_summary_becomes_the_next_step(self):
        at = "2026-12-15T10:00:00Z"
        card = actions.set_summary(make_card(body="Old step\nnotes\n"), "PR is open.\nNext: re-run the 2 failed jobs\nLater: x.",
                                   "session", at)
        self.assertEqual((card.summary, card.body), ("PR is open.\nLater: x.", "re-run the 2 failed jobs\nnotes\n"))
        card = actions.set_summary(make_card(body="\n- [ ] Step one\n- [ ] Step two\n"), "A.\nnext step: Do X", "session", at)
        self.assertEqual((card.summary, card.body), ("A.", "Do X\n\n- [ ] Step one\n- [ ] Step two\n"))   # the list stays
        card = actions.set_summary(make_card(body=""), "Next: only this", "session", at)
        self.assertEqual((card.summary, card.body), ("Next: only this", "only this\n"))   # a summary needs text
        card = actions.set_summary(make_card(body="Keep me\n"), "No such line here. The next: is inside.", "session", at)
        self.assertEqual((card.summary, card.body), ("No such line here. The next: is inside.", "Keep me\n"))

    def test_fit_only_on_review_cards(self):
        card = actions.set_fit(make_card(kind="review", stage="new"), "best", "  changes MergeTree part loading  ")
        self.assertEqual((card.fit, card.fit_why), ("best", "changes MergeTree part loading"))
        self.assertEqual((actions.set_fit(card, None, "").fit, actions.set_fit(card, None, "").fit_why), (None, None))
        self.assertEqual(len(actions.set_fit(make_card(kind="review", stage="new"), "ok", "y" * 500).fit_why), 200)
        for card, level in ((make_card(kind="fix"), "must"), (make_card(kind="review", stage="new"), "great")):
            with self.assertRaises(ValueError):
                actions.set_fit(card, level, "x")

    def test_fix_becomes_crash_in_the_work_row(self):
        card = actions.set_fields(make_card(kind="fix", stage="code", priority="P2"), kind="crash", priority="P1")
        self.assertEqual((card.kind, card.priority, card.stage), ("crash", "P1", "code"))

    def test_fix_becomes_feature_in_the_work_row(self):
        card = actions.set_fields(make_card(kind="fix", stage="design"), kind="feature")
        self.assertEqual((card.kind, card.stage), ("feature", "design"))

    def test_set_summary_sets_time_and_author(self):
        card = actions.set_summary(make_card(), "Где мы: PR открыт", "refresher", "2026-12-14T12:00:00Z")
        self.assertEqual((card.summary, card.summary_updated, card.summary_by),
                         ("Где мы: PR открыт", "2026-12-14T12:00:00Z", "refresher"))
        with self.assertRaises(ValueError):
            actions.set_summary(make_card(), "  ", "session", "2026-12-14T12:00:00Z")
        self.assertEqual(actions.set_source(make_card(), "https://x.example/1").source, "https://x.example/1")
        self.assertIsNone(actions.set_source(make_card(source="https://x.example/1"), None).source)

    def test_mutate_records_updated_by(self):
        store = Store(temp_paths(self))
        store.save(make_card(), None)
        card, _ = actions.mutate(store, "test-card", lambda c: actions.move(c, "code"), NOW, by="web")
        self.assertEqual(card.updated_by, "web")

    def test_guard_refuses_after_someone_else_changed(self):
        store = Store(temp_paths(self))
        store.save(make_card(updated="2026-12-14T12:05:00Z", updated_by="session"), None)
        with self.assertRaises(ConflictError):
            actions.mutate(store, "test-card", lambda c: actions.move(c, "code"), NOW, by="refresher",
                           guard_since="2026-12-14T12:00:00Z")
        store2 = Store(temp_paths(self))
        store2.save(make_card(updated="2026-12-14T12:05:00Z", updated_by="refresher"), None)
        actions.mutate(store2, "test-card", lambda c: actions.move(c, "code"), NOW, by="refresher",
                       guard_since="2026-12-14T12:00:00Z")
        self.assertEqual(store2.load("test-card")[0].stage, "code")
        # A move by the board counts as a change of someone else: it would hide an edit of the user from
        # this check. The board waits with its moves while a refresh run works on the card.
        store3 = Store(temp_paths(self))
        store3.save(make_card(updated="2026-12-14T12:05:00Z", updated_by="board"), None)
        with self.assertRaises(ConflictError):
            actions.mutate(store3, "test-card", lambda c: actions.move(c, "code"), NOW, by="refresher",
                           guard_since="2026-12-14T12:00:00Z")

    def test_mutate_sets_updated_and_detects_conflict(self):
        store = Store(temp_paths(self))
        first = store.save(make_card(), None)
        card, second = actions.mutate(store, "test-card", lambda c: actions.move(c, "code"), NOW)
        self.assertEqual((card.stage, card.updated), ("code", "2026-12-14T12:00:00Z"))
        self.assertEqual(store.load("test-card")[0].stage, "code")
        with self.assertRaises(ConflictError):
            actions.mutate(store, "test-card", lambda c: actions.move(c, "pr"), NOW, expected_mtime_ns=first)


    def test_a_summary_of_a_background_run_has_the_fixed_shape(self):
        good = ("What: Merges read one file through many buffers.\nDone: #101 merged 2026-11-04.\n"
                "Open: PR 1 for #102 has no PR yet.\nNext: Open PR 1 for #102")
        self.assertEqual(actions.run_summary(good, "work"), good)
        self.assertEqual(actions.run_summary(good.replace("\n", "\\n"), "work"), good)   # the two characters \ and n
        self.assertEqual(actions.run_summary(good.replace("Done: #101 merged 2026-11-04.\n", ""), "work").count("\n"), 2)
        self.assertTrue(actions.run_summary(good + "\nNot read: the Slack thread.", "work"))
        for bad, why in [
            (good.replace("many buffers", "many buffers " + "x" * 450), "at most 450 characters, got"),
            (good.replace("\n", " "), "own line"),
            (good.replace("Next: Open PR 1 for #102", "Then open PR 1 for #102"), "Next:"),
            (good.replace("What:", "State:"), "What:"),
            (good.replace("Open:", "Left:"), "Open:"),
            (good.replace("#101 merged", "#101 at head cb421527 merged"), "commit hash cb421527"),
            (good + "\nNote: x\nNote: y", "at most 5 lines"),
        ]:
            with self.assertRaisesRegex(ValueError, why):
                actions.run_summary(bad, "work")
        review = ("What: The PR counts the bytes that already move off a disk.\nSize: 4 files, about 120 lines, "
                  "one new test; low risk.\nDecide: Is the process-wide counter safe on shutdown?\nNext: Decide whether to review #103")
        self.assertEqual(actions.run_summary(review, "review"), review)
        with self.assertRaisesRegex(ValueError, "Size:"):
            actions.run_summary(good, "review")

if __name__ == "__main__":
    unittest.main()
