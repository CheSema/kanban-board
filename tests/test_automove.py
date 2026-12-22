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

    def test_a_card_moved_to_a_third_stage_starts_fresh(self):
        self.pr(in_queue=True)
        self.app.apply_suggestions()                                          # posted -> merge-queue
        self.user_moves("reviewing")                                          # neither where it was nor where it came from
        self.assertEqual(self.app.apply_suggestions(), [])                    # "reviewing" has no offer: the record goes
        self.assertEqual(self.app._auto_moves(), {})
        self.user_moves("posted")
        self.app.apply_suggestions()                                          # the same fact, but a new situation
        self.assertEqual(self.stage(), "merge-queue")

    def test_work_cards_follow_their_prs_and_a_card_put_aside_stays(self):
        work = "https://github.com/example-org/app/pull/8"
        self.app.store.save(make_card(id="work", stage="review", links=[work]), None)
        self.app.store.save(make_card(id="aside", stage="blocked", blocked_by="a decision", resume_stage="review",
                                      links=[work]), None)
        self.app.prs._entries[work] = PRStatus(url=work, state="OPEN", review="APPROVED", checks="pass", fetched=0.0,
                                               in_queue=True)
        self.assertEqual(self.app.apply_suggestions(), [("work", "review", "merge-queue", "in the merge queue")])
        self.app.prs._entries[work] = PRStatus(url=work, state="MERGED", review="APPROVED", checks="pass", fetched=0.0)
        self.assertEqual(self.app.apply_suggestions(), [("work", "merge-queue", "backports", "all PRs merged")])
        self.assertEqual(self.app.store.load("aside")[0].stage, "blocked")    # only the user takes a card out of blocked

    def test_a_card_whose_refresh_run_works_now_waits(self):
        # The run reads the card and writes it back: a move in between would look like a change of the user to it.
        self.pr("MERGED")
        board = self.app.board()
        card = next(c for r in board["rows"] for col in r["columns"] for c in col["cards"])
        card["refresh"] = {"state": "running", "detail": "", "reason": ""}
        real = self.app.board
        self.app.board = lambda *a, **k: board
        self.assertEqual(self.app.apply_suggestions(), [])
        self.assertEqual(self.stage(), "posted")
        self.app.board = real                                                 # the run ended
        self.assertEqual(len(self.app.apply_suggestions()), 1)

    def test_every_move_is_on_record_at_once(self):
        # A failure later in the pass must not lose the record of a move that is made: without it the
        # board would move a card again after the user moved it back.
        from unittest import mock
        from kanban import actions
        other = "https://github.com/example-org/app/pull/9"
        self.app.store.save(make_card(id="rev2", kind="review", stage="posted", source=other, links=[other]), None)
        self.pr("MERGED")
        self.app.prs._entries[other] = PRStatus(url=other, state="MERGED", review="", checks="pass", fetched=0.0)
        real, calls = actions.mutate, []

        def second_fails(*a, **k):
            calls.append(1)
            if len(calls) == 2:
                raise OSError("disk full")
            return real(*a, **k)
        with mock.patch.object(actions, "mutate", second_fails), self.assertRaises(OSError):
            self.app.apply_suggestions()
        done = [c for c in ("rev", "rev2") if self.app.store.load(c)[0].stage == "done"]
        self.assertEqual(len(done), 1)
        self.assertEqual(sorted(self.app._auto_moves()), done)                # the move that was made is on record
        self.assertEqual(len(self.app.apply_suggestions()), 1)                # the next pass does the rest

    def test_a_card_that_became_unreadable_does_not_stop_the_pass(self):
        from unittest import mock
        from kanban import actions
        from kanban.model import CardError
        other = "https://github.com/example-org/app/pull/9"
        self.app.store.save(make_card(id="rev2", kind="review", stage="posted", source=other, links=[other]), None)
        self.pr("MERGED")
        self.app.prs._entries[other] = PRStatus(url=other, state="MERGED", review="", checks="pass", fetched=0.0)
        real, calls = actions.mutate, []

        def first_is_broken(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise CardError("rev", "the file is not a card")
            return real(*a, **k)
        with mock.patch.object(actions, "mutate", first_is_broken):
            self.assertEqual(len(self.app.apply_suggestions()), 1)

    def test_a_broken_record_file_does_not_stop_the_board(self):
        file = self.paths.cache_dir / "auto-moves.json"
        for text in ("not json", "[1, 2]", '{"rev": {"key": 7}}', '{"rev": "x", "gone": {"key": "a>b", "from": "a", "to": "b", '
                                                                  '"reason": "r", "time": "2026-12-21T12:00:00Z"}}'):
            file.write_text(text, encoding="utf-8")
            self.assertEqual(self.card_view()["auto_moved"], None)            # the board still draws
            self.assertEqual(self.app._auto_moves().get("rev"), None)
        self.pr("MERGED")
        self.app.apply_suggestions()                                          # ... and the pass writes a good file
        self.assertEqual(list(self.app._auto_moves()), ["rev"])               # the record of a card that is gone went too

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
