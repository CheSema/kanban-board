import json
import subprocess
import unittest

from kanban.prstatus import (review_threads, PRStatus, PRStatusCache, has_security_label, is_pr_url, pr_left, pr_state_label,
                             pr_status_rows, suggest, sync_pairs)
from tests.helpers import make_card, temp_paths

PR1 = "https://github.com/example-org/app/pull/1"
PR2 = "https://github.com/example-org/app/pull/2"


def gh_answer(state="OPEN", review="", checks=(), head_ref=""):
    return json.dumps({"state": state, "reviewDecision": review, "statusCheckRollup": list(checks),
                       "headRefName": head_ref})


def threads_answer(author="me", threads=(), latest=(), queue_position=None, head="H1", draft=False):
    """GraphQL answer: threads are (resolved, opener login, opener type, last commenter login); latest
    reviews are (login, state) or (login, state, the commit they are about)."""
    reviews = [{"state": r[1], "author": {"__typename": "User", "login": r[0]},
                "commit": {"oid": r[2] if len(r) > 2 else head}} for r in latest]
    return json.dumps({"data": {"repository": {"pullRequest": {
        "author": {"login": author}, "isInMergeQueue": queue_position is not None, "isDraft": draft, "headRefOid": head,
        "mergeQueueEntry": None if queue_position is None else {"position": queue_position, "state": "AWAITING_CHECKS"},
        "reviewThreads": {"nodes": [{"isResolved": r, "opener": {"nodes": [{"author": {"__typename": t, "login": o}}]},
                                     "latest": {"nodes": [{"author": {"login": l}}]}} for r, o, t, l in threads]},
        "latestReviews": {"nodes": reviews}}}}})


class PRStatusTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.gh_calls = []
        self.answer = gh_answer(checks=[{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS"}])
        self.threads = threads_answer()
        self.api_calls = []

    def gh(self, args):
        if args[0] == "api":                  # review threads: a second call per PR
            self.api_calls.append(args)
            return self.threads
        self.gh_calls.append(args)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def cache(self):
        return PRStatusCache(self.paths, run_gh=self.gh)

    def test_is_pr_url(self):
        self.assertTrue(is_pr_url(PR1))
        self.assertFalse(is_pr_url("https://github.com/example-org/app/issues/1"))

    def test_cached_never_calls_gh(self):
        self.assertIsNone(self.cache().cached(PR1))
        self.assertEqual(self.gh_calls, [])

    def test_refresh_only_stale_entries(self):
        c = self.cache()
        c.refresh_stale([PR1, "https://example.com"], now=1000.0)
        self.assertEqual(len(self.gh_calls), 1)
        c.refresh_stale([PR1], now=1500.0)
        self.assertEqual(len(self.gh_calls), 1)
        c.refresh_stale([PR1], now=1601.0)
        self.assertEqual(len(self.gh_calls), 2)
        self.assertEqual(self.cache().cached(PR1).checks, "pass")   # persisted

    def test_checks_mapping(self):
        c = self.cache()
        self.answer = gh_answer(state="OPEN", review="APPROVED", checks=[
            {"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS"},
            {"__typename": "CheckRun", "status": "IN_PROGRESS", "conclusion": ""}])
        c.refresh_stale([PR1], now=1.0)
        self.assertEqual((c.cached(PR1).review, c.cached(PR1).checks), ("APPROVED", "pending"))
        self.answer = gh_answer(checks=[{"__typename": "StatusContext", "state": "FAILURE"},
                                        {"__typename": "CheckRun", "status": "IN_PROGRESS", "conclusion": ""}])
        c.refresh_stale([PR1], now=1000.0)
        self.assertEqual(c.cached(PR1).checks, "fail")
        self.answer = gh_answer(checks=[])
        c.refresh_stale([PR1], now=2000.0)
        self.assertEqual(c.cached(PR1).checks, "none")

    def test_cache_write_does_not_use_a_fixed_temp_name(self):
        (self.paths.cache_dir / "prs.tmp").mkdir(parents=True)
        self.cache().refresh_stale([PR1], now=1000.0)
        self.assertEqual(self.cache().cached(PR1).checks, "pass")

    def test_gh_failure_keeps_old_entry(self):
        c = self.cache()
        c.refresh_stale([PR1], now=1000.0)
        self.answer = subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 502")
        c.refresh_stale([PR1], now=2000.0)
        self.assertEqual(c.cached(PR1).fetched, 1000.0)
        self.assertIn(PR1, c.errors)

    def st(self, url, state):
        return PRStatus(url=url, state=state, review="", checks="pass", fetched=0.0)

    def test_gh_failure_waits_a_ttl_before_retry(self):
        c = self.cache()
        self.answer = subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 404")
        c.refresh_stale([PR1], now=1000.0)
        c.refresh_stale([PR1], now=1060.0)
        self.assertEqual(len(self.gh_calls), 1)
        c.refresh_stale([PR1], now=1601.0)
        self.assertEqual(len(self.gh_calls), 2)

    def test_issue_status_fetched_and_counted(self):
        issue = "https://github.com/example-org/app/issues/7"
        self.answer = json.dumps({"state": "OPEN", "comments": [{"body": "a"}, {"body": "b"}]})
        c = self.cache()
        c.refresh_stale([issue], now=1.0)
        st = c.cached(issue)
        self.assertEqual((st.kind, st.state, st.comments), ("issue", "OPEN", 2))
        self.assertIn("issue", self.gh_calls[0])

    def pr_answer(self, comments=1, checks="SUCCESS", updated="2026-12-14T10:00:00Z", head="abc"):
        return json.dumps({"state": "OPEN", "reviewDecision": "", "headRefOid": head, "updatedAt": updated,
                           "comments": [{}] * comments, "reviews": [],
                           "statusCheckRollup": [{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": checks}]})

    def test_fingerprint_ignores_edit_times(self):
        c = self.cache()
        self.answer = self.pr_answer(updated="2026-12-14T10:00:00Z")
        c.refresh_stale([PR1], now=1000.0)
        first = c.link_fingerprint(PR1)
        self.answer = self.pr_answer(updated="2026-12-14T11:00:00Z")
        c.refresh_stale([PR1], now=2000.0)
        self.assertEqual(c.link_fingerprint(PR1), first)
        self.assertIsNone(c.link_fingerprint(PR2))

    def test_fingerprint_changes_on_new_comment_and_ci(self):
        c = self.cache()
        self.answer = self.pr_answer()
        c.refresh_stale([PR1], now=1000.0)
        a = c.link_fingerprint(PR1)
        self.answer = self.pr_answer(comments=2)
        c.refresh_stale([PR1], now=2000.0)
        b = c.link_fingerprint(PR1)
        self.answer = self.pr_answer(comments=2, checks="FAILURE")
        c.refresh_stale([PR1], now=3000.0)
        self.assertEqual(len({a, b, c.link_fingerprint(PR1)}), 3)

    def test_old_cache_entries_load(self):
        (self.paths.cache_dir / "prs.json").write_text(json.dumps({PR1: {
            "url": PR1, "state": "OPEN", "review": "", "checks": "pass", "fetched": 1.0}}))
        st = self.cache().cached(PR1)
        self.assertEqual((st.kind, st.comments, st.head), ("pr", 0, ""))

    def test_review_threads_and_change_requests_read(self):
        self.threads = threads_answer(author="me", threads=[
            (False, "review-bot", "User", "review-bot"),                                   # a known bot account
            (False, "copilot-pull-request-reviewer", "Bot", "copilot-pull-request-reviewer"),   # GitHub says bot
            (True, "alice", "User", "alice"),                                                    # resolved
            (False, "bob", "User", "me"),                                                        # answered: their move
            (False, "carol", "User", "carol")],
            latest=[("dave", "CHANGES_REQUESTED"), ("erin", "APPROVED"), ("me", "COMMENTED")])
        c = self.cache()
        c.refresh_stale([PR1], now=1.0, threads_for={PR1})
        s = c.cached(PR1)
        self.assertEqual((s.bot_threads, s.human_threads, s.changes_by), (2, 1, ["dave"]))
        args = self.api_calls[0]
        self.assertEqual(args[:2], ["api", "graphql"])
        for value in ("owner=example-org", "name=app", "number=1"):
            self.assertIn(value, args)

    def test_bot_verdict_and_whose_turn_it_is_after_an_answer(self):
        self.threads = threads_answer(author="me", head="H2", draft=True, threads=[
            (False, "review-bot", "User", "review-bot"),          # a bot finding: the author's turn
            (False, "review-bot", "User", "me"),                  # answered: the bot's turn
            (False, "bob", "User", "me"),                         # answered: the reviewer's turn
            (False, "carol", "User", "carol"),                    # a question: the author's turn
            (True, "bob", "User", "me")],
            latest=[("review-bot", "APPROVED", "H1"), ("bob", "COMMENTED"), ("carol", "CHANGES_REQUESTED"), ("me", "COMMENTED")])
        c = self.cache()
        c.refresh_stale([PR1], now=1.0, threads_for={PR1})
        s = c.cached(PR1)
        self.assertEqual((s.bot_threads, s.bot_answered, s.human_threads, s.human_answered), (1, 1, 1, 1))
        self.assertEqual((s.bot_review, s.human_reviewers, s.draft), ("approved_old", ["bob", "carol"], True))   # the bot approved a commit before the last push
        verdict = lambda latest: review_threads(json.loads(threads_answer(head="H2", latest=latest)))["bot_review"]
        self.assertEqual(verdict([("review-bot", "APPROVED", "H2")]), "approved")
        self.assertEqual(verdict([("review-bot", "APPROVED", "H2"), ("lint[bot]", "COMMENTED")]), "approved")
        self.assertEqual(verdict([("review-bot", "APPROVED", "H2"), ("lint[bot]", "CHANGES_REQUESTED")]), "changes")
        self.assertEqual(verdict([("review-bot", "COMMENTED")]), "commented")
        self.assertEqual(verdict([("review-bot", "DISMISSED"), ("bob", "APPROVED")]), "")        # no verdict of a bot
        old = PRStatus(url=PR1, state="OPEN", review="", checks="pass", fetched=0.0)             # read before these fields
        self.assertEqual((old.bot_review, old.bot_answered, old.human_answered, old.human_reviewers, old.draft),
                         ("", None, None, [], False))

    def test_the_users_own_review_and_the_answers_to_it(self):
        self.threads = threads_answer(author="alice", head="H2", threads=[
            (False, "me", "User", "alice"),          # the user's thread, the author answered: the user's turn
            (False, "Me", "User", "me"),             # the user wrote last: the author's turn
            (True, "me", "User", "alice"),           # resolved
            (False, "bob", "User", "alice")],        # somebody else's thread
            latest=[("me", "COMMENTED", "H1"), ("bob", "APPROVED")])
        c = self.cache()
        c.me = lambda: "Me"                          # the user's GitHub login
        c.refresh_stale([PR1], now=1.0, threads_for={PR1})
        s = c.cached(PR1)
        self.assertEqual((s.my_review, s.my_review_old, s.my_threads, s.my_answered), ("COMMENTED", True, 2, 1))
        c.me = lambda: ""                            # no login known: nothing to say about the user's review
        c.refresh_stale([PR1], now=2.0, threads_for={PR1}, force=True)
        s = c.cached(PR1)
        self.assertEqual((s.my_review, s.my_review_old, s.my_threads, s.my_answered), ("", False, None, None))

    def test_merge_queue_and_open_discussions_read(self):
        self.threads = threads_answer(author="me", queue_position=3, threads=[
            (False, "bob", "User", "me"),            # answered by the author: not left for the user, still open
            (False, "carol", "User", "carol"), (True, "dan", "User", "dan")])
        c = self.cache()
        c.refresh_stale([PR1], now=1.0, threads_for={PR1})
        s = c.cached(PR1)
        self.assertEqual((s.in_queue, s.queue_position, s.open_threads, s.human_threads), (True, 3, 2, 1))

    def test_merged_and_slow_links_polled_less_often(self):
        c = self.cache()
        self.answer = gh_answer(state="MERGED")
        c.refresh_stale([PR1], now=0.0)
        self.answer = gh_answer(state="OPEN")
        c.refresh_stale([PR2], now=0.0, slow={PR2})
        c.refresh_stale([PR1, PR2], now=1000.0, slow={PR2})          # past 10 minutes: neither
        self.assertEqual(len(self.gh_calls), 2)
        c.refresh_stale([PR1, PR2], now=3700.0, slow={PR2})          # past an hour: the slow one
        self.assertEqual([a[2] for a in self.gh_calls[2:]], [PR2])
        c.refresh_stale([PR1, PR2], now=6 * 3600 + 1.0, slow={PR2})  # past 6 hours: the merged one too
        self.assertEqual(sorted(a[2] for a in self.gh_calls[3:]), [PR1, PR2])

    def test_forced_reads(self):
        c = self.cache()
        c.refresh_stale([PR1], now=0.0)
        c.refresh_stale([PR1], now=10.0, force=True)                  # "read PRs now"
        self.assertEqual(len(self.gh_calls), 2)
        self.answer = gh_answer(state="MERGED")
        c.refresh_stale([PR2], now=20.0)
        c.refresh_stale([PR1, PR2], now=30.0, force=True)             # a merged PR keeps its 6-hour interval
        self.assertEqual([a[2] for a in self.gh_calls[3:]], [PR1])

    def test_links_read_eight_at_a_time(self):
        import threading
        barrier = threading.Barrier(3, timeout=5)   # only reads under way at the same time pass it
        urls = [f"https://github.com/example-org/app/pull/{n}" for n in range(1, 4)]

        def gh(args):
            barrier.wait()
            return gh_answer()
        c = PRStatusCache(self.paths, run_gh=gh)
        c.refresh_stale(urls, now=1.0)
        self.assertEqual(sorted(u for u in urls if c.cached(u)), sorted(urls))

    def test_threads_read_only_for_listed_prs(self):
        c = self.cache()
        c.refresh_stale([PR1, PR2], now=0.0, threads_for={PR1})
        self.assertEqual([a[-1] for a in self.api_calls], ["number=1"])
        self.assertIsNone(c.cached(PR2).open_threads)

    def test_labels_read_and_security_detected(self):
        self.answer = json.dumps({"state": "OPEN", "reviewDecision": "", "statusCheckRollup": [],
                                  "labels": [{"name": "Sec-High"}, {"name": "comp-mergetree"}]})
        c = self.cache()
        c.refresh_stale([PR1], now=1.0)
        self.assertEqual(c.cached(PR1).labels, ["sec-high", "comp-mergetree"])
        self.assertIn("labels", self.gh_calls[0][-1])
        self.assertTrue(has_security_label([c.cached(PR1)]))
        self.assertTrue(has_security_label([self.status(labels=["sec-team"]), None]))
        self.assertFalse(has_security_label([self.status(labels=["security", "sec-false"])]))   # not real
        self.assertFalse(has_security_label([self.status(labels=["comp-rbac"])]))

    def test_state_label(self):
        self.assertEqual(pr_state_label(self.status(state="MERGED")), "merged")
        self.assertEqual(pr_state_label(self.status(in_queue=True, queue_position=3, review="APPROVED")),
                         "in merge queue (#3)")
        self.assertEqual(pr_state_label(self.status(review="APPROVED", open_threads=2)),
                         "approved; 2 open discussions block merge")
        self.assertEqual(pr_state_label(self.status(review="APPROVED", open_threads=0)), "approved")
        self.assertEqual(pr_state_label(self.status(open_threads=1)), "1 open discussion")
        self.assertEqual(pr_state_label(self.status(review="CHANGES_REQUESTED", open_threads=0)), "changes requested")
        self.assertEqual(pr_state_label(self.status(open_threads=0)), "open")

    def test_left_ends_with_the_merge_state(self):
        card = make_card(stage="review", links=[PR1])
        self.assertEqual(pr_left(card, [self.status(review="APPROVED", in_queue=True, queue_position=3)])["text"],
                         "in merge queue (#3)")
        self.assertEqual(pr_left(card, [self.status(review="APPROVED", open_threads=2)])["text"],
                         "approved — 2 open discussions block merge")
        self.assertEqual(pr_left(card, [self.status(open_threads=1)])["text"],
                         "nothing left for you — waiting for review; 1 open discussion")

    def status(self, url=PR1, **kw):
        fields = dict(url=url, state="OPEN", review="", checks="pass", fetched=0.0, head="h", checks_total=10,
                      checks_pending=0, checks_failed=0, bot_threads=0, human_threads=0, changes_by=[], open_threads=0)
        fields.update(kw)
        return PRStatus(**fields)

    def test_left_lists_what_is_open_for_the_user(self):
        card = make_card(stage="pr", links=[PR1])
        left = pr_left(card, [self.status(checks="fail", checks_failed=2, bot_threads=3, human_threads=1,
                                          changes_by=["dave"])])
        self.assertEqual(left["items"], ["fix CI: 2 failed, not judged", "answer 3 bot threads",
                                         "answer 1 review thread", "changes requested by dave"])
        judged = dict(stage="pr", links=[PR1], ci_note="x", ci_head="h:2")
        failing = [self.status(checks="fail", checks_failed=2)]
        left = pr_left(make_card(ci_verdict="unrelated", **judged), failing)               # acknowledged: done
        self.assertEqual((left["items"], left["text"]), ([], "nothing left for you — waiting for review"))
        self.assertEqual(pr_left(make_card(ci_verdict="related", **judged), failing)["items"],
                         ["fix CI: 2 failed (related)"])
        self.assertEqual(pr_left(card, [self.status(checks="pending", checks_pending=4)])["items"],
                         ["CI running (4 of 10)"])
        self.assertEqual(pr_left(card, [self.status(bot_threads=None, human_threads=None)])["items"],
                         ["review threads not read yet"])
        self.assertEqual(pr_left(card, [self.status(review="APPROVED")])["text"], "approved — ready to merge")
        two = make_card(stage="pr", links=[PR1, PR2])
        self.assertEqual(pr_left(two, [self.status(bot_threads=1), self.status(url=PR2, human_threads=2)])["items"],
                         ["#1: answer 1 bot thread", "#2: answer 2 review threads"])
        self.assertIsNone(pr_left(card, [self.status(state="MERGED")]))

    def rows(self, card, statuses):
        """{label: [(pr tag, text, tone), ...]}"""
        return {r["label"]: [(p["pr"], p["text"], p["tone"]) for p in r["parts"]] for r in pr_status_rows(card, statuses)}

    def test_status_rows_of_one_pr(self):
        card = make_card(stage="pr", links=[PR1])
        self.assertEqual(self.rows(card, [self.status(checks="fail", checks_failed=4, checks_pending=2, bot_threads=1,
                                                      human_threads=2, changes_by=["dave"])]),
                         {"CI": [("", "4 failed, not judged, 2 running", "todo")],
                          "Review": [("", "1 bot thread to answer", "todo"), ("", "2 review threads to answer", "todo"),
                                     ("", "changes requested by dave", "todo")]})
        judged = dict(stage="pr", links=[PR1], ci_note="05315 is flaky on master", ci_head="h:2")
        failing = [self.status(checks="fail", checks_failed=2)]
        rows = pr_status_rows(make_card(ci_verdict="unrelated", **judged), failing)
        self.assertEqual((rows[0]["parts"][0]["text"], rows[0]["parts"][0]["tone"], rows[0]["parts"][0]["title"]),
                         ("2 failed, unrelated", "done", "05315 is flaky on master"))
        self.assertEqual(self.rows(make_card(ci_verdict="related", **judged), failing)["CI"],
                         [("", "2 failed, related", "todo")])
        self.assertEqual(self.rows(card, [self.status(checks="pending", checks_pending=4)]),
                         {"CI": [("", "running, 4 of 10 left", "wait")], "Review": [("", "waiting for review", "wait")]})
        self.assertEqual(self.rows(card, [self.status(review="APPROVED")]),
                         {"CI": [("", "green", "done")], "Review": [("", "approved", "done")]})
        self.assertEqual(self.rows(card, [self.status(review="APPROVED", open_threads=2)])["Review"],
                         [("", "approved, 2 open discussions block merge", "wait")])
        self.assertEqual(self.rows(card, [self.status(review="APPROVED", in_queue=True, queue_position=3)])["Review"],
                         [("", "in merge queue (#3)", "done")])
        self.assertEqual(self.rows(card, [self.status(bot_threads=None, human_threads=None)])["Review"],
                         [("", "threads not read yet", "wait")])
        self.assertEqual(self.rows(card, [self.status(checks="none")]), {"Review": [("", "waiting for review", "wait")]})
        self.assertEqual(pr_status_rows(card, [self.status(state="MERGED")]), [])

    def test_status_rows_name_each_pr_once_and_the_sync_pr(self):
        public = "https://github.com/example-org/app/pull/100001"
        sync = "https://github.com/example-org/app-private/pull/50001"
        card = make_card(stage="pr", links=[public, sync, PR2])
        rows = self.rows(card, [self.status(url=public, human_threads=2),
                                self.status(url=sync, head_ref="sync/pr/100001", checks="fail", checks_failed=1),
                                self.status(url=PR2, checks="pending", checks_pending=1)])
        self.assertEqual(rows, {"CI": [("#2", "running, 1 of 10 left", "wait"), ("#100001", "green", "done"),
                                       ("sync", "1 failed, not judged", "todo")],
                                "Review": [("#2", "waiting for review", "wait"),
                                           ("#100001", "2 review threads to answer", "todo")]})   # no review of a sync PR

    def test_suggest_between_pr_and_review_by_what_is_left(self):
        self.assertEqual(suggest(make_card(stage="pr", links=[PR1]), [self.status()]),
                         ("review", "nothing left for you"))
        self.assertEqual(suggest(make_card(stage="review", links=[PR1]), [self.status(bot_threads=1)]),
                         ("pr", "answer 1 bot thread"))
        self.assertIsNone(suggest(make_card(stage="review", links=[PR1]), [self.status(checks="pending", checks_pending=1)]))
        self.assertIsNone(suggest(make_card(stage="pr", links=[PR1]), [self.status(checks="pending", checks_pending=1)]))
        self.assertIsNone(suggest(make_card(stage="review", links=[PR1]), [self.status()]))

    def test_head_branch_read(self):
        self.answer = gh_answer(head_ref="sync/pr/1")
        c = self.cache()
        c.refresh_stale([PR1], now=1.0)
        self.assertEqual(c.cached(PR1).head_ref, "sync/pr/1")
        self.assertIn("headRefName", self.gh_calls[0][-1])

    def test_sync_pr_paired_with_its_public_pr(self):
        public = "https://github.com/example-org/app/pull/100001"
        sync = "https://github.com/example-org/app-private/pull/50001"
        own = "https://github.com/example-org/app-private/pull/50003"
        statuses = [self.status(url=public), self.status(url=sync, head_ref="sync/pr/100001"),
                    self.status(url=own, head_ref="compact-merge-single-buffer")]
        self.assertEqual(sync_pairs(statuses), {sync: public})
        self.assertEqual(sync_pairs(statuses[1:]), {})                    # the public PR is not on the card
        card = make_card(stage="pr", links=[public, sync])
        left = pr_left(card, [self.status(url=public, bot_threads=1),
                              self.status(url=sync, head_ref="sync/pr/100001", checks="fail", checks_failed=1)])
        self.assertEqual(left["items"], ["#100001: answer 1 bot thread", "sync PR: fix CI: 1 failed, not judged"])

    def test_merge_queue_stage_suggestions(self):
        public = "https://github.com/example-org/app/pull/100001"
        sync = "https://github.com/example-org/app-private/pull/50001"
        queued = self.status(url=public, review="APPROVED", in_queue=True, queue_position=3)
        open_sync = self.status(url=sync, head_ref="sync/pr/100001")
        for stage in ("pr", "review"):
            self.assertEqual(suggest(make_card(stage=stage, links=[public, sync]), [queued, open_sync]),
                             ("merge-queue", "in the merge queue"))            # the sync PR is not queued itself
        self.assertIsNone(suggest(make_card(stage="merge-queue", links=[public]), [queued]))
        merged = self.status(url=public, state="MERGED")
        self.assertEqual(suggest(make_card(stage="merge-queue", links=[public]), [merged]), ("backports", "all PRs merged"))
        kicked = self.status(url=public, review="APPROVED", checks="fail", checks_failed=2)
        self.assertEqual(suggest(make_card(stage="merge-queue", links=[public]), [kicked]),
                         ("pr", "fix CI: 2 failed, not judged"))
        left = self.status(url=public, review="APPROVED")
        self.assertEqual(suggest(make_card(stage="merge-queue", links=[public]), [left]),
                         ("review", "the PR left the merge queue"))

    def test_review_card_follows_its_source_pr_through_the_merge_queue(self):
        review = lambda stage: make_card(kind="review", stage=stage, source=PR1)        # the PR is the source, not a link
        queued = self.status(review="APPROVED", in_queue=True, queue_position=2)
        self.assertEqual(suggest(review("posted"), [queued]), ("merge-queue", "in the merge queue"))
        self.assertIsNone(suggest(review("merge-queue"), [queued]))
        self.assertEqual(suggest(review("merge-queue"), [self.status(state="MERGED")]), ("done", "PR merged"))
        self.assertEqual(suggest(review("merge-queue"), [self.status(state="CLOSED")]), ("done", "PR closed"))
        self.assertEqual(suggest(review("merge-queue"), [self.status(review="APPROVED")]),
                         ("posted", "the PR left the merge queue"))
        self.assertEqual(suggest(review("posted"), [self.status(state="MERGED")]), ("done", "PR merged"))
        self.assertIsNone(suggest(review("reviewing"), [queued]))                       # the review is not posted yet

    def test_suggest_backports_when_all_merged(self):
        card = make_card(stage="review", links=[PR1, PR2, "https://github.com/example-org/app/issues/5"])
        self.assertEqual(suggest(card, [self.st(PR1, "MERGED"), self.st(PR2, "MERGED")]), ("backports", "all PRs merged"))
        review = make_card(kind="review", stage="posted", links=[PR1])
        self.assertEqual(suggest(review, [self.st(PR1, "CLOSED")]), ("done", "PR closed"))

    def test_suggest_none_when_one_open(self):
        card = make_card(stage="pr", links=[PR1, PR2])
        self.assertIsNone(suggest(card, [self.st(PR1, "MERGED"), self.st(PR2, "OPEN")]))
        self.assertIsNone(suggest(card, [self.st(PR1, "MERGED")]))   # PR2 status unknown
        self.assertIsNone(suggest(make_card(stage="code", links=[PR1]), [self.st(PR1, "MERGED")]))


if __name__ == "__main__":
    unittest.main()
