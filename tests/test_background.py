import json
import unittest

from kanban.background import Background, Listed, Tabs
from tests.helpers import temp_paths

SID = "12ab34cd-1111-4111-8111-111111111111"
OTHER = "56ef78ab-2222-4222-8222-222222222222"
LIST = [
    {"id": "12ab34cd", "cwd": "/w", "kind": "background", "sessionId": SID, "name": "c1: fix", "status": "busy",
     "state": "working", "pid": 7},
    {"pid": 9, "cwd": "/w", "kind": "interactive", "sessionId": OTHER, "name": "by hand", "status": "idle"},
    {"kind": "background", "name": "no id"},
]


class FakeClaude:
    """Answers the claude commands of Background and keeps what was run."""

    def __init__(self, listing=LIST, started="backgrounded · 12ab34cd · c1: fix (idle — send a prompt to start)\n",
                 late=0):
        self.listing = listing
        self.started = started
        self.late = late          # how many readings of the list do not have the session yet
        self.calls, self.timeouts = [], []

    def __call__(self, argv, cwd=None, timeout=None):
        self.calls.append((argv[1:], cwd))
        self.timeouts.append(timeout)
        if argv[1] == "agents":
            if self.late:
                self.late -= 1
                return "[]"
            return json.dumps(self.listing)
        return self.started


