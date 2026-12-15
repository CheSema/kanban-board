import json
import unittest
from datetime import datetime, timedelta, timezone

from kanban.intake import AgentResult, Intake
from kanban.store import Store
from tests.helpers import make_card, temp_paths

CET = timezone(timedelta(hours=1))
GH = "https://github.com/example-org"


def issue(repo, n, title="An issue", days_ago=1, labels=()):
    return {"url": f"{GH}/{repo}/issues/{n}", "title": title, "repository": {"name": repo},
            "labels": [{"name": l} for l in labels],
            "updatedAt": (datetime(2026, 12, 14, tzinfo=timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")}


def pr(repo, n, title="A PR", days_ago=1):
    return {"url": f"{GH}/{repo}/pull/{n}", "title": title, "repository": {"name": repo},
            "updatedAt": (datetime(2026, 12, 14, tzinfo=timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")}


class IntakeTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.store = Store(self.paths)
        self.issues, self.prs = [], []
        self.agent_result = AgentResult(True, [])
        self.gh_error = None
        self.now = datetime(2026, 12, 14, 9, 0, tzinfo=CET)

    def gh(self, args):
        if self.gh_error:
            raise self.gh_error
        return json.dumps(self.issues if args[1] == "issues" else self.prs)

    def intake(self):
        return Intake(self.paths, self.store, self.gh, lambda: self.agent_result, lambda: self.now, tz=CET)

    def cards(self):
        return {c.id: c for c, _ in self.store.load_all().cards}

    def test_first_run_takes_last_30_days_and_marks_older_seen(self):
        self.issues = [issue("app", 1, days_ago=5), issue("app", 2, days_ago=40)]
        it = self.intake()
        result = it.run()
        self.assertEqual(sorted(self.cards()), ["ch-1"])
        self.assertEqual(result["skipped_old"], 1)
        it.run()                                                  # later runs: the old one stays off
        self.assertEqual(sorted(self.cards()), ["ch-1"])
        self.issues.append(issue("app", 3, days_ago=60))   # assigned later, but old activity
        it.run()
        self.assertIn("ch-3", self.cards())                       # after the first run there is no cutoff

    def test_first_run_takes_old_crash_and_security_issues(self):
        self.issues = [issue("app-private", 1, days_ago=200, labels=["crash-auto"]),
                       issue("app-private", 2, days_ago=200, labels=["security"]),
                       issue("app-private", 3, days_ago=200)]
        result = self.intake().run()
        self.assertEqual(sorted(self.cards()), ["priv-1", "priv-2"])
        self.assertEqual(result["skipped_old"], 1)

    def test_existing_card_url_skipped(self):
        self.store.save(make_card(id="mine", source=f"{GH}/app/issues/1"), None)
        self.issues = [issue("app", 1)]
        self.intake().run()
        self.assertEqual(sorted(self.cards()), ["mine"])

    def test_deleted_card_does_not_come_back(self):
        self.issues = [issue("app", 1)]
        it = self.intake()
        it.run()
        (self.paths.cards_dir / "ch-1.md").unlink()
        it.run()
        self.assertEqual(self.cards(), {})

    def test_kind_priority_and_id_mapping(self):
        self.issues = [issue("escalations", 8000), issue("incidents", 2000),
                       issue("app-private", 90000, title="[SECURITY] [P2] Something"),
                       issue("app-private", 90001, labels=["security"]),
                       issue("app-private", 90002), issue("app", 5),
                       issue("app", 6, labels=["feature"]),
                       issue("app-private", 90003, labels=["crash-auto", "comp-mergetree"]),
                       issue("app-private", 90004, labels=["crash-live"]), issue("app", 9, labels=["crash"]),
                       issue("app-private", 90005, labels=["crash-auto", "security"]),
                       issue("app-private", 90006, labels=["fuzz"]), issue("app", 10, labels=["sanitizer"])]
        self.prs = [pr("app", 7), pr("app-private", 8)]
        self.intake().run()
        got = {cid: (c.kind, c.priority, c.stage) for cid, c in self.cards().items()}
        self.assertEqual(got, {
            "esc-8000": ("escalation", "P2", "new"), "inc-2000": ("incident", "P2", "new"),
            "priv-90000": ("security", "P0", "new"), "priv-90001": ("security", "P0", "new"),
            "priv-90002": ("fix", "P2", "new"), "ch-5": ("fix", "P2", "new"), "ch-6": ("feature", "P2", "new"),
            "priv-90003": ("crash", "P1", "new"), "priv-90004": ("crash", "P1", "new"), "ch-9": ("crash", "P1", "new"),
            "priv-90005": ("security", "P0", "new"), "priv-90006": ("fix", "P2", "new"), "ch-10": ("fix", "P2", "new"),
            # A review requested from the user is theirs to do: "to-review", not the triage column (user, 2026-12-15).
            "rev-7": ("review", "P1", "to-review"), "rev-priv-8": ("review", "P1", "to-review")})
        c = self.cards()["rev-7"]
        self.assertEqual((c.source, c.updated_by), (f"{GH}/app/pull/7", "refresher"))
        self.assertIn("review", c.body)

    def test_security_tag_dropped_from_card_title(self):
        self.issues = [issue("app-private", 1, title="[SECURITY] Pre-auth gRPC OOM"),
                       issue("app-private", 2, title="[security]   Lower case tag"),
                       issue("app-private", 3, title="[SECURITY]"),
                       issue("app-private", 4, title="Fix SQL SECURITY DEFINER views", labels=["security"]),
                       issue("app", 5, title="[SECURITY] Public repo keeps the tag")]
        self.intake().run()
        got = {cid: (c.kind, c.title) for cid, c in self.cards().items()}
        self.assertEqual(got, {
            "priv-1": ("security", "Pre-auth gRPC OOM"), "priv-2": ("security", "Lower case tag"),
            "priv-3": ("security", "[SECURITY]"), "priv-4": ("security", "Fix SQL SECURITY DEFINER views"),
            "ch-5": ("fix", "[SECURITY] Public repo keeps the tag")})

    def test_card_id_collision_gets_suffix(self):
        self.store.save(make_card(id="ch-1", source="https://example.com/other"), None)
        self.issues = [issue("app", 1)]
        self.intake().run()
        self.assertEqual(sorted(self.cards()), ["ch-1", "ch-1-2"])
        self.assertEqual(self.cards()["ch-1"].source, "https://example.com/other")   # never overwritten

    def test_gh_failure_is_reported_not_fatal(self):
        self.gh_error = RuntimeError("gh: authentication required")
        self.agent_result = AgentResult(True, [{"url": "https://linear.app/ch/issue/CORE-12/x", "title": "Linear task",
                                                "why": "assigned to you"}])
        it = self.intake()
        result = it.run()
        self.assertTrue(any("authentication" in e for e in result["errors"]))
        self.assertEqual(sorted(self.cards()), ["core-12"])
        self.gh_error = None
        self.issues = [issue("app", 1, days_ago=50)]
        it.run()                                  # GitHub failed on the first run: the cutoff still applies
        self.assertNotIn("ch-1", self.cards())

    def test_agent_failure_keeps_github_items(self):
        self.issues = [issue("app", 1)]
        self.agent_result = AgentResult(False, [], "failed: timeout")
        result = self.intake().run()
        self.assertEqual(sorted(self.cards()), ["ch-1"])
        self.assertTrue(any("timeout" in e for e in result["errors"]))

    def test_slack_item_card(self):
        self.agent_result = AgentResult(True, [{"url": "https://example.slack.com/archives/C1/p2",
                                                "title": "Please look at the merge stall", "why": "DM from a colleague"}])
        self.intake().run()
        (cid, card), = self.cards().items()
        self.assertEqual((cid, card.kind, card.priority), ("please-look-at-the-merge-stall", "fix", "P2"))
        self.assertIn("Slack", card.body)

    def test_bad_item_does_not_abort_and_run_is_recorded(self):
        self.issues = [issue("app", 1, title=""), issue("app", 2, title="Line one\nline two\x00")]
        it = self.intake()
        result = it.run()
        self.assertEqual(sorted(self.cards()), ["ch-2"])
        self.assertEqual(self.cards()["ch-2"].title, "Line one line two")
        self.assertTrue(any("ch-1" in e or "title" in e for e in result["errors"]))
        self.assertFalse(it.due())                       # recorded: no re-run on the next tick

    def test_unexpected_failure_still_records_the_run(self):
        it = self.intake()
        def broken_save(card, expected):
            raise OSError("disk full")
        self.store.save = broken_save
        self.issues = [issue("app", 1)]
        with self.assertRaises(OSError):
            it.run()
        self.assertFalse(it.due())                       # a crash must not make it run again every 15 s

    def test_archived_card_url_and_id_respected(self):
        from dataclasses import replace
        for cid, url in (("ch-2", "https://example.com/by-hand"), ("old", f"{GH}/app/issues/1")):
            self.store.save(make_card(id=cid, source=url, stage="done"), None)
            card, mtime = self.store.load(cid)
            self.store.archive(replace(card, archived="2026-12-14", outcome="done"), mtime)
        self.issues = [issue("app", 1), issue("app", 2), issue("app", 3)]
        result = self.intake().run()
        self.assertEqual(sorted(self.cards()), ["ch-2-2", "ch-3"])      # 1 is on an archived card; 2's id is taken
        self.assertEqual(result["errors"], [])

    def test_one_intake_at_a_time_and_fresh_state(self):
        import fcntl
        self.issues = [issue("app", 1)]
        stale = self.intake()                              # e.g. the server's instance, loaded earlier
        self.intake().run()                                # e.g. 'board intake --now' creates ch-1
        (self.paths.cards_dir / "ch-1.md").unlink()        # the user deletes it
        stale.run()
        self.assertEqual(self.cards(), {})                 # the stale instance does not bring it back
        with open(self.paths.cache_dir / "intake.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.issues = [issue("app", 9)]
            result = self.intake().run()
            fcntl.flock(lock, fcntl.LOCK_UN)
        self.assertIn("another intake is running", result.get("skipped", ""))
        self.assertEqual(self.cards(), {})

    def test_agent_drops_and_unreadable_sources_reported(self):
        self.agent_result = AgentResult(True, [], "2 items dropped; unreadable: Slack (sign-in expired)")
        result = self.intake().run()
        self.assertTrue(any("sign-in expired" in e for e in result["errors"]))

    def test_gh_error_text_reaches_the_status(self):
        import subprocess
        self.gh_error = subprocess.CalledProcessError(4, ["gh"], output="", stderr="gh: To get started, run gh auth login")
        result = self.intake().run()
        self.assertTrue(any("gh auth login" in e for e in result["errors"]))

    def test_repo_slug_is_a_valid_card_id(self):
        self.issues = [issue(".github", 5)]
        self.intake().run()
        self.assertEqual(sorted(self.cards()), ["github-5"])

    def test_each_run_goes_to_the_activity_log(self):
        from kanban import activity
        self.issues = [issue("app", 1), issue("app", 2)]
        self.agent_result = AgentResult(True, [], "", 0.05)
        self.intake().run()
        self.gh_error = RuntimeError("gh: not logged in")
        self.intake().run()
        got = activity.recent(self.paths)
        self.assertEqual([(e["what"], e["card"], e["result"]) for e in got],
                         [("intake", None, "errors"), ("intake", None, "ok")])
        self.assertEqual(got[1]["detail"], "2 new: ch-1, ch-2")
        self.assertEqual(got[1]["cost"], 0.05)
        self.assertIn("gh: not logged in", got[0]["detail"])

    def test_daily_due_and_request(self):
        it = self.intake()
        self.assertTrue(it.due())                                 # never ran
        it.run()
        self.assertFalse(it.due())
        self.now = datetime(2026, 12, 15, 8, 29, tzinfo=CET)
        self.assertFalse(it.due())
        self.now = datetime(2026, 12, 15, 8, 31, tzinfo=CET)
        self.assertTrue(it.due())
        it.run()
        self.assertFalse(it.due())
        __import__("kanban.app", fromlist=["App"]).App(self.paths).act("intake", {})
        self.assertTrue(it.due())
        it.run()
        self.assertFalse(it.due())


if __name__ == "__main__":
    unittest.main()
