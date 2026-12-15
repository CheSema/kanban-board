import json
import os
import unittest

from kanban.sessions import SessionIndex
from tests.helpers import temp_paths

SID = "11111111-1111-4111-8111-111111111111"


def rec(**fields) -> str:
    return json.dumps(fields) + "\n"


class SessionIndexTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.dir = self.paths.projects_dir / "-Users-svc-work-x"
        self.dir.mkdir(parents=True)
        self.file = self.dir / f"{SID}.jsonl"

    def write(self, text, mode="a"):
        with open(self.file, mode, encoding="utf-8") as f:
            f.write(text)

    def test_title_cwd_prs_from_records(self):
        self.write(rec(type="user", cwd="/Users/me/work/x", sessionId=SID)
                   + rec(type="ai-title", aiTitle="First title")
                   + rec(type="pr-link", prUrl="https://github.com/example-org/app/pull/1")
                   + rec(type="ai-title", aiTitle="Настройка board")
                   + rec(type="pr-link", prUrl="https://github.com/example-org/app/pull/2"))
        info = SessionIndex(self.paths).refresh()[SID]
        self.assertEqual((info.cwd, info.title), ("/Users/me/work/x", "Настройка board"))
        self.assertEqual(info.pr_urls, frozenset({"https://github.com/example-org/app/pull/1",
                                                  "https://github.com/example-org/app/pull/2"}))
        self.assertEqual(info.last_activity, os.stat(self.file).st_mtime)

    def test_name_from_custom_title_keeps_generated_title(self):
        self.write(rec(type="ai-title", aiTitle="Generated")
                   + rec(type="custom-title", customTitle="card-1: old")
                   + rec(type="custom-title", customTitle="card-1: investigate"))
        info = SessionIndex(self.paths).refresh()[SID]
        self.assertEqual((info.title, info.name), ("Generated", "card-1: investigate"))

    def test_partial_last_line_read_on_next_refresh(self):
        index = SessionIndex(self.paths)
        line = rec(type="ai-title", aiTitle="Done title")
        self.write(rec(type="user", cwd="/x") + line[:10])
        self.assertEqual(index.refresh()[SID].title, "")
        self.assertEqual(index.bad_lines, 0)
        self.write(line[10:])
        self.assertEqual(index.refresh()[SID].title, "Done title")

    def test_incremental_read_only_new_bytes(self):
        index = SessionIndex(self.paths)
        self.write(rec(type="user", cwd="/x") * 50)
        index.refresh()
        first = index.bytes_read
        extra = rec(type="pr-link", prUrl="https://github.com/a/b/pull/3")
        self.write(extra)
        info = index.refresh()[SID]
        self.assertEqual(index.bytes_read - first, len(extra.encode()))
        self.assertIn("https://github.com/a/b/pull/3", info.pr_urls)

    def test_rewritten_file_read_from_start(self):
        index = SessionIndex(self.paths)
        self.write(rec(type="ai-title", aiTitle="Old") * 20)
        index.refresh()
        tmp = self.dir / "tmp"
        tmp.write_text(rec(type="ai-title", aiTitle="New"), encoding="utf-8")
        os.replace(tmp, self.file)
        self.assertEqual(index.refresh()[SID].title, "New")

    def test_bad_json_line_counted(self):
        self.write("not json\n" + rec(type="ai-title", aiTitle="T"))
        index = SessionIndex(self.paths)
        self.assertEqual(index.refresh()[SID].title, "T")
        self.assertEqual(index.bad_lines, 1)

    def test_missing_file_is_expired(self):
        index = SessionIndex(self.paths)
        self.write(rec(type="user", cwd="/x"))
        index.refresh()
        self.assertIsNotNone(index.get(SID))
        os.remove(self.file)
        index.refresh()
        self.assertIsNone(index.get(SID))

    def test_cache_write_does_not_use_a_fixed_temp_name(self):
        (self.paths.cache_dir / "sessions.tmp").mkdir(parents=True)   # another writer's temp file in the way
        self.write(rec(type="user", cwd="/x"))
        SessionIndex(self.paths).refresh()
        self.assertTrue((self.paths.cache_dir / "sessions.json").exists())

    def test_cache_survives_new_index_instance(self):
        self.write(rec(type="user", cwd="/x") * 30 + rec(type="ai-title", aiTitle="Cached"))
        SessionIndex(self.paths).refresh()
        again = SessionIndex(self.paths)
        self.assertEqual(again.refresh()[SID].title, "Cached")
        self.assertEqual(again.bytes_read, 0)


if __name__ == "__main__":
    unittest.main()
