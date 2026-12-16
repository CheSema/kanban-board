import json
import subprocess
import unittest
from datetime import datetime, timezone
from pathlib import Path

from kanban import refresh_run
from kanban.app import App
from kanban.store import Store
from tests.helpers import make_card, temp_paths

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)


class Done:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


def answer(result="ok", is_error=False, cost=0.12):
    return json.dumps({"type": "result", "subtype": "success", "is_error": is_error, "result": result,
                       "total_cost_usd": cost})


class RefreshRunTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.store = Store(self.paths)
        self.workdir = self.paths.board_home / "work"
        self.workdir.mkdir()
        self.store.save(make_card(id="t", dir=str(self.workdir), updated="2026-12-14T11:00:00Z"), None)
        self.calls = []

    def run_with(self, fake):
        def run(argv, **kw):
            self.calls.append((argv, kw))
            return fake(argv, kw)
        return refresh_run.run_refresh(self.paths, self.store, "t", run=run, clock=lambda: NOW,
                                       find_claude=lambda: "/x/claude")

    def write_summary_as_refresher(self, kw):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {k: kw["env"][k] for k in ("KANBAN_REFRESH", "KANBAN_REFRESH_START",
                                                                     "KANBAN_REFRESH_CARD")}):
            App(self.paths, clock=lambda: NOW).act("summary", {"card": "t", "text": (
                "What: The retries hide a lost connection.\nOpen: The fix has no test yet.\nNext: Write the test")})

    def test_command_is_locked_down(self):
        argv = refresh_run.build_command("t", "/x/claude", Path("/m.json"), card_file="/cards/t.md", memory="note.md")
        self.assertIn("Read(//work/memory/note.md)", argv)             # the memory folder of the config
        self.assertEqual(argv[:2], ["/x/claude", "-p"])
        flags = argv[3:]
        for pair in (["--model", "sonnet"], ["--output-format", "json"], ["--max-budget-usd", "0.50"],
                     ["--permission-mode", "dontAsk"], ["--setting-sources", ""], ["--mcp-config", "/m.json"]):
            i = flags.index(pair[0])
            self.assertEqual(flags[i:i + 2], pair)
        self.assertIn("--no-session-persistence", flags)
        self.assertIn("--strict-mcp-config", flags)
        allowed = flags[flags.index("--allowedTools") + 1:]
        self.assertEqual(tuple(allowed), refresh_run.allowed_tools("t", "note.md", "/cards/t.md"))
        self.assertIn("Bash(board summary t:*)", allowed)
        self.assertNotIn("Bash(board summary:*)", allowed)
        self.assertIn("Read(//cards/t.md)", allowed)
        self.assertFalse([a for a in allowed if a.startswith("Bash(gh")], "no raw gh: it can contact any host")
        self.assertIn("Bash(board read t:*)", allowed)
        self.assertIn("Bash(board ci t:*)", allowed)
        self.assertIn("Bash(board fit t:*)", allowed)
        self.assertFalse([a for a in allowed if "/memory/**" in a], "only the card's own memory note")
        self.assertFalse([a for a in allowed if a.startswith("Read(//cards/**")])
        joined = " ".join(allowed)
        for forbidden in ("gh search", "gh api", "Write", "Edit", "board start", "board open", "board link",
                          "slack_search", "slack_send"):
            self.assertNotIn(forbidden, joined)
        self.assertIn("t", argv[2])                                  # the prompt names the card

    def test_env_marks_refresh_run(self):
        def fake(argv, kw):
            self.write_summary_as_refresher(kw)
            return Done(answer())
        self.run_with(fake)
        argv, kw = self.calls[0]
        self.assertEqual(kw["env"]["KANBAN_REFRESH"], "1")
        self.assertEqual(kw["env"]["KANBAN_REFRESH_CARD"], "t")
        self.assertEqual(kw["env"]["KANBAN_REFRESH_START"], "2026-12-14T12:00:00Z")
        self.assertEqual(kw["env"]["KANBAN_BOARD_HOME"], str(self.paths.board_home))
        self.assertTrue(kw["env"]["PATH"].startswith(f"{refresh_run.REPO}:"))
        # An empty folder: default read access inside the working directory must reach nothing.
        self.assertEqual(kw["cwd"], str(self.paths.cache_dir / "refresh-cwd"))
        self.assertEqual(list((self.paths.cache_dir / "refresh-cwd").iterdir()), [])
        self.assertEqual(kw["timeout"], 600)

    def test_parses_success_and_cost(self):
        def fake(argv, kw):
            self.write_summary_as_refresher(kw)
            return Done(answer(cost=0.12))
        result = self.run_with(fake)
        self.assertTrue(result.ok, result)
        self.assertEqual(result.cost_usd, 0.12)
        self.assertEqual(self.store.load("t")[0].summary_by, "refresher")

    def test_timeout_is_failure(self):
        def fake(argv, kw):
            raise subprocess.TimeoutExpired(argv, 600)
        result = self.run_with(fake)
        self.assertEqual((result.ok, result.detail), (False, "failed: timeout after 600 s"))

    def test_run_with_refused_board_write_records_failure(self):
        before = (self.paths.cards_dir / "t.md").read_text(encoding="utf-8")
        result = self.run_with(lambda argv, kw: Done(answer("board: stage 'nope' is not a stage", is_error=True)))
        self.assertFalse(result.ok)
        self.assertIn("board: stage 'nope'", result.detail)
        self.assertEqual((self.paths.cards_dir / "t.md").read_text(encoding="utf-8"), before)

    def test_no_summary_written_is_failure(self):
        result = self.run_with(lambda argv, kw: Done(answer("I looked around.")))
        self.assertFalse(result.ok)
        self.assertIn("no summary", result.detail)

    def test_card_changed_during_run_is_stopped(self):
        def fake(argv, kw):
            App(self.paths, clock=lambda: datetime(2026, 12, 14, 12, 3, tzinfo=timezone.utc)).act(
                "wait", {"card": "t", "text": "user changed it"})
            return Done(answer("STOPPED"))
        result = self.run_with(fake)
        self.assertEqual((result.ok, result.detail), (False, "stopped: card changed during the refresh"))

    def test_failure_names_the_refused_command(self):
        out = json.dumps({"is_error": False, "result": "done", "total_cost_usd": 0.1, "permission_denials": [
            {"tool_name": "Bash", "tool_input": {"command": "gh pr view 1 | tail -5"}}]})
        result = self.run_with(lambda argv, kw: Done(out))
        self.assertFalse(result.ok)
        self.assertIn("refused: Bash gh pr view 1 | tail -5", result.detail)

    def write_interests(self):
        self.paths.review_interests.write_text(json.dumps({
            "login": "someone", "expert": ["comp-mergetree", "comp-replication"], "interested": ["comp-memory"]}),
            encoding="utf-8")

    def test_review_card_prompt_asks_for_the_fit(self):
        self.write_interests()
        self.store.save(make_card(id="r", kind="review", stage="new", source="https://github.com/example-org/app/pull/5"),
                        None)
        self.calls = []
        refresh_run.run_refresh(self.paths, self.store, "r", run=lambda argv, **kw: self.calls.append(argv) or Done("x"),
                                clock=lambda: NOW, find_claude=lambda: "/x/claude")
        prompt = self.calls[0][2]
        for text in ("board fit r ", "board read r <pr-url> files", "`someone`", "comp-mergetree, comp-replication",
                     "comp-memory", "`must`", "`best`", "`ok`", "`no`",
                     "`What: ", "`Size: ", "`Decide: ", "`Next: "):          # a review card has its own summary shape
            self.assertIn(text, prompt)
        self.assertNotIn("`Open: ", prompt)
        self.assertNotIn("board fit", refresh_run.build_prompt("t", "/cards/t.md"))   # work cards: no fit

    def test_review_card_needs_the_interests_file(self):
        self.store.save(make_card(id="r", kind="review", stage="new"), None)
        result = refresh_run.run_refresh(self.paths, self.store, "r", run=lambda argv, **kw: self.fail("ran"),
                                         clock=lambda: NOW, find_claude=lambda: "/x/claude")
        self.assertFalse(result.ok)
        self.assertIn("review-interests.json", result.detail)

    def test_prompt_defines_pr_and_review_by_whose_move_it_is(self):
        prompt = refresh_run.build_prompt("t", "/cards/t.md")
        self.assertIn("never move a card into or out of `new` or `taken`", prompt)
        self.assertIn("merge-queue (", prompt)
        self.assertIn("If the card's title is exactly `Slack thread`", prompt)
        self.assertIn("findings-drafted, posted, merge-queue (", prompt)
        for text in ("left on open PRs", "pr (the user's move", "review (the reviewers' move",
                     "Move pr -> review when that line says nothing is left"):
            self.assertIn(text, prompt)

    def test_prompt_asks_for_a_short_summary_with_a_next_line(self):
        prompt = refresh_run.build_prompt("t", "/cards/t.md")
        for text in ("`What: ", "`Done: ", "`Open: ", "`Next: ", "at most 450 characters", "each on its own line",
                     "never by URL", "commit hashes", "notes about this run", "The board checks the text",
                     "do not rewrite the body"):
            self.assertIn(text, prompt)
        self.assertNotIn("`Size: ", prompt)                                  # the shape of a review card only

    def test_prompt_states_the_tool_rules(self):
        prompt = refresh_run.build_prompt("t", "/cards/t.md")
        for rule in ("Read tool", "no pipes", "never `cat`", "Never stop to ask", "always end with `board summary"):
            self.assertIn(rule, prompt)

    def test_budget_failure_names_the_subtype(self):
        out = json.dumps({"type": "result", "subtype": "error_max_budget_usd", "is_error": True, "total_cost_usd": 0.5})
        result = self.run_with(lambda argv, kw: Done(out))
        self.assertIn("error_max_budget_usd", result.detail)

    def test_bad_output_is_failure(self):
        result = self.run_with(lambda argv, kw: Done("not json", "Error: auth expired", 1))
        self.assertFalse(result.ok)
        self.assertIn("auth expired", result.detail)


if __name__ == "__main__":
    unittest.main()
