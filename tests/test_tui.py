import unicodedata
import unittest
from pathlib import Path

from kanban.tui import TuiState, cell_text, display_width, parse_filter
from kanban.view import Filters

S1 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
S2 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def card(cid, sessions=(), kind="fix", stage="backlog"):
    return {"id": cid, "title": cid.upper(), "kind": kind, "stage": stage, "priority": "P1", "mtime_ns": "7",
            "sessions": list(sessions), "old_sessions": [], "waiting": None, "blocked_by": None, "next_step": "",
            "deadline": None, "deadline_red": False, "links": [], "suggestion": None, "approved": False}


def sess(sid, live=False, expired=False):
    return {"id": sid, "title": sid[:4], "role": "r", "live": live, "expired": expired, "dimmed": False,
            "last_activity": "2026-12-14T10:00:00Z", "cwd": "/w"}


def board():
    work = [{"stage": s, "collapsed": s == "deferred", "cards": []}
            for s in ("backlog", "investigate", "design", "code", "pr", "review", "merge-queue", "backports", "watch", "done",
                      "blocked", "deferred")]
    work[0]["cards"] = [card("a", [sess(S1, expired=True), sess(S2)]), card("b")]
    work[3]["cards"] = [card("c")]
    review = [{"stage": s, "collapsed": s == "deferred", "cards": []}
              for s in ("to-review", "reviewing", "findings-drafted", "posted", "done", "blocked", "deferred")]
    review[1]["cards"] = [card("r", kind="review", stage="reviewing")]
    return {"version": "v", "errors": [], "rows": [{"row": "work", "columns": work}, {"row": "review", "columns": review}],
            "unlinked": [{"session": sess(S1), "suggested_card": None}]}


