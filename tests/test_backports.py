import json
import subprocess
import unittest

from kanban.backports import BackportCache, release_states
from tests.helpers import temp_paths

PUB = "https://github.com/example-org/app/pull/100"
PRIV = "https://github.com/example-org/app-private/pull/50"
OK = {"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS"}
FAIL = {"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "FAILURE"}
RUN = {"__typename": "CheckRun", "status": "IN_PROGRESS", "conclusion": ""}


def pr(number, head, state="OPEN", checks=(), repo="app"):
    return {"number": number, "url": f"https://github.com/example-org/{repo}/pull/{number}", "state": state,
            "headRefName": head, "statusCheckRollup": list(checks)}


class BackportsTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.calls = []
        self.answers = {}

    def gh(self, args):
        self.calls.append(args)
        answer = self.answers[args[args.index("--repo") + 1]]
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer)

    def cache(self):
        return BackportCache(self.paths, run_gh=self.gh)

    def test_finds_backport_and_cherry_pick_prs_of_a_merged_pr(self):
        self.answers["example-org/app"] = [
            pr(201, "backport/26.12/100", checks=[OK, FAIL, FAIL, RUN]),
            pr(202, "cherrypick/26.11/100"),
            pr(203, "cherrypick/26.9/100", state="CLOSED"),
            pr(204, "cherrypick/26.8/100", state="MERGED"), pr(205, "backport/26.8/100", state="MERGED"),
            pr(206, "backport/26.12/1000"),                      # another PR whose number contains 100
            pr(207, "some-branch-100")]
        c = self.cache()
        c.refresh([PUB], now=1000.0)
        self.assertEqual(self.calls[0][:4], ["pr", "list", "--repo", "example-org/app"])
        self.assertIn("100 in:title", self.calls[0])
        got = [(s["release"], s["text"], s["tone"], s["url"].rsplit("/", 1)[1]) for s in release_states(c.cached(PUB))]
        self.assertEqual(got, [("26.12", "2 failed, 1 running", "todo", "201"), ("26.11", "resolve conflicts", "todo", "202"),
                               ("26.9", "declined", "done", "203"), ("26.8", "merged", "done", "205")])
        c.refresh([PUB], now=1500.0)                             # within 10 minutes: no new call
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.cache().cached(PUB)), 5)        # kept on disk
        c.refresh([PUB], now=1500.0, force=True)
        self.assertEqual(len(self.calls), 2)

    def test_private_release_branches_and_other_states(self):
        self.answers["example-org/app-private"] = [
            pr(301, "backport/stable/26.12/50", checks=[OK, RUN], repo="app-private"),
            pr(302, "backport/stable/26.10/50", checks=[OK, OK], repo="app-private"),
            pr(303, "backport/stable/26.8/50", state="CLOSED", repo="app-private"),
            pr(304, "cherrypick/stable/26.6/50", state="MERGED", repo="app-private"),
            pr(305, "backport/stable/26.4/50", repo="app-private")]
        c = self.cache()
        c.refresh([PRIV], now=1.0)
        self.assertEqual([(s["release"], s["text"], s["tone"]) for s in release_states(c.cached(PRIV))],
                         [("26.12", "CI running, 1 of 2 left", "wait"), ("26.10", "green: merge it", "todo"),
                          ("26.8", "declined", "done"), ("26.6", "backport PR not created yet", "wait"),
                          ("26.4", "open", "wait")])

    def test_a_failed_read_keeps_the_old_result_and_is_reported(self):
        self.answers["example-org/app"] = [pr(201, "backport/26.12/100")]
        c = self.cache()
        c.refresh([PUB], now=1.0)
        self.answers["example-org/app"] = subprocess.CalledProcessError(1, ["gh"], stderr="rate limit")
        c.refresh([PUB], now=2000.0)
        self.assertEqual(len(c.cached(PUB)), 1)
        self.assertIn("rate limit", c.errors[PUB])
        self.assertIsNone(c.cached("https://github.com/example-org/app/pull/7"))   # never read


if __name__ == "__main__":
    unittest.main()
