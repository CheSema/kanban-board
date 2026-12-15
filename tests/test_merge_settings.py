import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CMD = f"{REPO}/board hook"


class MergeSettingsTest(unittest.TestCase):
    def run_merge(self, settings: dict) -> dict:
        d = Path(tempfile.mkdtemp())
        path = d / "settings.json"
        path.write_text(json.dumps(settings), encoding="utf-8")
        for _ in range(2):   # idempotent
            subprocess.run([sys.executable, str(REPO / "install" / "merge_settings.py"), str(path)], check=True,
                           capture_output=True)
        self.assertTrue(list(d.glob("settings.json.bak-*")))
        return json.loads(path.read_text(encoding="utf-8"))

    def test_keeps_file_mode(self):
        import os
        d = Path(tempfile.mkdtemp())
        path = d / "settings.json"
        path.write_text(json.dumps({"hooks": {}}), encoding="utf-8")
        os.chmod(path, 0o600)
        subprocess.run([sys.executable, str(REPO / "install" / "merge_settings.py"), str(path)], check=True,
                       capture_output=True)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual([p.name for p in d.iterdir() if p.suffix == ".tmp"], [])

    def test_adds_hooks_next_to_existing_and_retention(self):
        old = {"model": "x", "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "/cc-status"}]}],
                                       "Stop": [{"hooks": [{"type": "command", "command": "/cc-status"}]}]}}
        new = self.run_merge(old)
        self.assertEqual(new["model"], "x")
        self.assertEqual(new["cleanupPeriodDays"], 365)
        self.assertEqual(new["hooks"]["Stop"], old["hooks"]["Stop"])
        for event in ("SessionStart", "SessionEnd", "UserPromptSubmit"):
            commands = [h["command"] for m in new["hooks"][event] for h in m["hooks"]]
            self.assertEqual(commands.count(CMD), 1, event)
        self.assertIn("/cc-status", [h["command"] for m in new["hooks"]["SessionStart"] for h in m["hooks"]])


if __name__ == "__main__":
    unittest.main()
