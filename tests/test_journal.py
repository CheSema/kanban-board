import unittest
from dataclasses import replace

from kanban import journal
from kanban.store import Store
from tests.helpers import make_card, temp_paths

PR = "https://github.com/example-org/app/pull/1"


class JournalTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.store = Store(self.paths)

    def events(self):
        return [(e["card"], e["by"], [ev["what"] for ev in e["events"]]) for e in journal.read(self.paths)]

    def change(self, card_id, **fields):
        card, mtime = self.store.load(card_id)
        self.store.save(replace(card, **fields), mtime)

    def test_every_card_write_is_recorded_with_what_changed(self):
        self.store.save(make_card(id="a", stage="code", updated_by="session"), None)
        self.change("a", stage="pr", links=[PR], updated="2026-12-15T10:00:00Z", updated_by="session")
        self.change("a", summary="PR opened.", summary_updated="2026-12-15T10:05:00Z", summary_by="session",
                    updated="2026-12-15T10:05:00Z")
        self.change("a", waiting_for="CI", waiting_since="2026-12-15", priority="P0", body="Fix the CI failure\n",
                    updated="2026-12-15T10:06:00Z", updated_by="web")
        self.change("a", sessions=[], dir="/tmp", updated="2026-12-15T10:07:00Z")       # nothing the report needs
        self.assertEqual(self.events(), [("a", "session", ["created"]), ("a", "session", ["stage", "link"]),
                                         ("a", "session", ["summary"]), ("a", "web", ["priority", "waiting", "next"])])
        entries = journal.read(self.paths)
        self.assertEqual(entries[0]["events"][0], {"what": "created", "stage": "code", "kind": "fix", "priority": "P1"})
        self.assertEqual((entries[1]["time"], entries[1]["title"]), ("2026-12-15T10:00:00Z", "Test card"))
        self.assertEqual(entries[1]["events"], [{"what": "stage", "from": "code", "to": "pr"},
                                                {"what": "link", "added": [PR], "removed": []}])
        self.assertEqual(entries[2]["events"][0]["text"], "PR opened.")
        self.assertEqual(entries[3]["events"], [{"what": "priority", "from": "P1", "to": "P0"},
                                                {"what": "waiting", "text": "CI"},
                                                {"what": "next", "text": "Fix the CI failure"}])

    def test_archive_and_time_range(self):
        self.store.save(make_card(id="d", stage="done", updated="2026-12-10T09:00:00Z"), None)
        card, mtime = self.store.load("d")
        self.store.archive(replace(card, archived="2026-12-15", outcome="Merged #1.", updated="2026-12-15T12:00:00Z",
                                   updated_by="session"), mtime)
        last = journal.read(self.paths)[-1]
        self.assertEqual((last["card"], last["events"]), ("d", [{"what": "archived", "outcome": "Merged #1."}]))
        self.assertEqual(len(journal.read(self.paths, since="2026-12-15T00:00:00Z")), 1)
        self.assertEqual(len(journal.read(self.paths, until="2026-12-11T00:00:00Z")), 1)

    def test_blocked_stage_names_the_blocker_and_a_missing_journal_reads_empty(self):
        self.assertEqual(journal.read(self.paths), [])
        self.store.save(make_card(id="b", stage="code"), None)
        self.change("b", stage="blocked", resume_stage="code", blocked_by="the 26.8 release")
        self.assertEqual(journal.read(self.paths)[-1]["events"],
                         [{"what": "stage", "from": "code", "to": "blocked", "blocked_by": "the 26.8 release"}])


if __name__ == "__main__":
    unittest.main()
