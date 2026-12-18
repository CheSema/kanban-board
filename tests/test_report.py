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


class CompactReportTest(unittest.TestCase):
    """The report in the form of the weekly update: one line per PR, sections, the reviews on one line."""

    def setUp(self):
        from kanban.prstatus import PRStatus, PRStatusCache
        self.paths = temp_paths(self)
        self.store = Store(self.paths)
        self.prs = PRStatusCache(self.paths, run_gh=lambda a: "")
        self.PRStatus = PRStatus

    def pr(self, n, state="OPEN", title="", repo="app", **kw):
        url = f"https://github.com/example-org/{repo}/pull/{n}"
        fields = dict(url=url, state=state, review="", checks="pass", fetched=0.0, title=title)
        self.prs._entries[url] = self.PRStatus(**dict(fields, **kw))
        return url

    def card(self, cid, at="2026-12-15T09:00:00Z", by="session", **kw):
        self.store.save(make_card(id=cid, updated=at, updated_by=by, created="2026-12-01T10:00:00Z", **kw), None)

    def change(self, card_id, at, by="session", **fields):
        card, mtime = self.store.load(card_id)
        self.store.save(replace(card, updated=at, updated_by=by, **fields), mtime)

    def merged(self, card_id, url, at="2026-12-17T11:00:00Z"):
        journal.record(self.paths, {"time": at, "card": card_id, "title": "x", "kind": "fix", "by": "github",
                                    "events": [{"what": "pr", "url": url, "change": "merged"}]})

    def compact(self, since=date(2026, 12, 14), until=date(2026, 12, 20)):
        return report.compact(self.paths, self.store, self.prs, since, until, tz=CET)

    def test_one_line_per_pr_in_sections_and_the_reviews_on_one_line(self):
        issue = "https://github.com/example-org/app-private/issues/5"
        done = self.pr(7, "MERGED", "Keep the parts of a detached partition")
        old = self.pr(6, "MERGED", "A fix that merged a month ago")
        review = self.pr(8, title="Count the bytes that move off a disk", human_reviewers=["bob"])
        failing = self.pr(9, title="Limit the retries of a lost connection", checks="fail")
        self.card("a", title="[SECURITY] Parts are lost", kind="security", stage="pr", priority="P0", source=issue,
                  links=[old, done, review])
        self.merged("a", done)
        self.card("b", title="Retries hide a lost connection", stage="pr", priority="P1", links=[failing])
        self.card("c", title="Slow merges on a big table", kind="escalation", stage="investigate", priority="P1",
                  source="https://github.com/example-org/escalations/issues/3")
        self.card("d", title="A design for the new reader", kind="feature", stage="design", priority="P2")
        self.card("e", title="Nobody touched this", stage="code", by="refresher")
        self.card("f", title="Only triaged", stage="backlog")
        mine = self.pr(21, title="Somebody's PR")
        self.card("r1", title="Review 21", kind="review", stage="reviewing", source=mine)
        self.change("r1", "2026-12-16T10:00:00Z", stage="posted")
        self.card("r2", title="Review 22", kind="review", stage="to-review", source=self.pr(22))   # not reviewed yet
        self.card("r3", title="Review 23", kind="review", stage="reviewing", source=self.pr(23, repo="app-private"))
        self.change("r3", "2026-12-18T10:00:00Z", stage="posted")
        self.card("r4", title="A review of the user's own PR", kind="review", stage="reviewing", source=failing)
        self.change("r4", "2026-12-18T11:00:00Z", stage="posted")       # own work, listed above: not a review
        out = self.compact()
        self.assertEqual(report.to_markdown(out), """Merged:
• Keep the parts of a detached partition: [#7](https://github.com/example-org/app/pull/7) ([private#5](https://github.com/example-org/app-private/issues/5))
Ongoing:
• Count the bytes that move off a disk: [#8](https://github.com/example-org/app/pull/8) ([private#5](https://github.com/example-org/app-private/issues/5)) — in review
• Limit the retries of a lost connection: [#9](https://github.com/example-org/app/pull/9) — CI
Escalations and incidents:
• [ESC 3](https://github.com/example-org/escalations/issues/3): Slow merges on a big table — investigating
Other:
• A design for the new reader — design
Reviews: [#21](https://github.com/example-org/app/pull/21), [private#23](https://github.com/example-org/app-private/pull/23)
""")
        self.assertEqual(report.to_text(out).splitlines()[1],
                         "• Keep the parts of a detached partition: #7 (private#5)")
        self.assertEqual((out["since"], out["until"]), ("2026-12-14", "2026-12-20"))

    def test_states_of_an_open_pr_and_the_title_of_the_card_when_github_gave_none(self):
        states = [("draft", dict(draft=True)), ("merge queue", dict(in_queue=True)), ("approved", dict(review="APPROVED")),
                  ("in review", dict(human_threads=1)), ("CI", dict(checks="fail")), ("waiting for review", {})]
        links = [self.pr(30 + i, **kw) for i, (_, kw) in enumerate(states)]
        self.card("a", title="The card title", stage="pr", links=links)
        lines = report.to_text(self.compact()).splitlines()
        self.assertEqual(lines, ["Ongoing:"] + [f"• The card title: #{30 + i} — {word}" for i, (word, _) in enumerate(states)])

    def test_a_card_without_a_pr_says_where_it_stands_in_plain_words(self):
        words = {"investigate": "investigating", "design": "design", "code": "in progress", "watch": "watching", "done": "done"}
        for i, stage in enumerate(words):
            self.card(f"c{i}", title=f"Card {i}", kind="feature", stage=stage, priority="P2")
        self.assertEqual(report.to_text(self.compact()).splitlines(),
                         ["Other:"] + [f"• Card {i} — {word}" for i, word in enumerate(words.values())])

    def test_a_longer_period_says_so_and_an_empty_one_too(self):
        self.card("a", title="A", stage="pr", links=[self.pr(7, title="The fix")])
        text = report.to_text(self.compact(since=date(2026, 12, 7)))
        self.assertEqual(text.splitlines()[:2], ["For 2 weeks:", "Ongoing:"])
        self.assertEqual(report.to_text(self.compact(date(2026, 11, 2), date(2026, 11, 8))), "No recorded work in this period.\n")

    def test_a_pr_on_two_cards_is_listed_once_and_a_merge_counts_by_its_date_on_github(self):
        shared = self.pr(7, "MERGED", "One fix for two issues", merged_at="2026-12-16T08:00:00Z")
        late = self.pr(8, "MERGED", "Merged at the end of Sunday", merged_at="2026-12-20T22:30:00Z")   # 23:30 local
        before = self.pr(9, "MERGED", "Merged the week before", merged_at="2026-12-13T22:30:00Z")      # Sunday 23:30 local
        self.card("a", title="First issue", stage="watch", priority="P0", links=[shared])
        self.card("b", title="Second issue", stage="watch", priority="P1", links=[shared, late, before])
        # A card that nobody touched this week: its PR merged, and the board saw no change (it was read after).
        self.card("c", title="Quiet card", stage="done", priority="P2", at="2026-12-01T10:00:00Z",
                  links=[self.pr(10, "MERGED", "A fix that the board saw only merged", merged_at="2026-12-15T12:00:00Z")])
        self.assertEqual(report.to_text(self.compact()), "Merged:\n• One fix for two issues: #7\n"
                         "• Merged at the end of Sunday: #8\n• A fix that the board saw only merged: #10\n")

    def test_a_sync_pr_or_a_backport_is_not_a_line_of_its_own(self):
        # Their PR may be on another card, or on none: they are still the same change, not new work.
        sync = self.pr(50, "MERGED", "[Sync] 7: The fix", repo="app-private", head_ref="sync/pr/7", merged_at="2026-12-16T08:00:00Z")
        backport = self.pr(61, "MERGED", "Backport #50 to 26.12: The fix", repo="app-private",
                           head_ref="backport/release/26.12/50", merged_at="2026-12-17T08:00:00Z")
        real = self.pr(7, "MERGED", "The fix", merged_at="2026-12-15T08:00:00Z")
        self.card("a", title="The issue", stage="done", links=[real])
        self.card("b", title="Follow the sync and the backport", stage="watch", links=[sync, backport])
        self.assertEqual(report.to_text(self.compact()),
                         "Merged:\n• The fix: #7\nOther:\n• Follow the sync and the backport — watching\n")

    def test_an_archived_card_keeps_its_merged_pr_in_the_report(self):
        url = self.pr(7, "MERGED", "The fix")
        self.card("z", title="Done thing", stage="done", links=[url])
        self.merged("z", url)
        card, mtime = self.store.load("z")
        self.store.archive(replace(card, archived="2026-12-18", outcome="Merged.", updated="2026-12-18T15:00:00Z",
                                   updated_by="session"), mtime)
        self.assertEqual(report.to_text(self.compact()), "Merged:\n• The fix: #7\n")


if __name__ == "__main__":
    unittest.main()
