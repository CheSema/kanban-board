import shlex
import unittest

from kanban.launcher import IT2, Launcher
from kanban.live import LiveRecord
from kanban.sessions import SessionInfo
from tests.helpers import make_card

SID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
INFO = SessionInfo(id=SID, cwd="/Users/me/work/my dir", title="T", last_activity=0.0, pr_urls=frozenset(), path=None)
LIVE = LiveRecord(session_id=SID, cwd="/x", iterm_session_id="w0t1p0:ABC-DEF", pid=100, started="")


class LauncherTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.launcher = Launcher(run=self.calls.append, find_claude=lambda: "/opt/x/claude",
                                 list_windows=lambda: [{"id": "w1", "tabs": 1}, {"id": "w2", "tabs": 3}])

    def test_open_live_session_focuses_not_resumes(self):
        self.assertEqual(self.launcher.open_session(SID, INFO, LIVE, True), "focused")
        self.assertEqual(self.calls, [[IT2, "session", "focus", "ABC-DEF"]])
        self.assertNotIn("--resume", " ".join(self.calls[0]))

    def test_open_live_session_without_tab_refuses(self):
        with self.assertRaises(ValueError):
            self.launcher.open_session(SID, INFO, None, True)
        self.assertEqual(self.calls, [])

    def test_open_closed_session_resumes_in_its_cwd(self):
        self.assertEqual(self.launcher.open_session(SID, INFO, None, False), "resumed")
        argv = self.calls[0]
        self.assertEqual(argv[:6], [IT2, "tab", "new", "--window", "w2", "--command"])
        self.assertEqual(shlex.split(argv[6]), ["/bin/zsh", "-ilc", f"cd '/Users/me/work/my dir' && exec /opt/x/claude --resume {SID}"])

    def test_missing_claude_raises_before_running(self):
        launcher = Launcher(run=self.calls.append, find_claude=lambda: None)
        with self.assertRaises(ValueError):
            launcher.open_session(SID, INFO, None, False)
        with self.assertRaises(ValueError):
            launcher.new_session(make_card(), SID)
        self.assertEqual(self.calls, [])

    def test_non_uuid_session_rejected(self):
        with self.assertRaises(ValueError):
            self.launcher.open_session("x; rm -rf ~", INFO, None, False)
        self.assertEqual(self.calls, [])

    def test_no_iterm_window_opens_a_new_window(self):
        launcher = Launcher(run=self.calls.append, find_claude=lambda: "/c", list_windows=lambda: [])
        launcher.open_session(SID, INFO, None, False)
        self.assertEqual(self.calls[0][:4], [IT2, "window", "new", "--command"])

    def test_run_checked_reports_the_tool_message(self):
        from kanban.launcher import run_checked
        with self.assertRaises(ValueError) as ctx:
            run_checked(["/bin/sh", "-c", "echo 'Error: No current window' >&2; exit 3"])
        self.assertIn("No current window", str(ctx.exception))

    def test_open_expired_session_raises(self):
        with self.assertRaises(ValueError):
            self.launcher.open_session(SID, None, None, False)

    def test_new_session_argv_quotes_title(self):
        card = make_card(id="c1", title="Bob's \"fix\" — Настройка", dir="/w")
        self.launcher.new_session(card, SID)
        inner = shlex.split(shlex.split(self.calls[0][6])[2])
        self.assertEqual(inner[:3], ["cd", "/w", "&&"])
        # The card brief comes from the board hook at SessionStart (the one source for every start).
        self.assertEqual(inner[3:], ["exec", "/opt/x/claude", "--session-id", SID, "-n", "c1: " + card.title])


if __name__ == "__main__":
    unittest.main()


class LaunchClaimTest(unittest.TestCase):
    def test_second_open_while_starting_is_refused(self):
        import json
        from datetime import datetime, timedelta, timezone
        from kanban.app import App
        from tests.helpers import temp_paths
        paths = temp_paths(self)
        proj = paths.projects_dir / "-w"
        proj.mkdir(parents=True)
        (proj / f"{SID}.jsonl").write_text(json.dumps({"type": "user", "cwd": "/w"}) + "\n")
        calls = []
        now = [datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)]
        app = App(paths, launcher=Launcher(run=calls.append, find_claude=lambda: "/c", list_windows=lambda: []),
                  run_gh=lambda a: "{}",
                  clock=lambda: now[0])
        self.assertEqual(app.act("open", {"session_id": SID})["result"], "resumed")
        with self.assertRaises(ValueError) as ctx:
            app.act("open", {"session_id": SID})
        self.assertIn("starting", str(ctx.exception))
        self.assertEqual(len(calls), 1)
        now[0] += timedelta(seconds=31)          # the claim expires
        app.act("open", {"session_id": SID})
        self.assertEqual(len(calls), 2)
