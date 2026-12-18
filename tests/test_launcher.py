import shlex
import unittest

from kanban.background import Listed
from kanban.launcher import BOARD, IT2, Launcher
from kanban.live import LiveRecord
from kanban.sessions import SessionInfo
from tests.helpers import make_card

SID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
INFO = SessionInfo(id=SID, cwd="/Users/me/work/my dir", title="T", last_activity=0.0, pr_urls=frozenset(), path=None)
LIVE = LiveRecord(session_id=SID, cwd="/x", iterm_session_id="w0t1p0:ABC-DEF", pid=100, started="")
IN_BACKGROUND = Listed(session_id=SID, background=True, short="aaaaaaaa", state="idle")
IN_A_TAB = Listed(session_id=SID, background=False, short="", state="idle")


def inner(argv: list) -> list:
    """The words of the shell command that the new tab runs."""
    return shlex.split(shlex.split(argv[-1])[2])


class LauncherTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.tabs = {"TAB-1"}
        self.launcher = Launcher(run=self.calls.append,
                                 list_windows=lambda: [{"id": "w1", "tabs": 1}, {"id": "w2", "tabs": 3}],
                                 tab_exists=lambda tab: tab in self.tabs)

    def test_background_session_with_its_tab_open_is_focused(self):
        self.assertEqual(self.launcher.open_session(SID, INFO, None, True, IN_BACKGROUND, "TAB-1"), "focused")
        self.assertEqual(self.calls, [[IT2, "session", "focus", "TAB-1"]])

    def test_background_session_whose_tab_is_closed_gets_a_new_tab(self):
        self.assertEqual(self.launcher.open_session(SID, INFO, None, True, IN_BACKGROUND, "TAB-GONE"), "attached")
        argv = self.calls[0]
        self.assertEqual(argv[:6], [IT2, "tab", "new", "--window", "w2", "--command"])
        self.assertEqual(inner(argv), ["cd", "/Users/me/work/my dir", "&&", "exec", BOARD, "attach", SID])

    def test_background_session_without_a_tab_gets_a_new_tab(self):
        # It does not run (Claude Code put it to sleep): no live record, no tab. Attaching wakes it.
        self.assertEqual(self.launcher.open_session(SID, None, None, False, IN_BACKGROUND, ""), "attached")
        self.assertEqual(inner(self.calls[0]), ["exec", BOARD, "attach", SID])

    def test_session_in_a_plain_tab_is_focused_not_resumed(self):
        self.assertEqual(self.launcher.open_session(SID, INFO, LIVE, True, IN_A_TAB), "focused")
        self.assertEqual(self.calls, [[IT2, "session", "focus", "ABC-DEF"]])

    def test_session_in_a_plain_tab_that_is_unknown_refuses(self):
        with self.assertRaises(ValueError):
            self.launcher.open_session(SID, INFO, None, True)
        self.assertEqual(self.calls, [])

    def test_closed_session_continues_in_the_background_from_its_cwd(self):
        self.assertEqual(self.launcher.open_session(SID, INFO, None, False), "resumed")
        self.assertEqual(inner(self.calls[0]), ["cd", "/Users/me/work/my dir", "&&", "exec", BOARD, "attach", SID])

    def test_non_uuid_session_rejected(self):
        with self.assertRaises(ValueError):
            self.launcher.open_session("x; rm -rf ~", INFO, None, False)
        self.assertEqual(self.calls, [])

    def test_no_iterm_window_opens_a_new_window(self):
        launcher = Launcher(run=self.calls.append, list_windows=lambda: [])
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

    def test_new_session_tab_starts_the_session_for_the_card(self):
        card = make_card(id="c1", title="Bob's \"fix\"", dir="/w/my dir")
        self.launcher.new_session(card)
        # The tab starts the background session and links it; the name and the brief come from the card.
        self.assertEqual(inner(self.calls[0]), ["cd", "/w/my dir", "&&", "exec", BOARD, "attach", "--card", "c1"])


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
        app = App(paths, launcher=Launcher(run=calls.append, list_windows=lambda: []),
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


class SessionListTest(unittest.TestCase):
    """The app reads Claude Code's session list for the states and for the choice between focus and attach."""

    def setUp(self):
        import json
        from datetime import datetime, timezone
        from kanban.app import App
        from kanban.background import Tabs
        from tests.helpers import temp_paths
        self.paths = temp_paths(self)
        proj = self.paths.projects_dir / "-w"
        proj.mkdir(parents=True)
        (proj / f"{SID}.jsonl").write_text(json.dumps({"type": "user", "cwd": "/w"}) + "\n")
        self.calls, self.reads, self.fail = [], [], False
        test = self

        class FakeBackground:
            def listing(self):
                test.reads.append(1)
                if test.fail:
                    raise ValueError("claude not found")
                return {SID: IN_BACKGROUND}
        self.app = App(self.paths, launcher=Launcher(run=self.calls.append, list_windows=lambda: [],
                                                     tab_exists=lambda tab: tab == "TAB-1"),
                       run_gh=lambda a: "{}", clock=lambda: datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc),
                       background=FakeBackground())
        self.tabs = Tabs(self.paths)

    def test_open_attaches_a_new_tab_then_focuses_the_tab_on_record(self):
        self.assertEqual(self.app.act("open", {"session_id": SID})["result"], "attached")
        self.assertEqual(inner(self.calls[0])[-3:], [BOARD, "attach", SID])
        self.tabs.set(SID, "TAB-1")                                   # what the tab does when it attaches
        self.app.registry.release_launch(SID)
        self.assertEqual(self.app.act("open", {"session_id": SID})["result"], "focused")
        self.assertEqual(self.calls[1], [IT2, "session", "focus", "TAB-1"])

    def test_board_reads_the_list_once_in_a_while_and_open_reads_it_fresh(self):
        self.app.board()
        self.app.board()
        self.assertEqual(len(self.reads), 1)
        self.app.act("open", {"session_id": SID})
        self.assertEqual(len(self.reads), 2)

    def test_a_failing_list_is_an_error_on_the_board_not_a_broken_board(self):
        self.fail = True
        board = self.app.board()
        self.assertIn({"card": "", "message": "session states: claude not found"}, board["errors"])

    def test_without_the_list_the_board_has_no_states_and_no_error(self):
        from kanban.app import App
        board = App(self.paths, launcher=self.app.launcher, run_gh=lambda a: "{}").board()
        self.assertEqual(board["errors"], [])
