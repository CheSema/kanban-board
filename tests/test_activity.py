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


    def test_the_cost_of_a_month_is_kept_apart_from_the_short_log(self):
        from datetime import datetime, timedelta, timezone
        cet = timezone(timedelta(hours=1))
        dec = datetime(2026, 12, 18, 12, 0, tzinfo=cet)
        self.assertEqual(activity.month_cost(self.paths, dec), {"month": "2026-12", "since": None, "total": 0.0, "by": {}})
        for i in range(activity.KEEP + 50):                              # more runs than the short log keeps
            activity.record(self.paths, entry(i), tz=cet)
        activity.record(self.paths, entry(0, what="intake", card=None, cost=0.25, time="2026-12-17T07:00:00Z"), tz=cet)
        activity.record(self.paths, entry(0, what="reviews", card=None, cost=0, time="2026-12-17T08:00:00Z"), tz=cet)
        # 23:30 UTC on the last day of the month is January in the user's time zone.
        activity.record(self.paths, entry(0, cost=1.5, time="2026-12-31T23:30:00Z"), tz=cet)
        spent = activity.month_cost(self.paths, dec)
        self.assertEqual((spent["month"], spent["since"], round(spent["total"], 2)), ("2026-12", "2026-12-14T10:00:00Z", 2.75))
        self.assertEqual({k: (v["runs"], round(v["cost"], 2)) for k, v in spent["by"].items()},
                         {"refresh": (250, 2.5), "intake": (1, 0.25), "reviews": (1, 0.0)})
        jan = activity.month_cost(self.paths, datetime(2027, 1, 2, 9, 0, tzinfo=cet))
        self.assertEqual((jan["month"], round(jan["total"], 2), jan["by"]["refresh"]["runs"]), ("2027-01", 1.5, 1))

    def test_the_first_count_takes_what_the_short_log_still_holds(self):
        from datetime import datetime, timedelta, timezone
        cet = timezone(timedelta(hours=1))
        self.file.write_text("".join(json.dumps(entry(i)) + "\n" for i in range(3)) + "not json\n", encoding="utf-8")
        activity.record(self.paths, entry(3), tz=cet)                    # the ledger starts here, from the log
        spent = activity.month_cost(self.paths, datetime(2026, 12, 18, 12, 0, tzinfo=cet))
        self.assertEqual((spent["by"]["refresh"]["runs"], round(spent["total"], 2), spent["since"]),
                         (4, 0.04, "2026-12-14T10:00:00Z"))


if __name__ == "__main__":
    unittest.main()
