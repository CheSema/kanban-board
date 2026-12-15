import json
import unittest

from kanban import newcard
from kanban.store import Store
from tests.helpers import TEST_CONFIG, make_card, temp_paths

GH = "https://github.com/example-org"


class NewCardTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.store = Store(self.paths)
        self.calls = []
        self.answers = {}

    def gh(self, args):
        self.calls.append(args)
        if args[:2] == ["api", "user"]:
            return "me\n"
        return json.dumps(self.answers[args[2]])

    def fields(self, url):
        return newcard.from_source(url, self.gh, self.store, TEST_CONFIG)

    def test_issue_gives_title_kind_priority_and_id_like_the_intake(self):
        url = f"{GH}/app-private/issues/7"
        self.answers[url] = {"url": url, "title": "[SECURITY] Read past the end", "labels": [{"name": "security"}]}
        got = self.fields(url + "/")
        self.assertEqual((got["id"], got["title"], got["kind"], got["priority"], got["stage"], got["source"], got["links"]),
                         ("priv-7", "Read past the end", "security", "P0", "backlog", url, []))
        crash = f"{GH}/app/issues/8"
        self.answers[crash] = {"url": crash, "title": "Segfault in merge", "labels": [{"name": "crash-auto"}]}
        got = self.fields(crash)
        self.assertEqual((got["id"], got["kind"], got["priority"]), ("ch-8", "crash", "P1"))

    def test_pr_of_someone_else_is_a_review_and_an_own_pr_is_work_in_pr(self):
        theirs, mine = f"{GH}/app/pull/20", f"{GH}/app/pull/21"
        self.answers[theirs] = {"url": theirs, "title": "Speed up reads", "labels": [], "author": {"login": "dev"}, "state": "OPEN"}
        self.answers[mine] = {"url": mine, "title": "Fix the race", "labels": [], "author": {"login": "me"}, "state": "OPEN"}
        got = self.fields(theirs)
        self.assertEqual((got["id"], got["kind"], got["stage"], got["priority"], got["source"], got["links"]),
                         ("rev-20", "review", "to-review", "P2", theirs, []))
        got = self.fields(mine)
        self.assertEqual((got["id"], got["kind"], got["stage"], got["source"], got["links"]),
                         ("ch-21", "fix", "pr", None, [mine]))

    def test_slack_thread_gets_a_placeholder_title_for_the_first_refresh(self):
        url = "https://example.slack.com/archives/C1/p2?thread_ts=1.2&cid=C1"
        got = self.fields(url)
        self.assertEqual((got["title"], got["kind"], got["priority"], got["stage"], got["source"]),
                         (newcard.PLACEHOLDER_TITLE, "fix", "P2", "backlog", "https://example.slack.com/archives/C1/p2"))
        self.assertEqual(got["id"], "slack-thread")
        self.assertEqual(self.calls, [])                               # the board cannot read Slack itself

    def test_a_source_that_a_card_has_names_that_card_and_other_urls_need_a_title(self):
        url = f"{GH}/app/issues/9"
        self.store.save(make_card(id="mine", links=[url + "/"]), None)
        self.assertEqual(self.fields(url), {"exists": "mine"})
        self.assertEqual(self.calls, [])
        for bad in ("https://example.com/page", "not a url", "javascript:alert(1)"):
            with self.assertRaises(ValueError):
                self.fields(bad)

    def test_id_taken_gets_a_suffix(self):
        url = f"{GH}/app/issues/8"
        self.answers[url] = {"url": url, "title": "T", "labels": []}
        self.store.save(make_card(id="ch-8"), None)
        self.assertEqual(self.fields(url)["id"], "ch-8-2")


if __name__ == "__main__":
    unittest.main()
