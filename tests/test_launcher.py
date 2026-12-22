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
        self.assertEqual(inner(argv), ["cd", "/Users/me/work/my dir", "&&", BOARD, "attach", SID + ";", BOARD, "detached"])

    def test_background_session_without_a_tab_gets_a_new_tab(self):
        # It does not run (Claude Code put it to sleep): no live record, no tab. Attaching wakes it.
        self.assertEqual(self.launcher.open_session(SID, None, None, False, IN_BACKGROUND, ""), "attached")
        self.assertEqual(inner(self.calls[0]), [BOARD, "attach", SID + ";", BOARD, "detached"])

    def test_session_in_a_plain_tab_is_focused_not_resumed(self):
        self.assertEqual(self.launcher.open_session(SID, INFO, LIVE, True, IN_A_TAB), "focused")
        self.assertEqual(self.calls, [[IT2, "session", "focus", "ABC-DEF"]])

    def test_session_in_a_plain_tab_that_is_unknown_refuses(self):
        with self.assertRaises(ValueError):
            self.launcher.open_session(SID, INFO, None, True)
        self.assertEqual(self.calls, [])

    def test_closed_session_continues_in_the_background_from_its_cwd(self):
        self.assertEqual(self.launcher.open_session(SID, INFO, None, False), "resumed")
        self.assertEqual(inner(self.calls[0]), ["cd", "/Users/me/work/my dir", "&&", BOARD, "attach", SID + ";", BOARD, "detached"])

    def test_non_uuid_session_rejected(self):
        # Only the canonical form: the id goes into a shell command, and uuid.UUID takes more than that.
        for bad in ("x; rm -rf ~", "{%s}" % SID, SID + "\n", " " + SID, "urn:uuid:" + SID, SID.upper()):
            with self.assertRaises(ValueError):
                self.launcher.open_session(bad, INFO, None, False)
        self.assertEqual(self.calls, [])

    def test_a_tool_that_cannot_run_is_an_error_of_the_action(self):
        from kanban.launcher import run_checked
        with self.assertRaises(ValueError) as ctx:
            run_checked(["/no/such/it2", "tab", "new"])
        self.assertIn("it2", str(ctx.exception))

    def test_tab_exists_says_yes_or_no_and_fails_when_iterm_does_not_answer(self):
        import os
        import subprocess
        import tempfile
        from unittest import mock
        from kanban import launcher
        folder = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, folder, ignore_errors=True)

        def tool(code):
            path = os.path.join(folder, f"it2-{code}")
            with open(path, "w") as f:
                f.write(f"#!/bin/sh\nexit {code}\n")
            os.chmod(path, 0o755)
            return path
        with mock.patch.object(launcher, "IT2", tool(0)):
            self.assertTrue(launcher.iterm_tab_exists("TAB"))
        with mock.patch.object(launcher, "IT2", tool(1)):
            self.assertFalse(launcher.iterm_tab_exists("TAB"))
        # No answer is not "no": "no" would open a second tab on the session.
        with mock.patch.object(launcher, "IT2", "/no/such/it2"), self.assertRaises(ValueError):
            launcher.iterm_tab_exists("TAB")
        with mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired(["it2"], 15)), \
                self.assertRaises(ValueError):
            launcher.iterm_tab_exists("TAB")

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
        self.assertEqual(inner(self.calls[0]), ["cd", "/w/my dir", "&&", BOARD, "attach", "--card", "c1;", BOARD, "detached"])
        self.launcher.new_session(card, empty=True)
        self.assertEqual(inner(self.calls[1])[3:8], [BOARD, "attach", "--card", "c1", "--empty;"])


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
        self.calls, self.reads, self.list_fails = [], [], False
        test = self

        class FakeBackground:
            def listing(self):
                test.reads.append(1)
                test.in_listing()
                if test.list_fails:
                    raise ValueError("claude not found")
                return dict(test.listing)

            def stop(self, session_id):
                if session_id == test.broken:
                    raise ValueError("claude: no such session")
                test.stopped.append(session_id)
                return test.listing[session_id].closable

        def run(argv):
            self.calls.append(argv)
            if argv[:4] == [IT2, "session", "close", "--force"] and argv[-1] in self.stuck_tabs:
                raise ValueError("it2: the tab does not close")
        self.listing, self.stopped, self.broken, self.stuck_tabs = {SID: IN_BACKGROUND}, [], None, set()
        self.in_listing = lambda: None
        self.now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        self.app = App(self.paths, launcher=Launcher(run=run, list_windows=lambda: [],
                                                     tab_exists=lambda tab: tab in ("TAB-1", "TAB-2")),
                       run_gh=lambda a: "{}", clock=lambda: self.now, background=FakeBackground())
        self.tabs = Tabs(self.paths)

    def test_open_attaches_a_new_tab_then_focuses_the_tab_on_record(self):
        self.assertEqual(self.app.act("open", {"session_id": SID})["result"], "attached")
        self.assertEqual(inner(self.calls[0])[-5:-2], [BOARD, "attach", SID + ";"])
        self.tabs.set(SID, "TAB-1")                                   # what the tab does when it attaches
        self.app.registry.release_launch(SID)
        self.assertEqual(self.app.act("open", {"session_id": SID})["result"], "focused")
        self.assertEqual(self.calls[1], [IT2, "session", "focus", "TAB-1"])
        # A focus starts no process, so it holds no claim: the next click works at once.
        self.assertEqual(self.app.act("open", {"session_id": SID})["result"], "focused")

    def test_open_says_why_the_session_list_cannot_be_read(self):
        self.list_fails = True
        with self.assertRaises(ValueError) as ctx:
            self.app.act("open", {"session_id": SID})
        self.assertIn("claude not found", str(ctx.exception))
        self.assertEqual(self.calls, [])
        self.list_fails = False                                             # the failed click holds no claim
        self.assertEqual(self.app.act("open", {"session_id": SID})["result"], "attached")

    def test_board_reads_the_list_once_in_a_while_and_open_reads_it_fresh(self):
        self.app.board()
        self.app.board()
        self.assertEqual(len(self.reads), 1)
        self.app.act("open", {"session_id": SID})
        self.assertEqual(len(self.reads), 2)

    def test_a_failing_list_is_an_error_on_the_board_not_a_broken_board(self):
        self.list_fails = True
        board = self.app.board()
        self.assertIn({"card": "", "message": "session states: claude not found"}, board["errors"])

    def test_without_the_list_the_board_has_no_states_and_no_error(self):
        from kanban.app import App
        board = App(self.paths, launcher=self.app.launcher, run_gh=lambda a: "{}").board()
        self.assertEqual(board["errors"], [])

    def link(self, *session_ids):
        from kanban.model import SessionLink
        from tests.helpers import make_card
        links = [SessionLink(id=sid, title="t", role="r", current=n == 0, linked="") for n, sid in enumerate(session_ids)]
        self.app.store.save(make_card(id="c1", stage="code", sessions=links), None)

    def test_close_stops_one_session_and_the_next_board_reads_the_list_again(self):
        self.link(SID)
        self.app.board()
        self.assertEqual(self.app.act("close", {"session_id": SID}), {"ok": True, "count": 1})
        self.assertEqual(self.stopped, [SID])
        self.app.board()
        self.assertEqual(len(self.reads), 2)
        self.assertEqual(self.calls, [])                              # no tab on record: nothing to close

    def test_close_also_closes_the_tab_that_showed_the_session(self):
        self.link(SID)
        self.tabs.set(SID, "TAB-1")
        self.app.act("close", {"session_id": SID})
        self.assertEqual(self.calls, [[IT2, "session", "close", "--force", "--session", "TAB-1"]])
        self.assertEqual(self.tabs.get(SID), "")

    def test_close_all_stops_the_background_sessions_of_the_cards_only(self):
        old, tab, hand, stopped = (SID.replace("a", ch) for ch in "bcde")
        self.listing = {SID: IN_BACKGROUND,
                        old: Listed(session_id=old, background=True, short="b", state="working"),   # an old session of the card
                        tab: Listed(session_id=tab, background=False, short="", state="idle"),      # in a plain tab
                        hand: Listed(session_id=hand, background=True, short="d", state="waits"),   # no card links it
                        stopped: Listed(session_id=stopped, background=True, short="e", state="stopped")}
        self.link(SID, old, tab, stopped)
        board = self.app.board()
        self.assertEqual(board["background"], {"total": 2, "working": 1})
        session, = [s for r in board["rows"] for c in r["columns"] for card in c["cards"] for s in card["sessions"]]
        self.assertEqual((session["id"], session["closable"], session["state"]), (SID, True, "idle"))
        self.assertEqual(self.app.act("close", {"all": True})["count"], 2)
        self.assertEqual(sorted(self.stopped), sorted([SID, old]))

    def test_close_all_goes_on_after_a_failure_and_reports_it(self):
        other = SID.replace("a", "b")
        self.listing[other] = Listed(session_id=other, background=True, short="b", state="idle")
        self.link(SID, other)
        self.broken = SID
        with self.assertRaises(ValueError) as ctx:
            self.app.act("close", {"all": True})
        self.assertIn("1 closed, 1 with a problem", str(ctx.exception))
        self.assertEqual(self.stopped, [other])

    def test_close_without_the_list_is_refused(self):
        from kanban.app import App
        with self.assertRaises(ValueError):
            App(self.paths, launcher=self.app.launcher, run_gh=lambda a: "{}").act("close", {"all": True})

    def test_close_all_fails_when_the_list_cannot_be_read(self):
        # An empty list would read as "nothing to close" while the sessions run on.
        self.link(SID)
        self.list_fails = True
        with self.assertRaises(ValueError) as ctx:
            self.app.act("close", {"all": True})
        self.assertIn("claude not found", str(ctx.exception))
        self.assertEqual(self.stopped, [])

    def test_close_refuses_a_session_that_no_card_links(self):
        with self.assertRaises(ValueError):
            self.app.act("close", {"session_id": SID})
        self.assertEqual(self.stopped, [])

    def test_a_tab_that_does_not_close_is_reported_and_the_other_sessions_still_stop(self):
        other = SID.replace("a", "b")
        self.listing[other] = Listed(session_id=other, background=True, short="b", state="idle")
        self.link(SID, other)
        self.tabs.set(SID, "TAB-1")
        self.tabs.set(other, "TAB-2")
        self.stuck_tabs = {"TAB-1"}
        self.app.board()
        with self.assertRaises(ValueError) as ctx:
            self.app.act("close", {"all": True})
        self.assertIn("its tab did not close", str(ctx.exception))
        self.assertEqual(sorted(self.stopped), sorted([SID, other]))    # one bad tab does not keep the others running
        self.assertEqual((self.tabs.get(SID), self.tabs.get(other)), ("", ""))
        before = len(self.reads)
        self.app.board()
        self.assertEqual(len(self.reads), before + 1)                   # the list is read again, also after a failure

    def test_close_of_a_stopped_session_still_closes_the_tab_it_left(self):
        self.listing[SID] = Listed(session_id=SID, background=True, short="aaaaaaaa", state="stopped")
        self.link(SID)
        self.tabs.set(SID, "TAB-1")
        self.assertEqual(self.app.act("close", {"session_id": SID}), {"ok": True, "count": 0})
        self.assertEqual(self.calls, [[IT2, "session", "close", "--force", "--session", "TAB-1"]])

    def test_a_second_new_session_for_the_card_at_once_is_refused(self):
        from datetime import timedelta
        self.link(SID)
        self.app.act("start", {"card": "c1"})
        with self.assertRaises(ValueError) as ctx:
            self.app.act("start", {"card": "c1", "empty": True})      # a double click
        self.assertIn("starting", str(ctx.exception))
        # Another process (the CLI next to the server) is refused too: the claim is a file.
        from kanban.app import App
        other = App(self.paths, launcher=self.app.launcher, run_gh=lambda a: "{}", clock=lambda: self.now)
        with self.assertRaises(ValueError):
            other.act("start", {"card": "c1"})
        self.assertEqual(len(self.calls), 1)
        self.now += timedelta(seconds=11)
        self.app.act("start", {"card": "c1"})
        self.assertEqual(len(self.calls), 2)

    def test_readers_at_the_same_time_share_one_read_and_a_reset_is_not_lost(self):
        import threading
        entered, go = threading.Event(), threading.Event()

        def slow():
            entered.set()
            self.assertTrue(go.wait(5))
        self.in_listing = slow
        results = []
        readers = [threading.Thread(target=lambda: results.append(self.app.sessions_listed())) for _ in range(2)]
        readers[0].start()
        self.assertTrue(entered.wait(5))
        readers[1].start()                                            # waits for the read in flight
        reset = threading.Thread(target=self.app._forget_listing)     # a session stopped meanwhile
        reset.start()
        go.set()
        for t in readers + [reset]:
            t.join(5)
        self.assertEqual(len(self.reads), 1)                          # one `claude agents`, not one per reader
        self.assertEqual(len(results), 2)
        self.in_listing = lambda: None
        self.app.sessions_listed()
        self.assertEqual(len(self.reads), 2)                          # the result from before the stop was dropped

    def test_close_detached_keeps_the_sessions_that_a_tab_shows_and_the_ones_that_work(self):
        gone, bare, busy = (SID.replace("a", ch) for ch in "bcd")
        for sid in (gone, bare):
            self.listing[sid] = Listed(session_id=sid, background=True, short=sid[:8], state="idle")
        # It has no tab, but it works: the user closed the tab to let it go on.
        self.listing[busy] = Listed(session_id=busy, background=True, short=busy[:8], state="working")
        self.link(SID, gone, bare, busy)
        self.tabs.set(SID, "TAB-1")                                   # the user has this session open
        self.tabs.set(gone, "TAB-GONE")                               # its tab was closed by hand: the record is stale
        result = self.app.act("close", {"all": True, "keep_tabs": True})
        self.assertEqual(result, {"ok": True, "count": 2, "kept": 1, "working": 1})
        self.assertEqual(sorted(self.stopped), sorted([gone, bare]))
        self.assertEqual(self.tabs.get(SID), "TAB-1")
        self.assertEqual(self.calls, [])                              # no tab was closed: the open one stays

    def test_close_detached_closes_nothing_when_iterm_does_not_answer(self):
        # "No answer" is not "no tab": the session that the user has open would be closed.
        self.link(SID)
        self.tabs.set(SID, "TAB-1")

        def no_answer(tab):
            raise ValueError("it2: timed out")
        self.app.launcher.tab_exists = no_answer
        with self.assertRaises(ValueError) as ctx:
            self.app.act("close", {"all": True, "keep_tabs": True})
        self.assertIn("timed out", str(ctx.exception))
        self.assertEqual(self.stopped, [])
