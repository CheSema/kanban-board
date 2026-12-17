import json
import unittest

from kanban import config
from kanban.backports import BackportCache
from kanban.family import SyncCache, card_families
from kanban.prstatus import PRStatus, PRStatusCache
from tests.helpers import make_card, temp_paths

PUB = "https://github.com/example-org/app/pull/100"
SYNC = "https://github.com/example-org/app-private/pull/50"
ISSUE = "https://github.com/example-org/app/issues/9"
OK = {"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS"}
FAIL = {"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "FAILURE"}


def pr(number, head, state="OPEN", checks=(), repo="app"):
    return {"number": number, "url": f"https://github.com/example-org/{repo}/pull/{number}", "state": state,
            "headRefName": head, "statusCheckRollup": list(checks)}


class FamilyTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.calls = []
        self.answers = {}
        self.prs = PRStatusCache(self.paths, run_gh=lambda a: "")
        self.syncs = SyncCache(self.paths, run_gh=self.gh)
        self.backports = BackportCache(self.paths, run_gh=self.gh)

    def gh(self, args):
        self.calls.append(args)
        answer = self.answers.get(args[args.index("--repo") + 1], [])
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer)

    def status(self, url, state="OPEN", head_ref="fix", checks="pass"):
        self.prs._entries[url] = PRStatus(url=url, state=state, review="", checks=checks, fetched=0.0, head_ref=head_ref)

    def families(self, card):
        return card_families(card, self.prs, self.syncs, self.backports)

    def test_the_sync_branch_comes_from_the_pattern_of_the_config(self):
        cfg = config.get()
        self.assertEqual(cfg.sync_branch("100"), "sync/pr/100")
        self.assertEqual(config.Config(sync_head=r"^mirror/pull-(\d+)$").sync_branch("7"), "mirror/pull-7")
        self.assertIsNone(config.Config(sync_head=r"^(?:sync|mirror)/(\d+)$").sync_branch("7"))   # no single branch name
        self.assertIsNone(config.Config().sync_branch("7"))

    def test_finds_the_sync_pr_of_a_public_pr(self):
        self.answers["example-org/app-private"] = [pr(50, "sync/pr/100", checks=[OK, FAIL], repo="app-private")]
        self.syncs.refresh([PUB, SYNC, ISSUE], now=1000.0)             # only a PR of the default repository has one
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][:9], ["pr", "list", "--repo", "example-org/app-private", "--head", "sync/pr/100",
                                             "--state", "all", "--limit"])
        found = self.syncs.cached(PUB)
        self.assertEqual((found["url"], found["state"], found["checks"], found["failed"]), (SYNC, "OPEN", "fail", 1))
        self.assertIsNone(self.syncs.cached(SYNC))
        self.syncs.refresh([PUB], now=1500.0)                          # an open sync PR: again after 10 minutes
        self.assertEqual(len(self.calls), 1)
        self.answers["example-org/app-private"] = [pr(50, "sync/pr/100", state="MERGED", repo="app-private")]
        self.syncs.refresh([PUB], now=1700.0)
        self.assertEqual((len(self.calls), self.syncs.cached(PUB)["state"]), (2, "MERGED"))
        self.syncs.refresh([PUB], now=1700.0 + 3600)                   # merged: it changes no more, 6 hours
        self.assertEqual(len(self.calls), 2)
        self.syncs.refresh([PUB], now=1700.0 + 3600, force=True)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(SyncCache(self.paths, run_gh=self.gh).cached(PUB)["url"], SYNC)   # kept on disk

    def test_a_pr_without_a_sync_pr_is_asked_again_later_and_an_error_keeps_the_old_answer(self):
        other = "https://github.com/example-org/app/pull/101"
        self.syncs.refresh([other], now=1000.0)
        self.assertEqual((self.syncs.cached(other), self.syncs.known(other)), (None, True))
        self.syncs.refresh([other], now=1000.0 + 600)
        self.assertEqual(len(self.calls), 1)                           # none yet: again after 30 minutes
        self.syncs.refresh([other], now=1000.0 + 1900)
        self.assertEqual(len(self.calls), 2)
        self.answers["example-org/app-private"] = [pr(50, "sync/pr/100", repo="app-private")]
        self.syncs.refresh([PUB], now=5000.0)
        self.answers["example-org/app-private"] = OSError("no network")
        self.syncs.refresh([PUB], now=9000.0)
        self.assertEqual(self.syncs.cached(PUB)["url"], SYNC)
        self.assertIn("no network", self.syncs.errors[PUB])

    def test_a_family_is_the_pr_its_backports_its_sync_pr_and_the_backports_of_the_sync_pr(self):
        self.status(PUB, state="MERGED")
        self.answers["example-org/app-private"] = [pr(50, "sync/pr/100", state="MERGED", repo="app-private")]
        self.syncs.refresh([PUB], now=1000.0)
        self.answers["example-org/app"] = [pr(201, "backport/26.12/100", state="MERGED"), pr(202, "cherrypick/26.11/100")]
        self.answers["example-org/app-private"] = [pr(61, "backport/release/26.12/50", checks=[OK], repo="app-private")]
        self.backports.refresh([PUB, SYNC], now=1000.0)
        card = make_card(links=[PUB, ISSUE])
        (family,) = self.families(card)
        self.assertEqual(family["url"], PUB)
        self.assertEqual([(b["release"], b["text"]) for b in family["backports"]],
                         [("26.12", "merged"), ("26.11", "resolve conflicts")])
        self.assertEqual((family["sync"]["url"], family["sync"]["state"]), (SYNC, "MERGED"))
        self.assertEqual([(b["release"], b["text"], b["url"]) for b in family["sync"]["backports"]],   # one level under the sync PR
                         [("26.12", "green: merge it", "https://github.com/example-org/app-private/pull/61")])
        self.assertEqual(family["members"], [])                        # nothing of it is typed on the card

    def test_links_typed_by_hand_go_into_their_family(self):
        bp_pub = "https://github.com/example-org/app/pull/201"
        bp_priv = "https://github.com/example-org/app-private/pull/61"
        other = "https://github.com/example-org/app/pull/300"
        self.status(PUB, state="MERGED")
        self.status(SYNC, state="MERGED", head_ref="sync/pr/100")
        self.status(bp_pub, state="MERGED", head_ref="backport/26.12/100")
        self.status(bp_priv, state="OPEN", head_ref="backport/release/26.12/50", checks="fail")
        self.status(other)
        card = make_card(links=[bp_priv, PUB, other, SYNC, bp_pub, ISSUE])
        first, second = self.families(card)                            # nothing was read from GitHub: the links say it all
        self.assertEqual((first["url"], second["url"], second["sync"], second["backports"]), (PUB, other, None, []))
        self.assertEqual([(b["release"], b["url"]) for b in first["backports"]], [("26.12", bp_pub)])
        self.assertEqual(first["sync"]["url"], SYNC)
        self.assertEqual([(b["release"], b["tone"], b["url"]) for b in first["sync"]["backports"]], [("26.12", "todo", bp_priv)])
        self.assertEqual(sorted(first["members"]), sorted([SYNC, bp_pub, bp_priv]))
        self.assertEqual(self.calls, [])

    def test_a_sync_pr_or_a_backport_without_its_origin_on_the_card_is_its_own_family(self):
        bp = "https://github.com/example-org/app-private/pull/61"
        self.status(SYNC, state="MERGED", head_ref="sync/pr/100")       # the public PR is not on this card
        self.status(bp, state="MERGED", head_ref="backport/release/26.12/50")
        lonely = "https://github.com/example-org/app/pull/900"
        self.status(lonely, head_ref="backport/26.12/777")              # the backport of a PR nobody linked
        first, second = self.families(make_card(links=[SYNC, bp, lonely]))
        self.assertEqual((first["url"], first["sync"], [b["url"] for b in first["backports"]]), (SYNC, None, [bp]))
        self.assertEqual((second["url"], second["backports"]), (lonely, []))
        self.assertEqual(self.families(make_card(kind="review", stage="to-review", source=PUB)), [])   # someone else's PR


if __name__ == "__main__":
    unittest.main()
