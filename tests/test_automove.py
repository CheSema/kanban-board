import unittest
from datetime import datetime, timedelta, timezone

from kanban import journal
from kanban.app import App
from kanban.prstatus import PRStatus
from tests.helpers import make_card, temp_paths

PR = "https://github.com/example-org/app/pull/7"


class AutoMoveTest(unittest.TestCase):
    """The board applies its own stage suggestions (facts from GitHub) after it reads the PR states."""

    def setUp(self):
        self.paths = temp_paths(self)
        self.now = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
        self.app = App(self.paths, run_gh=lambda a: "{}", clock=lambda: self.now)
        self.app.store.save(make_card(id="rev", kind="review", stage="posted", source=PR, links=[PR]), None)

    def pr(self, state="OPEN", **kw):
        self.app.prs._entries[PR] = PRStatus(url=PR, state=state, review="", checks="pass", fetched=0.0, **kw)

    def stage(self):
        return self.app.store.load("rev")[0].stage

    def user_moves(self, stage):
        self.now += timedelta(minutes=1)
        self.app.act("move", {"card": "rev", "stage": stage})

    def card_view(self):
        board = self.app.board()
        return next(c for r in board["rows"] for col in r["columns"] for c in col["cards"] if c["id"] == "rev")

    def test_a_merged_pr_moves_its_review_card_to_done(self):
        self.pr("MERGED")
        self.assertEqual(self.app.apply_suggestions(), [("rev", "posted", "done", "PR merged")])
        card = self.app.store.load("rev")[0]
        self.assertEqual((card.stage, card.updated_by), ("done", "board"))
        entry = journal.read(self.paths)[-1]
        self.assertEqual((entry["card"], entry["by"]), ("rev", "board"))      # in the journal, not as the user's own work
        self.assertEqual(self.app.apply_suggestions(), [])                    # nothing more to do

    def test_the_card_follows_the_pr_into_and_out_of_the_merge_queue(self):
        self.pr(in_queue=True)
        self.app.apply_suggestions()
        self.assertEqual(self.stage(), "merge-queue")
        self.pr(in_queue=False)
        self.app.apply_suggestions()
        self.assertEqual(self.stage(), "posted")
        self.pr(in_queue=True)
        self.app.apply_suggestions()
        self.assertEqual(self.stage(), "merge-queue")

    def test_a_card_that_the_user_moved_back_stays_until_the_facts_change(self):
        self.pr(in_queue=True)
        self.app.apply_suggestions()
        self.user_moves("posted")                                             # the user does not agree
        self.assertEqual(self.app.apply_suggestions(), [])
        self.assertEqual(self.stage(), "posted")
        view = self.card_view()                                               # the offer stays as a button
        self.assertEqual((view["suggestion"]["stage"], view["suggestion"]["auto"]), ("merge-queue", True))
        self.pr(in_queue=False)                                               # the fact is gone ...
        self.assertEqual(self.app.apply_suggestions(), [])
        self.pr(in_queue=True)                                                # ... and comes again: a new fact
        self.app.apply_suggestions()
        self.assertEqual(self.stage(), "merge-queue")

    def test_the_card_says_that_the_board_moved_it_and_from_where(self):
        self.assertIsNone(self.card_view()["auto_moved"])
        self.pr(in_queue=True)
        self.app.apply_suggestions()
        self.assertEqual(self.card_view()["auto_moved"], {"from": "posted", "reason": "in the merge queue"})
        self.user_moves("posted")
        self.assertIsNone(self.card_view()["auto_moved"])                     # the card is not where the board put it
        self.user_moves("merge-queue")
        self.now += timedelta(days=2)
        self.assertIsNone(self.card_view()["auto_moved"])                     # old news

    def test_the_poller_applies_the_moves_after_it_reads_the_states(self):
        from kanban.server import pr_poll_step
        self.pr("MERGED")
        reads = []
        self.app.refresh_prs = lambda force=False: reads.append(force)
        pr_poll_step(self.app, float("-inf"), 1000.0)
        self.assertEqual((reads, self.stage()), ([False], "done"))

    def test_an_offer_that_is_the_users_decision_is_not_applied(self):
        board = self.app.board()
        card = next(c for r in board["rows"] for col in r["columns"] for c in col["cards"])
        card["suggestion"] = {"stage": "reviewing", "reason": "the author answered 1 of your threads", "auto": False}
        self.app.board = lambda *a, **k: board
        self.assertEqual(self.app.apply_suggestions(), [])
        self.assertEqual(self.stage(), "posted")

    def test_a_card_that_changed_meanwhile_waits_for_the_next_pass(self):
        self.pr("MERGED")
        board = self.app.board()
        self.user_moves("reviewing")                                          # after the board was read
        self.app.board = lambda *a, **k: board
        self.assertEqual(self.app.apply_suggestions(), [])
        self.assertEqual(self.stage(), "reviewing")


if __name__ == "__main__":
    unittest.main()
