import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

from kanban import journal, report
from kanban.store import Store
from tests.helpers import make_card, temp_paths

CET = timezone(timedelta(hours=1))
PR = "https://github.com/example-org/app/pull/7"
ISSUE = "https://github.com/example-org/app/issues/5"


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.store = Store(self.paths)

    def change(self, card_id, at, by="session", **fields):
        card, mtime = self.store.load(card_id)
        self.store.save(replace(card, updated=at, updated_by=by, **fields), mtime)

    def week(self, **kw):
        return report.build(self.paths, self.store, date(2026, 12, 14), date(2026, 12, 20), tz=CET, **kw)

    def test_week_report_lists_what_the_user_worked_on(self):
        self.store.save(make_card(id="a", title="Fix the race", stage="code", priority="P1", source=ISSUE,
                                  created="2026-12-01T10:00:00Z", updated="2026-12-01T10:00:00Z", updated_by="session"), None)
        self.change("a", "2026-12-13T22:00:00Z", summary="Old note.", summary_updated="2026-12-13T22:00:00Z",
                    summary_by="session")                                  # Sunday 23:00 local: the week before
        self.change("a", "2026-12-15T09:00:00Z", stage="pr", links=[PR])
        self.change("a", "2026-12-15T09:05:00Z", summary="PR #7 opened; CI runs.", summary_updated="2026-12-15T09:05:00Z",
                    summary_by="session")
        self.change("a", "2026-12-16T08:00:00Z", by="refresher", stage="review", summary="Board note.",
                    summary_updated="2026-12-16T08:00:00Z", summary_by="refresher")
        journal.record(self.paths, {"time": "2026-12-17T11:00:00Z", "card": "a", "title": "Fix the race", "kind": "fix",
                                    "by": "github", "events": [{"what": "pr", "url": PR, "change": "merged"}]})
        self.store.save(make_card(id="b", title="Intake card", stage="new", kind="crash", priority="P1",
                                  updated="2026-12-15T07:30:00Z", updated_by="refresher"), None)
        self.store.save(make_card(id="r", title="Suggested", stage="new", kind="review", origin="suggested",
                                  updated="2026-12-15T07:31:00Z", updated_by="refresher"), None)
        self.store.save(make_card(id="z", title="Done thing", stage="done", priority="P0",
                                  updated="2026-12-10T07:31:00Z", updated_by="session"), None)
        card, mtime = self.store.load("z")
        self.store.archive(replace(card, archived="2026-12-18", outcome="Merged #9; cleaned up.",
                                   updated="2026-12-18T15:00:00Z", updated_by="session"), mtime)
        text = self.week()
        self.assertEqual(text, """# Work report 2026-12-14 – 2026-12-20

## Done thing (fix, P0)
- Archived 2026-12-18: Merged #9; cleaned up.

## Fix the race (fix, P1) — [#5](https://github.com/example-org/app/issues/5)
- Stage: code → pr → review
- PRs: [#7](https://github.com/example-org/app/pull/7) linked 2026-12-15, merged 2026-12-17
- Note 2026-12-15:
  PR #7 opened; CI runs.

## Also
- 1 new card from the intake: b
- 1 new suggested review
""")

    def test_empty_week_and_board_only_cards(self):
        self.assertEqual(self.week(), "# Work report 2026-12-14 – 2026-12-20\n\nNo recorded work in this period.\n")
        self.store.save(make_card(id="c", stage="code", updated="2026-12-01T10:00:00Z", updated_by="session"), None)
        self.change("c", "2026-12-16T08:00:00Z", by="refresher", summary="Board note.",
                    summary_updated="2026-12-16T08:00:00Z", summary_by="refresher")
        self.assertIn("- 1 card updated only by the board", self.week())
        self.assertNotIn("## Test card", self.week())

    def test_default_period_is_this_week_from_monday(self):
        now = datetime(2026, 12, 16, 15, 0, tzinfo=CET)          # a Wednesday
        self.assertEqual(report.default_period(now), (date(2026, 12, 14), date(2026, 12, 16)))


if __name__ == "__main__":
    unittest.main()
