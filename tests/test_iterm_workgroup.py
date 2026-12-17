import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "install" / "iterm_workgroup.py"

BROWSER = {"profileGUID": "GUID-1", "parentID": "builtin.claudeCode.main", "toolbarItems": [{"kind": "modeSwitcher"}],
           "kind": {"kind": "peer"}, "displayName": "Browser", "urlString": "\\(user.browserURL)",
           "uniqueIdentifier": "B-1", "perFileCommand": "", "mode": "regular", "command": ""}
GROUPS = [{"name": "Claude Code", "uniqueIdentifier": "builtin.claudeCode", "sessions": [
    {"kind": {"kind": "root"}, "displayName": "Chat", "uniqueIdentifier": "builtin.claudeCode.main"},
    {"kind": {"kind": "peer"}, "displayName": "Diff", "uniqueIdentifier": "builtin.claudeCode.diff"},
    {"kind": {"kind": "peer"}, "displayName": "Code Review", "uniqueIdentifier": "builtin.claudeCode.review"},
    {"kind": {"kind": "peer"}, "displayName": "Notes", "uniqueIdentifier": "N-1"},
    BROWSER]}]


class ItermWorkgroupTest(unittest.TestCase):
    def run_script(self, groups):
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d) / "in.json", Path(d) / "out.json"
            src.write_text(json.dumps(groups), encoding="utf-8")
            done = subprocess.run([sys.executable, str(SCRIPT), "--file", str(src), "--out", str(out)],
                                  capture_output=True, text=True, env={"SHELL": "/bin/test-shell", "PATH": "/usr/bin:/bin"})
            return done, (json.loads(out.read_text(encoding="utf-8")) if out.exists() else None)

    def test_adds_the_card_members_as_copies_of_the_browser_member_once(self):
        done, groups = self.run_script(GROUPS)
        self.assertEqual(done.returncode, 0, done.stderr)
        sessions = groups[0]["sessions"]
        # Right after Chat, in this order; Diff and Code Review go (Files shows the PR's diff); others stay.
        self.assertEqual([s["displayName"] for s in sessions],
                         ["Chat", "Terminal", "Card", "Source", "PR", "Files", "CI", "Board", "Notes", "Browser"])
        # The terminal next to the chat: a shell in the session's folder, in the default profile (no
        # browser profile, no URL).
        terminal = sessions[1]
        self.assertEqual((terminal["kind"], terminal["parentID"], terminal["mode"], terminal["urlString"],
                          terminal["command"], "profileGUID" in terminal),
                         ({"kind": "peer"}, "builtin.claudeCode.main", "regular", "", "/bin/test-shell -il", False))
        card = sessions[2]
        self.assertEqual((card["urlString"], card["profileGUID"], card["parentID"], card["kind"]),
                         ("\\(user.cardURL)", "GUID-1", "builtin.claudeCode.main", {"kind": "peer"}))
        self.assertEqual(sessions[7]["urlString"], "http://127.0.0.1:4747/")       # the whole board, a fixed page
        self.assertEqual(len({s["uniqueIdentifier"] for s in sessions}), 10)
        self.assertIn("added: Terminal, Card", done.stdout)
        self.assertIn("removed: Diff, Code Review", done.stdout)
        again, groups2 = self.run_script(groups)
        self.assertEqual(groups2, groups)                       # a second run changes nothing
        self.assertIn("nothing to change", again.stdout)

    def test_a_terminal_member_that_is_there_stays_as_it_is(self):
        mine = {"kind": {"kind": "peer"}, "displayName": "Terminal", "uniqueIdentifier": "T-1", "command": "fish"}
        groups = [{"name": "Claude Code", "uniqueIdentifier": "builtin.claudeCode",
                   "sessions": [GROUPS[0]["sessions"][0], BROWSER, mine]}]
        done, out = self.run_script(groups)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(out[0]["sessions"][1], mine)                    # moved next to the chat, not changed
        self.assertNotIn("Terminal", done.stdout)

    def test_needs_a_browser_member_to_copy(self):
        groups = [{"name": "Claude Code", "uniqueIdentifier": "builtin.claudeCode", "sessions": GROUPS[0]["sessions"][:4]}]
        done, out = self.run_script(groups)
        self.assertEqual(done.returncode, 1)
        self.assertIn("no browser member", done.stderr)
        self.assertIsNone(out)


if __name__ == "__main__":
    unittest.main()
