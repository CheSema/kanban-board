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

    def __init__(self, listing=LIST, started="backgrounded · 12ab34cd · c1: fix (idle — send a prompt to start)\n"):
        self.listing = listing
        self.started = started
        self.calls = []

    def __call__(self, argv, cwd=None):
        self.calls.append((argv[1:], cwd))
        if argv[1] == "agents":
            return json.dumps(self.listing)
        return self.started


class BackgroundTest(unittest.TestCase):
    def background(self, **kw):
        self.claude = FakeClaude(**kw)
        return Background(find_claude=lambda: "/x/claude", run=self.claude)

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

    def test_start_runs_in_the_directory_and_finds_the_session_claude_made(self):
        b = self.background(started="Starting background service…\nbackgrounded · 12ab34cd · c1: fix\n")
        self.assertEqual(b.start("/w", "c1: fix").session_id, SID)
        self.assertEqual(self.claude.calls[0], (["--bg", "-n", "c1: fix"], "/w"))

    def test_start_fails_when_claude_reports_no_session(self):
        with self.assertRaises(ValueError) as ctx:
            self.background(started="error: not logged in\n").start("/w", "n")
        self.assertIn("not logged in", str(ctx.exception))

    def test_start_fails_when_the_session_is_not_listed(self):
        with self.assertRaises(ValueError):
            self.background(listing=[]).start("/w", "n")

    def test_wake_continues_the_same_session(self):
        b = self.background()
        self.assertEqual(b.wake("/w", SID).short, "12ab34cd")
        self.assertEqual(self.claude.calls[0], (["--bg", "--resume", SID], "/w"))

    def test_wake_refuses_a_copy(self):
        # Claude Code starts a copy when the session runs in a tab: the session itself is not in the background.
        with self.assertRaises(ValueError):
            self.background().wake("/w", OTHER)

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

    def test_not_a_session_id_is_refused(self):
        with self.assertRaises(ValueError):
            Tabs(temp_paths(self)).set("../x", "TAB")


if __name__ == "__main__":
    unittest.main()
