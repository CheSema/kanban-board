import json
import unittest
from datetime import datetime, timedelta, timezone

from kanban import activity
from kanban.review_search import Interests, ReviewSearch
from kanban.store import Store
from tests.helpers import make_card, temp_paths

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
GH = "https://github.com/example-org"
INTERESTS = {"login": "me", "expert": ["comp-alpha", "comp-beta"], "interested": ["comp-gamma"],
             "interested_max_lines": 100, "interested_max_files": 3,
             "exclude_authors": ["review-bot", "robot-x"], "first_run_days": 7}


def pr(n, labels, author="dev", repo="app", title="A change", is_bot=False):
    return {"url": f"{GH}/{repo}/pull/{n}", "title": title, "repository": {"name": repo},
            "author": {"login": author, "is_bot": is_bot}, "labels": [{"name": l} for l in labels],
            "createdAt": "2026-12-13T10:00:00Z"}


class ReviewSearchTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.paths.review_interests.write_text(json.dumps(INTERESTS))
        self.store = Store(self.paths)
        self.now = NOW
        self.found = {"expert": [], "interested": []}
        self.prs = {}       # url -> data of `gh pr view`
        self.calls = []

    def gh(self, args):
        self.calls.append(args)
        if args[:2] == ["search", "prs"]:
            query = args[args.index("--") + 1:]
            scope = "expert" if query[0] == "label:comp-alpha,comp-beta" else "interested"
            return json.dumps(self.found[scope])
        if args[:2] == ["pr", "view"]:
            return json.dumps(self.prs.get(args[2], {"state": "OPEN", "author": {"login": "dev"}, "reviews": [], "files": []}))
        raise AssertionError(args)

    def search(self):
        return ReviewSearch(self.paths, self.store, self.gh, lambda: self.now)

    def cards(self):
        return {c.id: c for c, _ in self.store.load_all().cards}

    def test_expert_and_small_interested_prs_become_new_review_cards(self):
        self.found["expert"] = [pr(1, ["comp-alpha", "pr-bugfix"]), pr(2, ["comp-beta"], repo="app-private")]
        self.found["interested"] = [pr(3, ["comp-gamma"]), pr(4, ["comp-gamma"]), pr(1, ["comp-gamma"])]
        self.prs[f"{GH}/app/pull/3"] = {"state": "OPEN", "author": {"login": "dev"}, "reviews": [],
                                               "files": [{"path": "src/a.cpp", "additions": 40, "deletions": 10},
                                                         {"path": "tests/queries/0_stateless/x.sql", "additions": 900}]}
        self.prs[f"{GH}/app/pull/4"] = {"state": "OPEN", "author": {"login": "dev"}, "reviews": [],
                                               "files": [{"path": "src/b.cpp", "additions": 150, "deletions": 0}]}
        result = self.search().run()
        self.assertEqual(sorted(result["created"]), ["rev-1", "rev-3", "rev-priv-2"])
        c = self.cards()
        self.assertEqual((c["rev-1"].kind, c["rev-1"].stage, c["rev-1"].priority, c["rev-1"].origin),
                         ("review", "new", "P3", "suggested"))   # expert bugfix
        self.assertIn("expert: comp-alpha", c["rev-1"].body)   # an expert match wins over an interested one
        self.assertEqual(c["rev-3"].priority, "P4")   # interested
        self.assertIn("50 changed lines in 1 files without tests", c["rev-3"].body)
        self.assertNotIn("rev-4", c)   # 150 lines: not easy to understand
        query = self.calls[0][self.calls[0].index("--") + 1:]
        self.assertEqual(query, ["label:comp-alpha,comp-beta", "updated:>=2026-12-07T12:00:00Z",
                                 "created:>=2026-12-07T12:00:00Z", "-author:me", "draft:false"])

    def test_skips_bots_excluded_authors_known_and_already_reviewed_prs(self):
        self.store.save(make_card(id="old", source=f"{GH}/app/pull/5"), None)
        self.found["expert"] = [pr(5, ["comp-alpha"]), pr(6, ["comp-alpha"], author="robot-x"),
                                pr(7, ["comp-alpha"], author="someapp", is_bot=True), pr(8, ["comp-alpha"]),
                                pr(9, ["comp-alpha"])]
        self.prs[f"{GH}/app/pull/8"] = {"state": "OPEN", "author": {"login": "dev"},
                                               "reviews": [{"author": {"login": "colleague"}}], "files": []}
        # Bot reviews, the author's own and the user's reviews do not make a PR taken.
        self.prs[f"{GH}/app/pull/9"] = {"state": "OPEN", "author": {"login": "dev"}, "files": [],
                                               "reviews": [{"author": {"login": "review-bot"}}, {"author": {"login": "dev"}},
                                                           {"author": {"login": "me"}}, {"author": {"login": "x[bot]"}}]}
        self.assertEqual(self.search().run()["created"], ["rev-9"])
        self.now += timedelta(hours=1)
        self.found["expert"].append(pr(10, ["comp-alpha"]))
        self.assertEqual(self.search().run()["created"], ["rev-10"])   # seen PRs are not asked again
        searches = [c for c in self.calls if c[:2] == ["search", "prs"]]
        self.assertIn("updated:>=2026-12-14T11:50:00Z", searches[-2])   # last run minus the overlap

    def test_hourly_due_and_request(self):
        s = self.search()
        self.assertTrue(s.due())
        s.run()
        self.assertFalse(s.due())
        self.now += timedelta(minutes=59)
        self.assertFalse(self.search().due())
        self.now += timedelta(minutes=1)
        self.assertTrue(self.search().due())

    def test_taken_when_a_colleague_reviews_and_done_when_the_pr_merges_or_closes(self):
        self.store.save(make_card(id="r1", kind="review", stage="new", source=f"{GH}/app/pull/11",
                                  origin="suggested"), None)
        self.store.save(make_card(id="r2", kind="review", stage="to-review", source=f"{GH}/app/pull/12",
                                  origin="suggested"), None)
        self.store.save(make_card(id="r3", kind="review", stage="reviewing", source=f"{GH}/app/pull/13",
                                  origin="suggested"), None)
        self.store.save(make_card(id="r4", kind="review", stage="new", source=f"{GH}/app/pull/14"), None)
        self.store.save(make_card(id="r5", kind="review", stage="new", source=f"{GH}/app/pull/15",
                                  origin="suggested"), None)
        for n in (13, 14):
            self.prs[f"{GH}/app/pull/{n}"] = {"state": "MERGED", "author": {"login": "dev"}, "reviews": []}
        self.prs[f"{GH}/app/pull/11"] = {"state": "OPEN", "author": {"login": "dev"},
                                                "reviews": [{"author": {"login": "colleague"}}]}
        self.prs[f"{GH}/app/pull/12"] = {"state": "CLOSED", "author": {"login": "dev"}, "reviews": []}
        self.prs[f"{GH}/app/pull/15"] = {"state": "OPEN", "author": {"login": "dev"},
                                                "reviews": [{"author": {"login": "review-bot"}}]}
        self.store.save(make_card(id="r6", kind="review", stage="new", source=f"{GH}/app/pull/16"), None)   # requested
        self.prs[f"{GH}/app/pull/16"] = {"state": "OPEN", "author": {"login": "dev"},
                                         "reviews": [{"author": {"login": "colleague"}}]}
        result = self.search().run()
        # "taken" is only for a review a colleague took (user, 2026-12-15); a merged or closed PR needs no review.
        self.assertEqual((sorted(result["taken"]), sorted(result["closed"])), (["r1"], ["r2", "r4"]))
        c = self.cards()
        self.assertEqual({k: v.stage for k, v in c.items()},
                         {"r1": "taken", "r2": "done", "r3": "reviewing", "r4": "done", "r5": "new", "r6": "new"})
        self.assertIn("Taken 2026-12-14: reviewed by colleague.", c["r1"].body)
        self.assertIn("Closed 2026-12-14: the PR is closed; no review from you.", c["r2"].body)
        self.assertIn("Closed 2026-12-14: the PR is merged; no review from you.", c["r4"].body)   # a requested review too
        from kanban import activity
        self.assertIn("taken by others: r1; PR merged or closed: r2, r4", activity.recent(self.paths)[0]["detail"])

    def test_suggested_review_becomes_the_users_when_they_are_assigned_or_requested(self):
        me = INTERESTS["login"]
        for n, stage in ((21, "new"), (22, "new"), (23, "to-review"), (24, "new")):
            self.store.save(make_card(id=f"s{n}", kind="review", stage=stage, priority="P4", origin="suggested",
                                      source=f"{GH}/app/pull/{n}"), None)
        pr = lambda **kw: dict({"state": "OPEN", "author": {"login": "dev"}, "reviews": []}, **kw)
        self.prs[f"{GH}/app/pull/21"] = pr(assignees=[{"login": me}], reviews=[{"author": {"login": "colleague"}}])
        self.prs[f"{GH}/app/pull/22"] = pr(reviewRequests=[{"__typename": "Team", "name": "core"},
                                                           {"__typename": "User", "login": me.upper()}])
        self.prs[f"{GH}/app/pull/23"] = pr(assignees=[{"login": me}])
        self.prs[f"{GH}/app/pull/24"] = pr(assignees=[{"login": "someone-else"}])
        result = self.search().run()
        self.assertEqual(sorted(result["mine"]), ["s21", "s22", "s23"])
        c = self.cards()
        self.assertEqual({k: (v.stage, v.origin, v.priority) for k, v in c.items()}, {
            "s21": ("to-review", None, "P4"),      # self-assigned: the user's now, a colleague's review does not take it
            "s22": ("to-review", None, "P1"),      # the review is requested from the user: P1, as for every requested review
            "s23": ("to-review", None, "P4"),
            "s24": ("new", "suggested", "P4")})
        self.assertIn("Yours since 2026-12-14: you are assigned to the PR.", c["s21"].body)
        self.assertIn("Yours since 2026-12-14: your review is requested.", c["s22"].body)
        self.assertEqual(self.search().run()["mine"], [])                     # once
        self.assertIn("assignees", [a for a in self.calls if a[:2] == ["pr", "view"]][-1][-1])

    def test_missing_interests_file_is_reported_and_recorded(self):
        self.paths.review_interests.unlink()
        with self.assertRaises(FileNotFoundError):
            self.search().run()
        entry = activity.recent(self.paths)[0]
        self.assertEqual((entry["what"], entry["result"]), ("reviews", "errors"))
        self.assertFalse(self.search().due())   # it waits for the next hour, it does not loop

    def test_review_priority(self):
        from kanban.review_search import review_priority
        self.assertEqual(review_priority("interested", ["pr-critical-bugfix"]), "P2")
        self.assertEqual(review_priority("expert", ["pr-performance", "comp-alpha"]), "P3")
        self.assertEqual(review_priority("expert", ["pr-feature"]), "P4")
        self.assertEqual(review_priority("interested", ["pr-bugfix"]), "P4")

    def test_bad_labels_are_refused(self):
        self.paths.review_interests.write_text(json.dumps(dict(INTERESTS, expert=["comp-alpha draft:true"])))
        with self.assertRaisesRegex(ValueError, "comp-\\* labels"):
            Interests.load(self.paths.review_interests)


if __name__ == "__main__":
    unittest.main()
