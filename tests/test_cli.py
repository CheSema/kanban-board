import io
import json
import os
import unittest
import uuid
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from kanban import cli
from kanban.app import App
from tests.helpers import temp_paths


# A summary in the shape that a background run must use.
RUN_SUMMARY = "What: Retries hide a lost connection.\nOpen: The fix has no test yet.\nNext: Write the test for the retry fix"

class FakeLauncher:
    def __init__(self):
        self.started = []
        self.opened = []

    def new_session(self, card, empty=False):
        self.started.append((card.id, "empty") if empty else card.id)

    def open_session(self, session_id, info, live, is_live, listed=None, tab=""):
        self.opened.append(session_id)
        return "resumed"


class CliTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.launcher = FakeLauncher()
        self.app = App(self.paths, launcher=self.launcher, run_gh=lambda a: "{}")

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(list(argv), app=self.app)
        return code, out.getvalue(), err.getvalue()

    def card(self, card_id):
        return self.app.store.load(card_id)[0]

    def test_new_then_list(self):
        self.assertEqual(self.run_cli("new", "Fix S3 retries", "--kind", "fix", "--priority", "P0",
                                      "--link", "https://github.com/example-org/app/pull/1")[0], 0)
        code, out, _ = self.run_cli("list")
        self.assertEqual(out, "backlog\tP0\tfix-s3-retries\tFix S3 retries\n")
        self.run_cli("new", "Review X", "--kind", "review", "--priority", "P2", "--id", "rev-x")
        self.assertEqual(self.card("rev-x").stage, "to-review")

    def test_new_defaults_to_p2(self):
        self.assertEqual(self.run_cli("new", "Plain task", "--kind", "fix", "--id", "plain")[0], 0)
        self.assertEqual(self.card("plain").priority, "P2")

    def test_move_blocked_requires_blocked_by_exit_1(self):
        self.run_cli("new", "T", "--kind", "fix", "--priority", "P1", "--id", "t")
        code, _, err = self.run_cli("move", "t", "blocked")
        self.assertEqual(code, 1)
        self.assertIn("board: ", err)
        self.assertEqual(self.run_cli("move", "t", "blocked", "--blocked-by", "waits for #2")[0], 0)
        self.assertEqual(self.run_cli("resume", "t")[0], 0)
        self.assertEqual(self.card("t").stage, "backlog")

    def test_wait_and_unwait(self):
        self.run_cli("new", "T", "--kind", "fix", "--priority", "P1", "--id", "t")
        self.run_cli("wait", "t", "CI on #1")
        self.assertEqual(self.card("t").waiting_for, "CI on #1")
        self.run_cli("unwait", "t")
        self.assertIsNone(self.card("t").waiting_for)

    def test_link_role_retire_restore(self):
        sid = str(uuid.uuid4())
        self.run_cli("new", "T", "--kind", "fix", "--priority", "P1", "--id", "t")
        self.assertEqual(self.run_cli("link", "t", sid)[0], 0)
        self.run_cli("role", "t", sid, "бэкпорт 26.6")
        self.run_cli("retire", "t", sid)
        s = self.card("t").sessions[0]
        self.assertEqual((s.role, s.current), ("бэкпорт 26.6", False))
        self.run_cli("restore", "t", sid)
        self.assertTrue(self.card("t").sessions[0].current)
        self.run_cli("unlink", "t", sid)
        self.assertEqual(self.card("t").sessions, [])

    def test_start_opens_a_tab_for_the_card_and_links_nothing_itself(self):
        self.run_cli("new", "T", "--kind", "fix", "--priority", "P1", "--id", "t")
        self.assertEqual(self.run_cli("start", "t")[0], 0)
        self.assertEqual(self.launcher.started, ["t"])
        self.assertEqual(self.card("t").sessions, [])   # the tab links the session: only it knows the id
        self.assertEqual(self.run_cli("start", "t", "--empty")[0], 1)          # at once: refused, as a double click is
        self.run_cli("new", "U", "--kind", "fix", "--id", "u")
        self.assertEqual(self.run_cli("start", "u", "--empty")[0], 0)
        self.assertEqual(self.launcher.started, ["t", ("u", "empty")])

    def test_start_failure_is_reported(self):
        def boom(card, empty=False):
            raise ValueError("it2: no window")
        self.launcher.new_session = boom
        self.run_cli("new", "T", "--kind", "fix", "--priority", "P1", "--id", "t")
        code, _, err = self.run_cli("start", "t")
        self.assertEqual(code, 1)
        self.assertIn("no window", err)
        self.assertEqual(self.card("t").sessions, [])

    def test_detached_takes_this_tab_off_the_record(self):
        from kanban.background import Tabs
        from kanban.paths import Paths
        sid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        Tabs(self.paths).set(sid, "TAB-1")
        with mock.patch.object(Paths, "default", return_value=self.paths):
            with mock.patch.dict(os.environ, {"ITERM_SESSION_ID": "w0t1p0:OTHER"}):
                self.assertEqual(self.run_cli("detached")[0], 0)
            self.assertEqual(Tabs(self.paths).get(sid), "TAB-1")          # another tab: its record stays
            with mock.patch.dict(os.environ, {"ITERM_SESSION_ID": "w0t1p0:TAB-1"}):
                self.assertEqual(self.run_cli("detached")[0], 0)
            self.assertEqual(Tabs(self.paths).get(sid), "")
            with mock.patch.dict(os.environ, {}, clear=True):               # not in iTerm2: nothing to do
                self.assertEqual(self.run_cli("detached")[0], 0)

    def test_attach_that_fails_says_why_in_the_tab_and_in_the_log(self):
        from kanban import attach
        from kanban.paths import Paths
        with mock.patch.object(Paths, "default", return_value=self.paths), \
                mock.patch.object(attach, "attach", side_effect=ValueError("claude not found")), \
                mock.patch("sys.stdin.isatty", return_value=False):
            code, _, err = self.run_cli("attach", "--card", "t")
        self.assertEqual(code, 1)
        self.assertIn("claude not found", err)
        self.assertIn("attach t: claude not found", self.paths.hook_log.read_text())

    def test_close_needs_one_session_or_all(self):
        self.assertEqual(self.run_cli("close")[0], 1)
        self.assertEqual(self.run_cli("close", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", "--all")[0], 1)
        self.assertEqual(self.run_cli("close", "--all", "--no-tab")[0], 1)

    def test_summary_and_source_commands(self):
        self.run_cli("new", "T", "--kind", "fix", "--id", "t")
        self.assertEqual(self.run_cli("source", "t", "https://github.com/example-org/app/issues/1")[0], 0)
        self.assertEqual(self.run_cli("summary", "t", "Line 1\nLine 2")[0], 0)
        c = self.card("t")
        self.assertEqual((c.source, c.summary, c.summary_by, c.updated_by),
                         ("https://github.com/example-org/app/issues/1", "Line 1\nLine 2", "session", "session"))
        with mock.patch.dict(os.environ, {"KANBAN_REFRESH": "1", "KANBAN_REFRESH_START": "2000-01-01T00:00:00Z", "KANBAN_REFRESH_CARD": "t"}):
            self.assertEqual(self.run_cli("summary", "t", RUN_SUMMARY)[0], 1)   # card changed by a session after start
        with mock.patch.dict(os.environ, {"KANBAN_REFRESH": "1", "KANBAN_REFRESH_START": "2099-01-01T00:00:00Z",
                                          "KANBAN_REFRESH_CARD": "t"}):
            code, _, err = self.run_cli("summary", "t", "The PR is open at head cb421527 and CI fails. Next: fix it")
            self.assertEqual(code, 1)                                    # a run must keep the shape; it gets the reason
            self.assertIn("own line", err)
            self.assertEqual(self.card("t").summary, "Line 1\nLine 2")
            self.assertEqual(self.run_cli("summary", "t", RUN_SUMMARY)[0], 0)
        c = self.card("t")
        self.assertEqual((c.summary_by, c.updated_by), ("refresher", "refresher"))
        self.assertEqual(c.summary, "What: Retries hide a lost connection.\nOpen: The fix has no test yet.")
        self.assertTrue(c.body.startswith("Write the test for the retry fix"))   # the Next line is the next step
        self.run_cli("source", "t", "-")
        self.assertIsNone(self.card("t").source)

    def test_refresh_run_is_pinned_to_its_card_and_fields(self):
        self.run_cli("new", "T", "--kind", "fix", "--id", "t")
        self.run_cli("new", "Other", "--kind", "fix", "--id", "other")
        env = {"KANBAN_REFRESH": "1", "KANBAN_REFRESH_START": "2099-01-01T00:00:00Z", "KANBAN_REFRESH_CARD": "t"}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(self.run_cli("summary", "other", "injected")[0], 1)
            self.assertEqual(self.run_cli("show", "other")[0], 1)
            self.assertEqual(self.run_cli("set", "t", "--dir", "/tmp/evil")[0], 1)
            self.assertEqual(self.run_cli("set", "t", "--title", "x")[0], 1)
            self.assertEqual(self.run_cli("start", "t")[0], 1)
            self.assertEqual(self.run_cli("set", "t", "--body", "Next: CI", "--link", "https://github.com/a/b/pull/1")[0], 0)
            self.assertEqual(self.run_cli("summary", "t", RUN_SUMMARY)[0], 0)
        with mock.patch.dict(os.environ, {"KANBAN_REFRESH": "1", "KANBAN_REFRESH_START": "2099-01-01T00:00:00Z"}):
            self.assertEqual(self.run_cli("summary", "t", "no card pin")[0], 1)   # a refresh run must name its card
        self.assertIsNone(self.card("other").summary)
        self.assertEqual(self.card("t").dir, "/work/app")

    def test_read_only_links_of_the_card_with_fixed_flags(self):
        calls = []
        self.app.gh = lambda args: calls.append(args) or "OUT"
        pr = "https://github.com/example-org/app/pull/1"
        issue = "https://github.com/example-org/app/issues/2"
        self.run_cli("new", "T", "--kind", "fix", "--id", "t", "--link", pr)
        self.run_cli("source", "t", issue)
        self.assertEqual(self.run_cli("read", "t", pr), (0, "OUT\n", ""))
        self.run_cli("read", "t", pr, "checks")
        self.run_cli("read", "t", pr, "diff")
        self.run_cli("read", "t", issue)
        self.run_cli("read", "t", "https://github.com/example-org/app/actions/runs/99/job/7", "run")
        self.assertEqual(calls, [["pr", "view", pr, "--comments"], ["pr", "checks", pr], ["pr", "diff", pr],
                                 ["issue", "view", issue, "--comments"],
                                 ["run", "view", "99", "--repo", "example-org/app"]])
        for bad in ("https://github.com/example-org/app/pull/3",          # not on the card
                    "https://evil.example/example-org/app/pull/1",        # not github.com
                    "https://github.com/Other/repo/actions/runs/5"):            # run of a repo not on the card
            what = ["run"] if "/runs/" in bad else []
            code, _, err = self.run_cli("read", "t", bad, *what)
            self.assertEqual(code, 1, bad)
        self.assertEqual(len(calls), 5)

    def test_read_checks_while_pending_or_failed_prints_the_table(self):
        import subprocess
        pr = "https://github.com/example-org/app/pull/1"
        self.run_cli("new", "T", "--kind", "fix", "--id", "t", "--link", pr)
        for code in (8, 1):                                   # gh: 8 = checks pending, 1 = some failed
            def gh(args, code=code):
                raise subprocess.CalledProcessError(code, ["gh", *args], output="build  pending\n", stderr="")
            self.app.gh = gh
            self.assertEqual(self.run_cli("read", "t", pr, "checks"), (0, "build  pending\n", ""))

    def test_refresh_run_may_not_defer(self):
        self.run_cli("new", "T", "--kind", "fix", "--id", "t")
        env = {"KANBAN_REFRESH": "1", "KANBAN_REFRESH_START": "2099-01-01T00:00:00Z", "KANBAN_REFRESH_CARD": "t"}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(self.run_cli("move", "t", "deferred")[0], 1)
            self.assertEqual(self.run_cli("move", "t", "code")[0], 0)

    def test_summary_length_is_capped(self):
        self.run_cli("new", "T", "--kind", "fix", "--id", "t")
        self.assertEqual(self.run_cli("summary", "t", "x" * 2001)[0], 1)
        self.assertEqual(self.run_cli("summary", "t", "x" * 2000)[0], 0)

    def test_refresh_run_reads_only_links_from_the_start_of_the_run(self):
        calls = []
        self.app.gh = lambda args: calls.append(args) or "OUT"
        pr1 = "https://github.com/example-org/app/pull/1"
        pr2 = "https://github.com/Attacker/Repo/pull/2"
        self.run_cli("new", "T", "--kind", "fix", "--id", "t", "--link", pr1, "--link", pr2)  # pr2 "added during the run"
        env = {"KANBAN_REFRESH": "1", "KANBAN_REFRESH_START": "2099-01-01T00:00:00Z", "KANBAN_REFRESH_CARD": "t",
               "KANBAN_REFRESH_LINKS": json.dumps([pr1])}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(self.run_cli("read", "t", pr1)[0], 0)
            self.assertEqual(self.run_cli("read", "t", pr2)[0], 1)
            self.assertEqual(self.run_cli("read", "t", "https://github.com/attacker/repo/actions/runs/5", "run")[0], 1)
            self.assertEqual(self.run_cli("read", "t", "https://github.com/EXAMPLE-ORG/APP/actions/runs/5", "run")[0], 0)
        self.assertEqual(len(calls), 2)

    def test_ci_command_records_failing_heads(self):
        from kanban.prstatus import PRStatus
        pr = "https://github.com/example-org/app/pull/1"
        self.run_cli("new", "T", "--kind", "fix", "--id", "t", "--link", pr)
        self.assertEqual(self.run_cli("ci", "t", "related", "x")[0], 1)          # no failing checks known
        self.app.prs._entries[pr] = PRStatus(url=pr, state="OPEN", review="", checks="fail", fetched=0.0, head="abc",
                                             checks_failed=2)
        self.assertEqual(self.run_cli("ci", "t", "unrelated", "05315 flaky")[0], 0)
        c = self.card("t")
        self.assertEqual((c.ci_verdict, c.ci_note, c.ci_head), ("unrelated", "05315 flaky", "abc:2"))
        self.assertEqual(self.run_cli("ci", "t", "clear")[0], 0)
        self.assertIsNone(self.card("t").ci_verdict)

    def test_intake_command_writes_request(self):
        self.assertEqual(self.run_cli("intake")[0], 0)
        self.assertTrue((self.paths.cache_dir / "intake-request").exists())

    def test_show_adds_what_is_left_on_open_prs(self):
        from kanban.prstatus import PRStatus
        pr = "https://github.com/example-org/app/pull/1"
        self.run_cli("new", "T", "--kind", "fix", "--id", "t", "--stage", "pr", "--link", pr)
        self.app.prs._entries[pr] = PRStatus(url=pr, state="OPEN", review="", checks="pass", fetched=0.0, head="h",
                                             bot_threads=2, human_threads=0)
        out = self.run_cli("show", "t")[1]
        self.assertTrue(out.startswith("+++"))                                  # the card file first
        self.assertTrue(out.endswith("\n--- left on open PRs (board's GitHub poll): answer 2 bot threads\n"), out[-200:])

    def test_pr_poll_reads_threads_for_work_cards_only(self):
        calls = []

        def gh(args):
            calls.append(args)
            if args[0] == "api":
                return json.dumps({"data": {"repository": {"pullRequest": {
                    "author": {"login": "me"}, "isInMergeQueue": False, "mergeQueueEntry": None,
                    "reviewThreads": {"nodes": []}, "latestReviews": {"nodes": []}}}}})
            return json.dumps({"state": "OPEN", "reviewDecision": "", "statusCheckRollup": []})
        self.app.prs.run_gh = gh
        work_pr, review_pr = ("https://github.com/example-org/app/pull/1",
                              "https://github.com/example-org/app/pull/2")
        self.run_cli("new", "W", "--kind", "fix", "--id", "w", "--link", work_pr)
        self.run_cli("new", "R", "--kind", "review", "--id", "r", "--stage", "new", "--link", review_pr)
        self.app.refresh_prs()
        self.assertEqual(sorted(a[2] for a in calls if a[0] == "pr"), [work_pr, review_pr])
        self.assertEqual([a[-1] for a in calls if a[0] == "api"], ["number=1"])

    def test_prs_command_and_forced_read(self):
        self.assertIn("requested", self.run_cli("prs")[1])
        self.assertTrue((self.paths.cache_dir / "prs-request").exists())
        self.run_cli("new", "P", "--kind", "fix", "--id", "p", "--stage", "pr",
                     "--link", "https://github.com/example-org/app/pull/1")
        seen = []
        self.app.prs.refresh_stale = lambda urls, now, **kw: seen.append(kw)
        self.app.refresh_prs()
        self.app.refresh_prs(force=True)
        self.assertEqual([kw["force"] for kw in seen], [False, True])
        self.assertNotIn("fast", seen[0])   # PR-loop PRs use the normal 10 minutes (user, 2026-12-15)

    def test_pr_poll_looks_up_the_family_of_every_pr_on_a_work_card(self):
        calls = []

        def gh(args):
            calls.append(args)
            if args[:2] == ["pr", "list"]:
                if "--head" in args and args[args.index("--head") + 1] == "sync/pr/1":
                    return json.dumps([{"number": 50, "url": "https://github.com/example-org/app-private/pull/50",
                                        "state": "MERGED", "headRefName": "sync/pr/1", "statusCheckRollup": []}])
                return "[]"
            return json.dumps({"state": "MERGED", "reviewDecision": "", "statusCheckRollup": []})
        self.app.prs.run_gh = self.app.backports.run_gh = self.app.syncs.run_gh = gh
        pr = lambda n: f"https://github.com/example-org/app/pull/{n}"
        self.run_cli("new", "B", "--kind", "fix", "--id", "b", "--stage", "backports", "--link", pr(1))
        self.run_cli("new", "W", "--kind", "fix", "--id", "w", "--stage", "watch", "--link", pr(2))
        self.run_cli("new", "D", "--kind", "fix", "--id", "d", "--stage", "done", "--link", pr(4))
        self.run_cli("new", "R", "--kind", "review", "--id", "r", "--source", pr(3))    # someone else's PR: no family
        self.app.refresh_prs()
        lists = [a for a in calls if a[:2] == ["pr", "list"]]
        heads = sorted(a[a.index("--head") + 1] for a in lists if "--head" in a)
        self.assertEqual(heads, ["sync/pr/1", "sync/pr/2", "sync/pr/4"])               # the sync PR of each PR
        searches = sorted((a[3], a[a.index("--search") + 1]) for a in lists if "--search" in a)
        self.assertEqual(searches, [("example-org/app", "1 in:title"), ("example-org/app", "2 in:title"),
                                    ("example-org/app", "4 in:title"),
                                    ("example-org/app-private", "50 in:title")])       # and of the sync PR that was found
        calls.clear()
        self.app.refresh_prs()
        self.assertEqual([a for a in calls if a[:2] == ["pr", "list"]], [])            # all answers are fresh
        board = self.app.board()
        card = next(c for row in board["rows"] for col in row["columns"] for c in col["cards"] if c["id"] == "b")
        self.assertEqual(card["families"][0]["sync"]["url"], "https://github.com/example-org/app-private/pull/50")

    def test_families_of_done_cards_are_read_rarely(self):
        from kanban.backports import BackportCache
        from kanban.family import SyncCache
        calls = []

        def gh(args):
            calls.append(args)
            return "[]"
        pr = "https://github.com/example-org/app/pull/4"
        backports, syncs = BackportCache(self.paths, run_gh=gh), SyncCache(self.paths, run_gh=gh)
        for cache in (backports, syncs):
            cache.refresh([pr], now=1000.0, slow={pr})
            cache.refresh([pr], now=1000.0 + 3 * 3600, slow={pr})      # a done card: nothing new for 6 hours
            self.assertEqual(len(calls), 1)
            cache.refresh([pr], now=1000.0 + 3 * 3600)                 # the card is open again: the normal interval
            self.assertEqual(len(calls), 2)
            calls.clear()

    def test_looked_marks_what_the_user_saw_on_a_review(self):
        from kanban.prstatus import PRStatus
        pr = "https://github.com/example-org/app/pull/5"
        self.run_cli("new", "Review 5", "--kind", "review", "--id", "r", "--source", pr, "--stage", "posted")
        self.assertEqual(self.run_cli("looked", "r")[0], 1)                 # the board has not read the PR yet
        self.app.prs._entries[pr] = PRStatus(url=pr, state="OPEN", review="", checks="pass", fetched=0.0, head="H2",
                                             my_review="COMMENTED", my_threads=1, my_answered=1,
                                             my_latest="2026-12-16T10:00:00Z")
        self.assertEqual(self.run_cli("looked", "r")[0], 0)
        self.assertEqual(self.card("r").looked, "H2|2026-12-16T10:00:00Z|1")
        self.run_cli("new", "Work", "--kind", "fix", "--id", "w")
        self.assertEqual(self.run_cli("looked", "w")[0], 1)                 # only a review card

    def test_report_prints_the_weekly_update_and_the_details_on_request(self):
        self.run_cli("new", "Work of the week", "--kind", "feature", "--id", "w", "--stage", "design")
        code, out, _ = self.run_cli("report")
        self.assertEqual((code, out), (0, "Other:\n• Work of the week — design\n"))
        code, out, _ = self.run_cli("report", "--details")
        self.assertTrue(out.startswith("# Work report "))
        self.assertIn("## Work of the week (feature", out)

    def test_pr_changes_of_work_cards_go_to_the_journal(self):
        from kanban import journal
        state = {"state": "OPEN", "review": ""}

        def gh(args):
            if args[0] == "api":
                return json.dumps({"data": {"repository": {"pullRequest": {
                    "author": {"login": "me"}, "isInMergeQueue": False, "mergeQueueEntry": None,
                    "reviewThreads": {"nodes": []}, "latestReviews": {"nodes": []}}}}})
            if args[:2] == ["pr", "list"]:
                return "[]"
            return json.dumps({"state": state["state"], "reviewDecision": state["review"], "statusCheckRollup": []})
        self.app.prs.run_gh = self.app.backports.run_gh = gh
        self.app.prs.ttl = -1                                   # every poll reads again
        mine, theirs = ("https://github.com/example-org/app/pull/1", "https://github.com/example-org/app/pull/2")
        self.run_cli("new", "W", "--kind", "fix", "--id", "w", "--stage", "pr", "--link", mine)
        self.run_cli("new", "R", "--kind", "review", "--id", "r", "--stage", "reviewing", "--link", theirs)
        self.app.refresh_prs()                                  # first sighting: nothing to report
        state.update(review="APPROVED")
        self.app.refresh_prs()
        state.update(state="MERGED")
        self.app.refresh_prs()
        got = [(e["card"], e["by"], e["events"]) for e in journal.read(self.paths) if e["by"] == "github"]
        self.assertEqual(got, [("w", "github", [{"what": "pr", "url": mine, "change": "approved"}]),
                               ("w", "github", [{"what": "pr", "url": mine, "change": "merged"}])])

    def test_report_command_prints_the_period(self):
        from datetime import datetime, timezone
        self.app.clock = lambda: datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        self.run_cli("new", "Fix it", "--kind", "fix", "--id", "t")
        code, out, _ = self.run_cli("report", "--details", "--since", "2026-12-01", "--until", "2026-12-31")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("# Work report 2026-12-01 – 2026-12-31\n"))
        self.assertIn("## Fix it (fix, P2)", out)
        self.assertTrue(self.run_cli("report", "--details")[1].startswith("# Work report 2026-12-14 – 2026-12-16"))   # this week
        self.assertEqual(self.run_cli("report", "--since", "12/01/2026")[0], 1)

    def test_new_card_from_a_source_asks_for_a_refresh_and_opens_an_existing_one(self):
        url = "https://github.com/example-org/app/issues/8"
        self.app.gh = lambda args: json.dumps({"url": url, "title": "Segfault in merge", "labels": [{"name": "crash"}]})
        code, out, _ = self.run_cli("new", "--source", url)
        self.assertEqual((code, out.strip()), (0, "ch-8"))
        c = self.card("ch-8")
        self.assertEqual((c.title, c.kind, c.priority, c.stage, c.source), ("Segfault in merge", "crash", "P1", "backlog", url))
        self.assertTrue((self.paths.cache_dir / "refresh-requests" / "ch-8").exists())     # the summary comes by itself
        code, out, _ = self.run_cli("new", "--source", url)
        self.assertEqual((code, out.strip()), (0, "ch-8 (already on the board)"))
        self.assertEqual(self.run_cli("new", "Just a title")[0], 0)                          # no source: kind fix
        self.assertEqual(self.run_cli("new")[0], 1)

    def test_refresh_run_may_set_only_a_placeholder_title(self):
        from kanban.newcard import PLACEHOLDER_TITLE
        self.run_cli("new", PLACEHOLDER_TITLE, "--id", "s")
        self.run_cli("new", "A real title", "--id", "r")
        results = {}
        for card in ("s", "r"):
            env = {"KANBAN_REFRESH": "1", "KANBAN_REFRESH_START": "2099-01-01T00:00:00Z", "KANBAN_REFRESH_CARD": card}
            with mock.patch.dict(os.environ, env):
                results[card] = self.run_cli("set", card, "--title", "Ask about the S3 limits")[0]
        self.assertEqual(results, {"s": 0, "r": 1})
        self.assertEqual((self.card("s").title, self.card("r").title), ("Ask about the S3 limits", "A real title"))

    def test_pr_poll_reads_the_merge_queue_for_posted_reviews(self):
        calls = []

        def gh(args):
            calls.append(args)
            if args[0] == "api":
                return json.dumps({"data": {"repository": {"pullRequest": {
                    "author": {"login": "dev"}, "isInMergeQueue": True, "mergeQueueEntry": {"position": 1},
                    "reviewThreads": {"nodes": []}, "latestReviews": {"nodes": []}}}}})
            return json.dumps({"state": "OPEN", "reviewDecision": "APPROVED", "statusCheckRollup": []})
        self.app.prs.run_gh = self.app.backports.run_gh = gh
        posted, fresh = ("https://github.com/example-org/app/pull/1", "https://github.com/example-org/app/pull/2")
        self.run_cli("new", "R", "--kind", "review", "--id", "r", "--stage", "posted")
        self.run_cli("source", "r", posted)
        self.run_cli("new", "N", "--kind", "review", "--id", "n", "--stage", "new")
        self.run_cli("source", "n", fresh)
        calls.clear()
        self.app.refresh_prs()
        self.assertEqual([a[-1] for a in calls if a[0] == "api"], ["number=1"])       # not for untriaged reviews
        self.assertTrue(self.app.prs.cached(posted).in_queue)

    def test_activity_lists_recent_runs(self):
        from kanban import activity
        self.assertIn("no runs yet", self.run_cli("activity")[1])
        activity.record(self.paths, {"time": "2026-12-14T08:00:00Z", "what": "refresh", "card": "t", "result": "ok",
                                     "detail": "updated: summary", "cost": 0.123, "reason": "scheduled pass"})
        activity.record(self.paths, {"time": "2026-12-14T09:00:00Z", "what": "intake", "card": None, "result": "ok",
                                     "detail": "1 new: ch-1", "cost": 0.05, "reason": ""})
        code, out, _ = self.run_cli("activity")
        lines = out.splitlines()
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 2)
        self.assertIn("intake", lines[0])
        self.assertIn("1 new: ch-1", lines[0])
        self.assertIn("refresh t", lines[1])
        self.assertIn("$0.12", lines[1])
        self.assertIn("scheduled pass", lines[1])

    def test_fit_command_also_in_a_refresh_run(self):
        self.run_cli("new", "R", "--kind", "review", "--id", "r")
        self.assertEqual(self.run_cli("fit", "r", "must", "review requested from you")[0], 0)
        c = self.card("r")
        self.assertEqual((c.fit, c.fit_why), ("must", "review requested from you"))
        self.run_cli("fit", "r", "clear")
        self.assertIsNone(self.card("r").fit)
        env = {"KANBAN_REFRESH": "1", "KANBAN_REFRESH_START": "2099-01-01T00:00:00Z", "KANBAN_REFRESH_CARD": "r"}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(self.run_cli("fit", "r", "best", "core of MergeTree")[0], 0)
        self.assertEqual(self.card("r").fit, "best")

    def test_read_changed_files_of_a_pr(self):
        calls = []
        self.app.gh = lambda args: calls.append(args) or "src/a.cpp"
        pr = "https://github.com/example-org/app/pull/1"
        self.run_cli("new", "R", "--kind", "review", "--id", "r", "--link", pr)
        self.assertEqual(self.run_cli("read", "r", pr, "files"), (0, "src/a.cpp\n", ""))
        self.assertEqual(calls, [["pr", "diff", pr, "--name-only"]])

    def test_refresh_run_does_not_move_taken_cards(self):
        # "taken" = a suggested review someone else did: only the user decides that it is theirs after all.
        self.run_cli("new", "R", "--kind", "review", "--id", "r", "--stage", "taken")
        self.run_cli("new", "Q", "--kind", "review", "--id", "q", "--stage", "reviewing")
        for card, stage in (("r", "done"), ("q", "taken")):
            env = {"KANBAN_REFRESH": "1", "KANBAN_REFRESH_START": "2099-01-01T00:00:00Z", "KANBAN_REFRESH_CARD": card}
            with mock.patch.dict(os.environ, env):
                self.assertEqual(self.run_cli("move", card, stage)[0], 1, (card, stage))
        self.assertEqual((self.card("r").stage, self.card("q").stage), ("taken", "reviewing"))

    def test_refresh_run_does_not_resume_into_user_stages_or_out_of_deferred(self):
        self.run_cli("new", "N", "--kind", "fix", "--id", "n", "--stage", "new")
        self.run_cli("new", "R", "--kind", "review", "--id", "r", "--stage", "taken")
        self.run_cli("new", "D", "--kind", "fix", "--id", "d", "--stage", "code")
        self.run_cli("new", "C", "--kind", "fix", "--id", "c", "--stage", "code")
        for card in ("n", "r", "c"):
            self.assertEqual(self.run_cli("move", card, "blocked", "--blocked-by", "x")[0], 0)
        self.assertEqual(self.run_cli("move", "d", "deferred")[0], 0)
        results = {}
        for card in ("n", "r", "d", "c"):
            env = {"KANBAN_REFRESH": "1", "KANBAN_REFRESH_START": "2099-01-01T00:00:00Z", "KANBAN_REFRESH_CARD": card}
            with mock.patch.dict(os.environ, env):
                results[card] = (self.run_cli("resume", card)[0], self.card(card).stage)
        self.assertEqual(results, {"n": (1, "blocked"), "r": (1, "blocked"), "d": (1, "deferred"), "c": (0, "code")})
        # A blocked card is still "in" the stage it returns to: no way out of new or taken through blocked.
        self.run_cli("move", "c", "blocked", "--blocked-by", "x")
        moves = {}
        for card, stage in (("n", "code"), ("r", "reviewing"), ("c", "pr")):
            env = {"KANBAN_REFRESH": "1", "KANBAN_REFRESH_START": "2099-01-01T00:00:00Z", "KANBAN_REFRESH_CARD": card}
            with mock.patch.dict(os.environ, env):
                moves[card] = (self.run_cli("move", card, stage)[0], self.card(card).stage)
        self.assertEqual(moves, {"n": (1, "blocked"), "r": (1, "blocked"), "c": (0, "pr")})

    def test_refresh_run_does_not_move_new_cards(self):
        self.run_cli("new", "T", "--kind", "fix", "--id", "t", "--stage", "new")
        self.run_cli("new", "U", "--kind", "fix", "--id", "u")
        for card, stage in (("t", "backlog"), ("u", "new")):
            env = {"KANBAN_REFRESH": "1", "KANBAN_REFRESH_START": "2099-01-01T00:00:00Z", "KANBAN_REFRESH_CARD": card}
            with mock.patch.dict(os.environ, env):
                self.assertEqual(self.run_cli("move", card, stage)[0], 1, (card, stage))

    def test_refresh_writes_request_file(self):
        self.run_cli("new", "T", "--kind", "fix", "--id", "t")
        self.assertEqual(self.run_cli("refresh", "t")[0], 0)
        self.assertEqual(self.run_cli("refresh", "--all")[0], 0)
        names = sorted(p.name for p in (self.paths.cache_dir / "refresh-requests").iterdir())
        self.assertEqual(names, ["_all", "t"])
        self.assertEqual(self.run_cli("refresh", "nope")[0], 1)

    def test_show_prints_card_file(self):
        self.run_cli("new", "Настройка", "--kind", "fix", "--priority", "P1", "--id", "t")
        code, out, _ = self.run_cli("show", "t")
        self.assertEqual(out, (self.paths.cards_dir / "t.md").read_text(encoding="utf-8"))

    def test_set_fields(self):
        self.run_cli("new", "T", "--kind", "fix", "--priority", "P1", "--id", "t")
        self.run_cli("set", "t", "--title", "New", "--deadline", "2027-01-14", "--link", "https://a", "--link", "https://b")
        c = self.card("t")
        self.assertEqual((c.title, c.deadline, c.links), ("New", "2027-01-14", ["https://a", "https://b"]))

    def test_unknown_card_exit_1_message(self):
        code, _, err = self.run_cli("move", "nope", "code")
        self.assertEqual(code, 1)
        self.assertIn("no card 'nope'", err)


if __name__ == "__main__":
    unittest.main()
