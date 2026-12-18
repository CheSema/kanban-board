import unittest

from kanban.prstatus import PRStatus
from kanban.track import card_tracks, track_phase
from tests.helpers import make_card, temp_paths

PR = "https://github.com/example-org/app/pull/7"
PR2 = "https://github.com/example-org/app/pull/8"
SYNC = "https://github.com/example-org/app-private/pull/50"


def status(url=PR, **kw):
    fields = dict(url=url, state="OPEN", review="", checks="pass", fetched=0.0, head="H1", checks_total=9,
                  bot_threads=0, human_threads=0, bot_answered=0, human_answered=0, open_threads=0)
    fields.update(kw)
    return PRStatus(**fields)


def family(url=PR, sync=None, backports=()):
    return {"url": url, "backports": list(backports), "sync": sync, "members": []}


def release(rel, text, tone, n=900):
    return {"release": rel, "text": text, "tone": tone, "url": f"https://github.com/example-org/app/pull/{n}"}


class TrackTest(unittest.TestCase):
    def setUp(self):
        temp_paths(self)

    def steps(self, s, fam=None, card=None):
        (row,) = card_tracks(card or make_card(stage="pr", links=[s.url]), [fam or family(s.url)], {s.url: s})
        return row, [(p["pr"], p["text"], p["tone"]) for p in row["parts"]]

    def test_a_new_pr_waits_for_ci_the_bot_and_a_reviewer(self):
        row, steps = self.steps(status(checks="pending", checks_pending=4))
        self.assertEqual((row["label"], row["url"]), ("#7", PR))
        self.assertEqual(steps, [("CI", "running, 4 of 9 left", "wait"), ("Bot", "not yet", "off"),
                                 ("Human", "no reviewer yet", "wait")])
        self.assertEqual(track_phase(row), "review")                      # nothing here is the user's move

    def test_ci_failures_and_the_users_verdict(self):
        failing = status(checks="fail", checks_failed=4)
        self.assertEqual(self.steps(failing)[1][0], ("CI", "4 failed, not judged", "todo"))
        judged = dict(stage="pr", links=[PR], ci_head="H1:4", ci_note="a known flaky test")
        self.assertEqual(self.steps(failing, card=make_card(ci_verdict="unrelated", **judged))[1][0],
                         ("CI", "4 failed, unrelated", "done"))
        self.assertEqual(self.steps(failing, card=make_card(ci_verdict="related", **judged))[1][0],
                         ("CI", "4 failed, related", "todo"))
        self.assertEqual(self.steps(status(checks="fail", checks_failed=4, head="H2"),      # a new push: the verdict is old
                                    card=make_card(ci_verdict="unrelated", **judged))[1][0], ("CI", "4 failed, not judged", "todo"))
        self.assertEqual(self.steps(status(checks="none", checks_total=0))[1][0], ("CI", "no checks yet", "off"))

    def test_the_rounds_with_the_bot(self):
        bot = lambda **kw: self.steps(status(**kw))[1][1]
        self.assertEqual(bot(bot_threads=2, bot_review="commented"), ("Bot", "2 to answer", "todo"))
        self.assertEqual(bot(bot_review="changes"), ("Bot", "blocker", "todo"))
        self.assertEqual(bot(bot_answered=3, bot_review="commented"), ("Bot", "3 answered, the bot's turn", "wait"))
        self.assertEqual(bot(bot_review="approved"), ("Bot", "approved", "done"))
        self.assertEqual(bot(bot_review="approved_old"), ("Bot", "approved before the last push", "wait"))
        self.assertEqual(bot(bot_review="commented"), ("Bot", "no open findings", "done"))

    def test_the_rounds_with_people(self):
        human = lambda **kw: self.steps(status(**kw))[1][2]
        self.assertEqual(human(human_threads=2, human_reviewers=["bob"]), ("Human", "2 to answer", "todo"))
        self.assertEqual(human(changes_by=["bob", "review-bot"]), ("Human", "changes requested by bob", "todo"))
        self.assertEqual(human(human_answered=1, human_reviewers=["bob"]), ("Human", "1 answered, the reviewer's turn", "wait"))
        self.assertEqual(human(human_reviewers=["bob", "carol"]), ("Human", "reviewed by bob, carol; no approval yet", "wait"))
        self.assertEqual(human(review="APPROVED", human_reviewers=["bob"]), ("Human", "approved", "done"))
        self.assertEqual(human(review="APPROVED", open_threads=2), ("Human", "approved; 2 open discussions block the merge", "wait"))
        row, steps = self.steps(status(bot_threads=None, human_threads=None, bot_answered=None, human_answered=None))
        self.assertEqual(steps[1:], [("Review", "not read yet", "wait")])  # the threads were not read from GitHub

    def test_the_merge_step(self):
        ready = status(review="APPROVED", bot_review="approved")
        row, steps = self.steps(ready)
        self.assertEqual(steps[-1], ("Merge", "ready: add it to the merge queue", "todo"))
        self.assertEqual(track_phase(row), "pr")
        row, steps = self.steps(status(review="APPROVED", in_queue=True, queue_position=3))
        self.assertEqual((steps[-1], track_phase(row)), (("Merge", "in the queue, position 3", "wait"), "merge-queue"))
        self.assertEqual(self.steps(status(draft=True))[1][-1], ("Merge", "draft", "off"))
        self.assertNotIn("Merge", [s[0] for s in self.steps(status(review="APPROVED", checks="fail", checks_failed=1))[1]])

    def test_the_sync_pr_is_a_step_of_its_pr(self):
        sync = lambda **kw: dict({"url": SYNC, "state": "OPEN", "checks": "pass", "failed": 0, "pending": 0, "total": 5,
                                  "typed": False, "backports": []}, **kw)
        row, steps = self.steps(status(), family(sync=sync(checks="fail", failed=2)))
        self.assertEqual((steps[-1], row["parts"][-1]["url"], track_phase(row)), (("Sync", "2 failed", "todo"), SYNC, "pr"))
        self.assertEqual(self.steps(status(), family(sync=sync(checks="pending", pending=3)))[1][-1], ("Sync", "CI running", "wait"))
        self.assertEqual(self.steps(status(), family(sync=sync()))[1][-1], ("Sync", "green", "done"))

    def test_a_merged_pr_goes_on_with_its_sync_pr_and_its_backports(self):
        sync = {"url": SYNC, "state": "MERGED", "checks": "pass", "failed": 0, "pending": 0, "total": 5, "typed": False,
                "backports": [release("26.12", "merged", "done", 61), release("26.10", "2 failed", "todo", 62)]}
        fam = family(sync=sync, backports=[release("26.12", "merged", "done", 201), release("26.11", "merged", "done", 202),
                                           release("26.9", "resolve conflicts", "todo", 203)])
        row, steps = self.steps(status(state="MERGED"), fam, make_card(stage="backports", links=[PR]))
        self.assertEqual(steps, [("", "merged", "done"),
                                 ("Backports", "26.9 resolve conflicts", "todo"), ("", "26.12, 26.11 merged", "done"),
                                 ("Sync", "merged", "done"),
                                 ("Sync backports", "26.10 2 failed", "todo"), ("", "26.12 merged", "done")])
        self.assertEqual(row["parts"][1]["url"], "https://github.com/example-org/app/pull/203")
        self.assertEqual(track_phase(row), "backports")
        done = family(backports=[release("26.12", "merged", "done"), release("26.9", "declined", "done")])
        row, steps = self.steps(status(state="MERGED"), done)
        self.assertEqual((steps, track_phase(row)),
                         ([("", "merged", "done"), ("Backports", "26.12 merged", "done"), ("", "26.9 declined", "done")], "done"))
        self.assertEqual(self.steps(status(state="CLOSED"))[1], [("", "closed", "off")])

    def test_one_track_for_each_pr_of_the_card(self):
        card = make_card(stage="pr", links=[PR, PR2])
        rows = card_tracks(card, [family(PR), family(PR2)], {PR: status(PR, state="MERGED")})
        self.assertEqual([(r["label"], [p["text"] for p in r["parts"]]) for r in rows],
                         [("#7", ["merged"]), ("#8", ["not read yet"])])
        self.assertEqual(card_tracks(make_card(kind="review", stage="to-review", source=PR), [], {}), [])


if __name__ == "__main__":
    unittest.main()