class TuiStateTest(unittest.TestCase):
    def setUp(self):
        self.st = TuiState(board(), Path("/cards"))

    def test_starts_at_the_first_column_with_cards(self):
        b = board()
        b["rows"][0]["columns"].insert(0, {"stage": "new", "collapsed": False, "cards": []})
        st = TuiState(b, Path("/cards"))
        self.assertEqual(st.current_card()["id"], "a")

    def test_arrows_move_between_columns_and_cards(self):
        self.assertEqual(self.st.current_card()["id"], "a")
        self.st.handle_key("KEY_DOWN")
        self.assertEqual(self.st.current_card()["id"], "b")
        self.st.handle_key("KEY_DOWN")
        self.assertEqual(self.st.current_card()["id"], "b")      # clamped
        for _ in range(3):
            self.st.handle_key("KEY_RIGHT")
        self.assertEqual(self.st.current_card()["id"], "c")      # card index clamped to the new column
        self.st.handle_key("KEY_LEFT")
        self.assertIsNone(self.st.current_card())                # empty column

    def test_tab_switches_row(self):
        self.st.handle_key("\t")
        self.assertEqual(self.st.row, "review")
        self.st.handle_key("KEY_RIGHT")
        self.assertEqual(self.st.current_card()["id"], "r")

    def test_enter_opens_newest_current_session(self):
        self.assertEqual(self.st.handle_key("\n"), ("open", {"session_id": S2}))   # S1 is expired

    def test_enter_without_sessions_offers_a_new_session(self):
        self.st.handle_key("KEY_DOWN")                       # card "b" has no sessions
        kind, p = self.st.handle_key("\n")
        self.assertEqual(kind, "prompt")
        self.assertIn("No session", p["label"])
        self.assertEqual(p["then"]("y"), ("start", {"card": "b", "mtime_ns": "7"}))
        self.assertIsNone(p["then"](""))
        self.assertIsNone(p["then"]("n"))

    def test_n_starts_session(self):
        self.assertEqual(self.st.handle_key("n"), ("start", {"card": "a", "mtime_ns": "7"}))

    def test_m_prompts_then_moves(self):
        kind, p = self.st.handle_key("m")
        self.assertEqual(kind, "prompt")
        self.assertEqual(p["then"]("code"), ("move", {"card": "a", "stage": "code", "mtime_ns": "7"}))
        kind, p2 = p["then"]("blocked")
        self.assertEqual(kind, "prompt")
        self.assertEqual(p2["then"]("waits for #1"),
                         ("move", {"card": "a", "stage": "blocked", "blocked_by": "waits for #1", "mtime_ns": "7"}))

    def test_l_links_from_unlinked_list(self):
        kind, p = self.st.handle_key("l")
        self.assertEqual(kind, "prompt")
        self.assertEqual(p["then"]("1"), ("link", {"card": "a", "session_id": S1, "mtime_ns": "7"}))
        self.assertIsNone(p["then"]("9"))

    def test_edit_filter_quit(self):
        self.assertEqual(self.st.handle_key("e"), ("edit", {"path": "/cards/a.md"}))
        kind, p = self.st.handle_key("/")
        self.assertEqual(p["then"]("board"), ("filter", {"filters": Filters(text="board")}))
        self.assertEqual(self.st.handle_key("q"), ("quit", {}))

    def test_filter_expression_parsed(self):
        self.assertEqual(parse_filter("k:fix,security p:P0 mine s3 retries"),
                         Filters(kinds=frozenset({"fix", "security"}), priorities=frozenset({"P0"}), my_move=True,
                                 text="s3 retries"))
        self.assertEqual(parse_filter("  "), Filters())

    def test_unlinked_mode_keys(self):
        b = board()
        b["unlinked"] = [{"session": sess(S1), "suggested_card": None},
                         {"session": sess(S2), "suggested_card": "c"}]
        self.st.set_board(b)
        self.assertIsNone(self.st.handle_key("u"))
        self.assertEqual(self.st.mode, "unlinked")
        self.assertEqual(self.st.handle_key("\n"), ("open", {"session_id": S1}))
        self.st.handle_key("KEY_DOWN")
        self.assertEqual(self.st.handle_key("l"), ("link", {"card": "c", "session_id": S2}))
        self.st.handle_key("KEY_UP")
        kind, p = self.st.handle_key("l")
        self.assertEqual(p["then"]("b"), ("link", {"card": "b", "session_id": S1}))
        self.st.handle_key("u")
        self.assertEqual(self.st.mode, "board")

    def test_r_requests_refresh(self):
        self.assertEqual(self.st.handle_key("r"), ("refresh", {"card": "a"}))

    def test_show_mode_keys(self):
        b = board()
        b["rows"][0]["columns"][0]["cards"][0]["old_sessions"] = [sess("cccccccc-cccc-4ccc-8ccc-cccccccccccc")]
        self.st.set_board(b)
        self.assertIsNone(self.st.handle_key("s"))
        self.assertEqual(self.st.mode, "show")
        self.assertIsNone(self.st.handle_key("\n"))                        # first session (S1) is expired
        self.st.handle_key("KEY_DOWN")
        self.assertEqual(self.st.handle_key("\n"), ("open", {"session_id": S2}))
        self.st.handle_key("KEY_DOWN")
        self.assertEqual(self.st.handle_key("\n"), ("open", {"session_id": "cccccccc-cccc-4ccc-8ccc-cccccccccccc"}))
        self.assertEqual(self.st.handle_key("r"), ("refresh", {"card": "a"}))
        self.assertEqual(self.st.handle_key("e"), ("edit", {"path": "/cards/a.md"}))
        self.st.handle_key("\x1b")
        self.assertEqual(self.st.mode, "board")
        self.st.handle_key("KEY_DOWN")                                       # card b: no sessions
        self.st.handle_key("s")
        self.assertIsNone(self.st.handle_key("\n"))

    def test_selection_kept_after_refresh(self):
        self.st.handle_key("KEY_DOWN")
        b = board()
        b["rows"][0]["columns"][0]["cards"].reverse()
        self.st.set_board(b)
        self.assertEqual(self.st.current_card()["id"], "b")

    def test_cell_text_cut_by_display_width(self):
        for text in ("Настройка board", "漢字のテキストです", "ééééééééé"):
            out = cell_text(text, 8)
            self.assertEqual(display_width(out), 8, repr(out))
        self.assertEqual(cell_text("ab", 4), "ab  ")


if __name__ == "__main__":
    unittest.main()
