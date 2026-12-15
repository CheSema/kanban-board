import unittest

from kanban.pages import card_pages
from kanban.prstatus import PRStatus, PRStatusCache
from tests.helpers import make_card, temp_paths

PUB = "https://github.com/example-org/app/pull/3"
PRIV = "https://github.com/example-org/app-private/pull/4"


class PagesTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.prs = PRStatusCache(self.paths, run_gh=lambda a: "")
        for url in (PUB, PRIV):
            self.prs._entries[url] = PRStatus(url=url, state="OPEN", review="", checks="pass", fetched=0.0)

    def test_ci_is_the_report_page_of_the_pr(self):
        pages = card_pages(make_card(links=[PUB]), self.prs)
        self.assertEqual(pages["ci"], "https://ci.example.com/report.html?PR=3&sha=latest&name_0=PR")
        self.assertEqual(pages["files"], PUB + "/files")

    def test_a_repository_without_a_report_page_shows_the_checks_page(self):
        self.assertEqual(card_pages(make_card(links=[PRIV]), self.prs)["ci"], PRIV + "/checks")

    def test_no_pr_shows_the_card_page(self):
        self.assertEqual(card_pages(make_card(), self.prs)["ci"], "http://127.0.0.1:4747/card/test-card")


if __name__ == "__main__":
    unittest.main()
