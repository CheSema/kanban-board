import json
import unittest
from datetime import datetime, timezone

from kanban import intake_run
from tests.helpers import temp_paths

NOW = datetime(2026, 12, 14, 7, 30, tzinfo=timezone.utc)


class Done:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


def reply(items, raw=None):
    text = raw if raw is not None else json.dumps({"items": items})
    return Done(json.dumps({"is_error": False, "result": text, "total_cost_usd": 0.07}))


class IntakeRunTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.identity({"slack_user": "U00TEST0001", "name": "Alex"})

    def identity(self, data):
        (self.paths.board_home / "intake-identity.json").write_text(json.dumps(data), encoding="utf-8")

    def run_agent(self, done):
        calls = []
        result = intake_run.run_intake_agent(self.paths, run=lambda argv, **kw: calls.append((argv, kw)) or done,
                                             clock=lambda: NOW, find_claude=lambda: "/x/claude")
        return result, calls

    def test_intake_command_locked_down(self):
        _, calls = self.run_agent(reply([]))
        argv, kw = calls[0]
        flags = argv[3:]
        for pair in (["--permission-mode", "dontAsk"], ["--setting-sources", ""], ["--model", "sonnet"]):
            i = flags.index(pair[0])
            self.assertEqual(flags[i:i + 2], pair)
        self.assertIn("--strict-mcp-config", flags)
        allowed = flags[flags.index("--allowedTools") + 1:]
        self.assertEqual(tuple(allowed), intake_run.INTAKE_TOOLS)
        self.assertFalse([a for a in allowed if a.startswith(("Bash", "Read", "Write", "Edit"))])
        self.assertFalse([a for a in allowed if "send" in a or "save_" in a or "create" in a])
        self.assertEqual(kw["cwd"], str(self.paths.cache_dir / "intake-cwd"))
        self.assertIn("2026-12-12", argv[2])                     # since = two days back
        self.assertNotIn("{since}", argv[2])
        self.assertIn("to:<@U00TEST0001>", argv[2])               # identity from the local file
        self.assertIn('["Alex"]', argv[2])

    def test_identity_file_required(self):
        (self.paths.board_home / "intake-identity.json").unlink()
        result, calls = self.run_agent(reply([]))
        self.assertEqual((result.ok, calls), (False, []))
        self.assertIn("intake-identity.json", result.detail)
        for bad in ({"slack_user": "bob", "name": "Alex"}, {"slack_user": "U00TEST0001", "name": "{since}"}, {}):
            self.identity(bad)
            result, calls = self.run_agent(reply([]))
            self.assertEqual((result.ok, calls), (False, []), bad)

    def test_agent_reply_validation(self):
        good = {"url": "https://example.slack.com/archives/C1/p2", "title": "Look at X", "why": "asked"}
        items = [good,
                 {"url": "https://linear.app/ch/issue/CORE-1/x", "title": "T" * 300, "why": "assigned"},
                 {"url": "https://evil.example/x", "title": "bad host", "why": "x"},
                 {"url": "https://example.slack.com.evil.example/x", "title": "bad host 2", "why": "x"},
                 {"title": "no url"}]
        result, _ = self.run_agent(reply(items))
        self.assertTrue(result.ok)
        self.assertEqual([i["url"] for i in result.items], [good["url"], "https://linear.app/ch/issue/CORE-1/x"])
        self.assertEqual(len(result.items[1]["title"]), 120)
        self.assertIn("3 items dropped", result.detail)
        many, _ = self.run_agent(reply([dict(good, url=f"https://x.slack.com/archives/C/p{i}") for i in range(30)]))
        self.assertEqual(len(many.items), 20)
        messy, _ = self.run_agent(reply([dict(good, title="Fix\nthe\tthing\x07 now")]))
        self.assertEqual(messy.items[0]["title"], "Fix the thing now")
        thread, _ = self.run_agent(reply([dict(good, url="https://x.slack.com/archives/C/p1?thread_ts=1.2&cid=C")]))
        self.assertEqual(thread.items[0]["url"], "https://x.slack.com/archives/C/p1")
        unreadable, _ = self.run_agent(Done(json.dumps({"is_error": False, "total_cost_usd": 0.1, "result": json.dumps(
            {"items": [], "unreadable": ["Slack: sign-in expired"]})})))
        self.assertIn("unreadable: Slack: sign-in expired", unreadable.detail)
        many_detail = many.detail
        self.assertIn("10 items dropped", many_detail)
        broken, _ = self.run_agent(reply([], raw="Sorry, I could not do it"))
        self.assertFalse(broken.ok)
        self.assertIn("no JSON", broken.detail)


if __name__ == "__main__":
    unittest.main()