class BackgroundTest(unittest.TestCase):
    def background(self, **kw):
        self.claude = FakeClaude(**kw)
        self.slept = []
        return Background(find_claude=lambda: "/x/claude", run=self.claude, sleep=self.slept.append)

    def test_listing_reads_both_kinds_and_their_states(self):
        got = self.background().listing()
        self.assertEqual(got[SID], Listed(session_id=SID, background=True, short="12ab34cd", state="working"))
        # A session in a plain tab has no id for `claude attach`, and only "busy" or "idle".
        self.assertEqual(got[OTHER], Listed(session_id=OTHER, background=False, short="", state="idle"))
        self.assertEqual(len(got), 2)                       # the entry without a session id is left out
        self.assertEqual(self.claude.calls, [(["agents", "--json", "--all"], None)])

    def test_blocked_reads_as_waits_for_the_user(self):
        entry = dict(LIST[0], state="blocked")
        self.assertEqual(self.background(listing=[entry]).listing()[SID].state, "waits")
        self.assertEqual(self.background(listing=[dict(entry, state="done")]).listing()[SID].state, "idle")
        self.assertEqual(self.background(listing=[dict(entry, state="new word")]).listing()[SID].state, "")
        # A session that was stopped and opened again is "working" for Claude Code, but its process is idle.
        woken = dict(entry, state="working", status="idle")
        self.assertEqual(self.background(listing=[woken]).listing()[SID].state, "idle")

    def test_start_runs_in_the_directory_and_finds_the_session_claude_made(self):
        b = self.background(started="Starting background service…\nbackgrounded · 12ab34cd · c1: fix\n")
        self.assertEqual(b.start("/w", "c1: fix").session_id, SID)
        self.assertEqual(self.claude.calls[0], (["--bg", "-n", "c1: fix"], "/w"))

    def test_start_with_a_prompt_gives_it_to_claude_as_the_first_prompt(self):
        b = self.background()
        b.start("/w", "rev-7: review", "Help me review the PR.\n\n1. Collect the context.")
        self.assertEqual(self.claude.calls[0],
                         (["--bg", "-n", "rev-7: review", "Help me review the PR.\n\n1. Collect the context."], "/w"))

    def test_start_fails_when_claude_reports_no_session(self):
        with self.assertRaises(ValueError) as ctx:
            self.background(started="error: not logged in\n").start("/w", "n")
        self.assertIn("not logged in", str(ctx.exception))

    def test_start_waits_for_the_list_to_show_the_new_session(self):
        b = self.background(late=2)
        self.assertEqual(b.start("/w", "c1: fix").session_id, SID)
        self.assertEqual(len(self.slept), 2)                         # a wait before each new look, none before the first

    def test_start_fails_when_the_session_is_not_listed_and_names_it(self):
        b = self.background(listing=[])
        with self.assertRaises(ValueError) as ctx:
            b.start("/w", "n")
        self.assertIn("claude stop 12ab34cd", str(ctx.exception))    # it runs: the user must be able to stop it
        self.assertEqual(len(self.slept), Background.LIST_TRIES - 1)

    def test_the_list_is_read_with_a_short_time_limit(self):
        # Every board request waits for this read: a hung `claude` must not hold them for a minute.
        self.background().listing()
        self.assertEqual(self.claude.timeouts, [Background.LIST_TIMEOUT])
        self.assertLessEqual(Background.LIST_TIMEOUT, 15)

    def test_wake_continues_the_same_session(self):
        b = self.background()
        self.assertEqual(b.wake("/w", SID).short, "12ab34cd")
        self.assertEqual(self.claude.calls[0], (["--bg", "--resume", SID], "/w"))

    def test_wake_refuses_a_copy(self):
        # Claude Code starts a copy when the session runs in a tab: the session itself is not in the background.
        with self.assertRaises(ValueError):
            self.background().wake("/w", OTHER)

    def test_stop_stops_a_background_session_once(self):
        b = self.background()
        self.assertTrue(b.stop(SID))
        self.assertEqual(self.claude.calls[-1], (["stop", "12ab34cd"], None))
        stopped = self.background(listing=[dict(LIST[0], state="stopped", status=None)])
        self.assertFalse(stopped.stop(SID))                         # it was stopped: nothing to run
        self.assertEqual([c[0][0] for c in self.claude.calls], ["agents"])
        self.assertFalse(stopped.listing()[SID].closable)

    def test_stop_refuses_a_session_in_a_plain_tab_and_an_unknown_one(self):
        b = self.background()
        for sid in (OTHER, "99999999-9999-4999-8999-999999999999"):
            with self.assertRaises(ValueError):
                b.stop(sid)
        self.assertEqual([c[0][0] for c in self.claude.calls], ["agents", "agents"])

    def test_claude_gets_no_input_of_the_caller(self):
        # `claude --bg <prompt>` adds piped input to the prompt: the text of a caller's pipe must not get there.
        import os
        import subprocess
        import sys
        from kanban.background import run_claude
        read, write = os.pipe()
        os.write(write, b"text of the caller")
        os.close(write)
        code = "import sys; from kanban.background import run_claude; print(repr(run_claude(['/bin/cat'])))"
        out = subprocess.run([sys.executable, "-c", code], stdin=read, capture_output=True, text=True,
                             cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        os.close(read)
        self.assertEqual(out.stdout.strip(), "''")
        self.assertEqual(run_claude(["/bin/echo", "x"]), "x\n")

    def test_missing_claude_is_an_error(self):
        with self.assertRaises(ValueError):
            Background(find_claude=lambda: None, run=FakeClaude()).listing()


class TabsTest(unittest.TestCase):
    def test_set_get_and_forget_only_the_same_tab(self):
        tabs = Tabs(temp_paths(self))
        self.assertEqual(tabs.get(SID), "")
        tabs.set(SID, "TAB-1")
        self.assertEqual(tabs.get(SID), "TAB-1")
        tabs.forget(SID, "TAB-OLD")          # a newer tab attached since: it stays
        self.assertEqual(tabs.get(SID), "TAB-1")
        tabs.forget(SID, "TAB-1")
        self.assertEqual(tabs.get(SID), "")

    def test_forget_tab_takes_the_tab_off_every_session(self):
        tabs = Tabs(temp_paths(self))
        tabs.forget_tab("TAB-1")             # nothing on record yet
        tabs.set(SID, "TAB-1")
        tabs.set(OTHER, "TAB-2")
        tabs.forget_tab("TAB-1")
        self.assertEqual((tabs.get(SID), tabs.get(OTHER)), ("", "TAB-2"))

    def test_not_a_session_id_is_refused(self):
        with self.assertRaises(ValueError):
            Tabs(temp_paths(self)).set("../x", "TAB")


if __name__ == "__main__":
    unittest.main()
