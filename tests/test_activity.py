import json
import unittest

from kanban import activity
from tests.helpers import temp_paths


def entry(i, **kw):
    e = {"time": f"2026-12-14T{10 + i // 60:02d}:{i % 60:02d}:00Z", "what": "refresh", "card": f"c{i}",
         "result": "ok", "detail": "", "cost": 0.01, "reason": ""}
    e.update(kw)
    return e


class ActivityTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.file = self.paths.cache_dir / "activity.jsonl"

    def test_keeps_the_last_runs_and_shows_newest_first(self):
        for i in range(activity.KEEP + 5):
            activity.record(self.paths, entry(i))
        self.assertEqual(len(self.file.read_text(encoding="utf-8").splitlines()), activity.KEEP)
        shown = activity.recent(self.paths)
        self.assertEqual(len(shown), activity.SHOW)
        self.assertEqual([e["card"] for e in shown[:2]], [f"c{activity.KEEP + 4}", f"c{activity.KEEP + 3}"])

    def test_no_log_yet_and_unreadable_line_shown(self):
        self.assertEqual(activity.recent(self.paths), [])
        self.file.write_text(json.dumps(entry(1)) + "\nnot json\n", encoding="utf-8")
        shown = activity.recent(self.paths)
        self.assertEqual([e["result"] for e in shown], ["unreadable", "ok"])
        self.assertIn("not json", shown[0]["detail"])


if __name__ == "__main__":
    unittest.main()
