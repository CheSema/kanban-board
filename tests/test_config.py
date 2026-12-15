import json
import unittest

from kanban import config
from kanban.config import Config, RepoRule
from tests.helpers import temp_paths


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)

    def test_no_file_gives_generic_defaults(self):
        cfg = Config.load(self.paths)
        self.assertEqual((cfg.owner, cfg.default_repo, cfg.repos, cfg.sync_head, cfg.ci_reports), ("", "", {}, "", {}))
        self.assertEqual(cfg.security_labels, frozenset({"security"}))
        self.assertEqual(cfg.ref("https://github.com/acme/tool/pull/7"), "tool#7")        # no table: name#N
        self.assertEqual(cfg.id_prefix("acme/My.Tool"), "my-tool")
        self.assertEqual(cfg.ref("https://example.com/x"), "https://example.com/x")

    def test_file_sets_the_repository_table_and_patterns(self):
        (self.paths.board_home / "config.json").write_text(json.dumps({
            "owner": "acme", "default_repo": "acme/tool",
            "repos": {"acme/tool": {"prefix": "t", "label": "#{n}"},
                      "acme/tool-private": {"prefix": "priv", "label": "private#{n}", "security": True},
                      "acme/incidents": {"label": "INC {n}", "kind": "incident"}},
            "security_labels": ["security", "sec-high"], "not_security_label": "sec-false",
            "crash_labels": ["crash", "crash-live"], "security_title": "^\\[SEC\\]\\s*",
            "sync_head": "^sync/pr/(\\d+)$", "sync_repo": "acme/tool-private", "bots": ["Review-Bot"],
            "ci_reports": {"acme/tool": "https://ci.example.com/report.html"},
            "default_dir": "~/work/tool", "memory_dir": "~/notes"}), encoding="utf-8")
        cfg = Config.load(self.paths)
        self.assertEqual(cfg.repos["acme/tool-private"], RepoRule(prefix="priv", label="private#{n}", security=True))
        self.assertEqual(cfg.ref("https://github.com/acme/tool/pull/7/"), "#7")
        self.assertEqual(cfg.ref("https://github.com/acme/tool-private/issues/8"), "private#8")
        self.assertEqual(cfg.ref("https://github.com/acme/incidents/issues/9"), "INC 9")
        self.assertEqual((cfg.id_prefix("acme/tool"), cfg.id_prefix("acme/incidents")), ("t", "incidents"))
        self.assertEqual((cfg.kind_of("acme/incidents"), cfg.kind_of("acme/tool")), ("incident", "fix"))
        self.assertEqual(cfg.bots, frozenset({"review-bot"}))
        self.assertTrue(cfg.default_dir.endswith("/work/tool") and not cfg.default_dir.startswith("~"))
        self.assertEqual(cfg.public()["repos"], {"acme/tool": "#{n}", "acme/tool-private": "private#{n}",
                                                 "acme/incidents": "INC {n}"})      # what the web page gets

    def test_a_bad_file_is_an_error_with_the_file_name(self):
        for bad in ('{"repos": {"acme/tool": {"colour": "red"}}}', '{"sync_head": "("}', '{"nope": 1}', "[1]", "{"):
            (self.paths.board_home / "config.json").write_text(bad, encoding="utf-8")
            with self.assertRaises(ValueError) as ctx:
                Config.load(self.paths)
            self.assertIn("config.json", str(ctx.exception), bad)

    def test_the_process_uses_one_config(self):
        mine = Config(owner="acme")
        config.use(mine)
        self.assertIs(config.get(), mine)


if __name__ == "__main__":
    unittest.main()
