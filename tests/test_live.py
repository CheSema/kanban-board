import json
import unittest

from kanban.live import LiveRecord, LiveRegistry
from tests.helpers import temp_paths

A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


class LiveRegistryTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.alive = {100}
        self.reg = LiveRegistry(self.paths, pid_alive=lambda pid: pid in self.alive)

    def claude_session(self, pid, sid):
        (self.paths.claude_sessions_dir / f"{pid}.json").write_text(json.dumps({"pid": pid, "sessionId": sid}))

    def rec(self, sid, pid=100, tab="w0t0p0:TAB-1"):
        return LiveRecord(session_id=sid, cwd="/x", iterm_session_id=tab, pid=pid, started="2026-12-14T10:00:00Z")

    def test_is_live_requires_pid_and_session_match(self):
        self.reg.start(self.rec(A))
        self.assertFalse(self.reg.is_live(A))           # no ~/.claude/sessions/100.json yet
        self.claude_session(100, A)
        self.assertTrue(self.reg.is_live(A))
        self.claude_session(100, B)                     # the process moved on to another session
        self.assertFalse(self.reg.is_live(A))
        self.claude_session(100, A)
        self.alive.clear()                              # process died
        self.assertFalse(self.reg.is_live(A))
        self.assertEqual([r.session_id for r in self.reg.stale_records()], [A])

    def test_end_with_clear_keeps_record_marked(self):
        self.reg.start(self.rec(A))
        self.reg.end(A, "clear")
        self.assertTrue(self.reg.get(A).ended_by_clear)
        self.assertFalse(self.reg.is_live(A))
        self.assertEqual(self.reg.take_cleared(100).session_id, A)
        self.assertIsNone(self.reg.get(A))
        self.reg.start(self.rec(B))
        self.reg.end(B, "prompt_input_exit")
        self.assertIsNone(self.reg.get(B))

    def test_start_removes_stale_record_of_same_tab(self):
        self.reg.start(self.rec(A, pid=200))           # pid 200 is dead -> stale
        self.reg.start(self.rec(B, pid=100))
        self.assertIsNone(self.reg.get(A))
        self.assertIsNotNone(self.reg.get(B))

    def test_forget_stale_removes_dead_pid_records_only(self):
        C = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
        self.reg.start(self.rec(A, pid=300, tab="t1"))      # pid 300 is dead
        self.reg.start(self.rec(B, pid=100, tab="t2"))      # alive, but Claude names another session
        self.reg.start(self.rec(C, pid=100, tab="t3"))
        self.claude_session(100, C)
        self.assertEqual(self.reg.forget_stale(), 1)
        self.assertEqual(sorted(r.session_id for r in self.reg.records()), sorted([B, C]))

    def test_bad_session_id_rejected(self):
        with self.assertRaises(ValueError):
            self.reg.start(self.rec("../../etc/x"))


if __name__ == "__main__":
    unittest.main()


class ClaudeRunningTest(unittest.TestCase):
    def test_claude_running_finds_session_without_live_record(self):
        paths = temp_paths(self)
        reg = LiveRegistry(paths, pid_alive=lambda pid: pid == 100)
        (paths.claude_sessions_dir / "100.json").write_text(json.dumps({"pid": 100, "sessionId": A}))
        (paths.claude_sessions_dir / "200.json").write_text(json.dumps({"pid": 200, "sessionId": B}))
        self.assertEqual(reg.claude_running(A), 100)
        self.assertIsNone(reg.claude_running(B))   # pid 200 is dead
