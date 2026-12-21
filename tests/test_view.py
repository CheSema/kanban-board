import json
import os
import time
import unittest
from datetime import datetime, timedelta, timezone

from kanban import view
from kanban.live import LiveRegistry
from kanban.model import CardError
from kanban.prstatus import PRStatusCache
from kanban.sessions import SessionInfo
from kanban.store import LoadResult
from tests.helpers import make_card, make_session, temp_paths

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
PR1 = "https://github.com/example-org/app/pull/1"


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def info(n, days_ago=0.0, prs=(), title=None):
    s = make_session(n)
    return SessionInfo(id=s.id, cwd="/w", title=title or f"Info {n}", pr_urls=frozenset(prs),
                       last_activity=(NOW - timedelta(days=days_ago)).timestamp(), path=None)


class ViewTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.alive = set()
        self.reg = LiveRegistry(self.paths, pid_alive=lambda pid: pid in self.alive)
        self.prs = PRStatusCache(self.paths, run_gh=lambda a: "")

    def build(self, cards, sessions=(), filters=view.Filters(), errors=(), bad_lines=0):
        loaded = LoadResult(cards=[(c, 1) for c in cards], errors=list(errors))
        return view.build(loaded, {s.id: s for s in sessions}, self.reg, self.prs, filters, NOW, bad_lines)

    def column(self, board, row, stage):
        r = next(r for r in board["rows"] if r["row"] == row)
        return next(c for c in r["columns"] if c["stage"] == stage)

    def ids(self, board, row, stage):
        return [c["id"] for c in self.column(board, row, stage)["cards"]]

    def test_column_order_per_row(self):
        b = self.build([])
        self.assertEqual([c["stage"] for c in b["rows"][0]["columns"]],
                         ["new", "backlog", "investigate", "design", "code", "pr", "review", "merge-queue", "backports", "watch", "done",
                          "blocked", "deferred"])
        self.assertEqual([c["stage"] for c in b["rows"][1]["columns"]],
                         ["new", "to-review", "reviewing", "findings-drafted", "posted", "merge-queue", "done", "taken", "blocked", "deferred"])
        self.assertTrue(self.column(b, "work", "deferred")["collapsed"])
        self.assertFalse(self.column(b, "work", "blocked")["collapsed"])

    def test_sort_priority_then_updated(self):
        cards = [make_card(id="a", priority="P1", updated="2026-12-13T00:00:00Z"),
                 make_card(id="b", priority="P0", updated="2026-12-01T00:00:00Z"),
                 make_card(id="c", priority="P1", updated="2026-12-14T00:00:00Z")]
        self.assertEqual(self.ids(self.build(cards), "work", "backlog"), ["b", "c", "a"])

    def test_done_hides_older_than_14_days(self):
        cards = [make_card(id="new", stage="done", updated=iso(NOW - timedelta(days=13))),
                 make_card(id="old", stage="done", updated=iso(NOW - timedelta(days=15)))]
        self.assertEqual(self.ids(self.build(cards), "work", "done"), ["new"])

    def test_deadline_red_at_3_days(self):
        cards = [make_card(id="r", deadline="2026-12-17"), make_card(id="g", deadline="2026-12-18")]
        got = {c["id"]: c["deadline_red"] for c in self.column(self.build(cards), "work", "backlog")["cards"]}
        self.assertEqual(got, {"r": True, "g": False})

    def test_waiting_days(self):
        card = make_card(waiting_for="CI on #1", waiting_since="2026-12-11")
        c = self.column(self.build([card]), "work", "backlog")["cards"][0]
        self.assertEqual(c["waiting"], {"for": "CI on #1", "days": 3})

    def test_my_move_weight_kind_and_move_order(self):
        pr = "https://github.com/example-org/app-private/pull/7"
        cards = [make_card(id="feat-p0", kind="feature", priority="P0", stage="code"),
                 make_card(id="sec-p1", kind="security", priority="P1", stage="new"),
                 make_card(id="fix-p1-work", kind="fix", priority="P1", stage="code", updated="2026-12-14T11:00:00Z"),
                 make_card(id="fix-p1-triage", kind="fix", priority="P1", stage="new", updated="2026-12-14T10:00:00Z"),
                 make_card(id="rev-p1", kind="review", priority="P1", stage="new", source=pr)]
        moves = self.build(cards)["my_move"]
        self.assertEqual([m["id"] for m in moves], ["sec-p1", "feat-p0", "rev-p1", "fix-p1-triage", "fix-p1-work"])
        self.assertEqual([m["weight"] for m in moves], [110, 100, 90, 90, 90])
        self.assertEqual(moves[2]["action"], "Review private#7")   # someone waits for you before triage and work
        # In a column, priority comes first and the kind only breaks ties.
        b = self.build([make_card(id="f0", kind="feature", priority="P0"), make_card(id="s1", kind="security", priority="P1"),
                        make_card(id="x1", kind="fix", priority="P1")])
        self.assertEqual(self.ids(b, "work", "backlog"), ["f0", "s1", "x1"])

    def test_session_state_is_on_the_session_and_a_waiting_session_is_my_move(self):
        from kanban.model import SessionLink
        def card(card_id, stage, sid, **kw):
            link = SessionLink(id=sid, title="t", role="fix the test", current=kw.pop("current", True), linked="")
            return make_card(id=card_id, stage=stage, sessions=[link], **kw)
        a, b, c, d = (f"{ch * 8}-{ch * 4}-4{ch * 3}-8{ch * 3}-{ch * 12}" for ch in "abcd")
        cards = [card("waits", "code", a, waiting_for="CI"),        # the card waits for CI, but its session asks
                 card("works", "code", b, waiting_for="CI"),
                 card("old", "code", c, waiting_for="CI", current=False),
                 card("finished", "done", d)]
        loaded = LoadResult(cards=[(x, 1) for x in cards], errors=[])
        states = {a: "waits", b: "working", c: "waits", d: "waits"}
        board = view.build(loaded, {}, self.reg, self.prs, view.Filters(), NOW, states=states)
        by_id = {x["id"]: x for x in self.column(board, "work", "code")["cards"]}
        self.assertEqual(by_id["waits"]["sessions"][0]["state"], "waits")
        self.assertEqual(by_id["works"]["sessions"][0]["state"], "working")
        # Only a current session of a card that is not finished asks for the user.
        self.assertEqual([(m["id"], m["action"]) for m in board["my_move"]],
                         [("waits", "Answer the session: fix the test")])
        again = view.build(loaded, {}, self.reg, self.prs, view.Filters(), NOW, states=dict(states, **{b: "idle"}))
        self.assertNotEqual(board["version"], again["version"])     # a new state redraws the page
        plain = view.build(loaded, {}, self.reg, self.prs, view.Filters(), NOW)
        self.assertEqual(self.column(plain, "work", "code")["cards"][0]["sessions"][0]["state"], "")
        self.assertEqual(plain["my_move"], [])

    def test_my_move_filter(self):
        cards = [make_card(id="mine", stage="code"), make_card(id="later"),
                 make_card(id="wait", stage="code", waiting_for="x", waiting_since="2026-12-14"),
                 make_card(id="blk", stage="blocked", blocked_by="x", resume_stage="code")]
        b = self.build(cards, filters=view.Filters(my_move=True))
        self.assertEqual(self.ids(b, "work", "code"), ["mine"])
        self.assertEqual(self.ids(b, "work", "backlog"), [])   # not started: not a move now
        self.assertEqual(self.ids(b, "work", "blocked"), [])

    def test_my_move_rules_and_reasons(self):
        from kanban.prstatus import PRStatus, failing_key
        pr = lambda n: f"https://github.com/example-org/app/pull/{n}"
        st = {
            1: PRStatus(url=pr(1), state="OPEN", review="", checks="fail", fetched=0.0, head="h1", checks_failed=2),
            2: PRStatus(url=pr(2), state="OPEN", review="", checks="fail", fetched=0.0, head="h2", checks_failed=1),
            3: PRStatus(url=pr(3), state="OPEN", review="APPROVED", checks="pass", fetched=0.0),
            4: PRStatus(url=pr(4), state="OPEN", review="CHANGES_REQUESTED", checks="pass", fetched=0.0),
            5: PRStatus(url=pr(5), state="OPEN", review="", checks="pending", fetched=0.0),
            6: PRStatus(url=pr(6), state="MERGED", review="APPROVED", checks="pass", fetched=0.0),
        }
        for n, s in st.items():
            self.prs._entries[pr(n)] = s
        unrelated = failing_key([st[2]])
        cards = [
            make_card(id="ci", stage="pr", links=[pr(1)], priority="P2"),
            make_card(id="ci-unrel", stage="pr", links=[pr(2)], ci_verdict="unrelated", ci_head=unrelated),
            make_card(id="merge", stage="pr", links=[pr(3)], priority="P0"),
            make_card(id="changes", stage="pr", links=[pr(4)]),
            make_card(id="running", stage="pr", links=[pr(5)]),
            make_card(id="merged", stage="pr", links=[pr(6)]),
            make_card(id="triage", stage="new"),
            make_card(id="inv", stage="investigate", body="Reproduce on master\n"),
            make_card(id="watch", stage="watch"),
            make_card(id="wrev", stage="review"),
            make_card(id="req", kind="review", stage="new", priority="P1"),
            make_card(id="sugg", kind="review", stage="new", origin="suggested"),
            make_card(id="drafted", kind="review", stage="findings-drafted"),
            make_card(id="posted", kind="review", stage="posted"),
        ]
        moves = {m["id"]: m["action"] for m in self.build(cards)["my_move"]}
        self.assertEqual(moves, {
            "ci": "Check the CI failure on #1", "merge": "Merge #3, or open its sync PR",
            "changes": "Address the requested changes on #4", "merged": "Create the backports",
            "triage": "Triage: set kind, priority and stage", "inv": "Reproduce on master",
            "req": "Review the PR", "drafted": "Post the findings on the PR"})
        order = [m["id"] for m in self.build(cards)["my_move"]]
        self.assertEqual((order[0], order[-1]), ("merge", "ci"))   # by weight: P0 first, P2 last
        b = self.build(cards, filters=view.Filters(my_move=True, kinds=frozenset({"review"})))
        self.assertEqual([m["id"] for m in b["my_move"]], ["req", "drafted"])   # the other filters apply
        self.assertEqual(self.ids(b, "review", "new"), ["req"])

    def test_my_move_for_pr_cards_follows_the_left_line(self):
        from kanban.prstatus import PRStatus
        pr = lambda n: f"https://github.com/example-org/app/pull/{n}"
        base = dict(state="OPEN", review="", checks="pass", fetched=0.0, head="h", bot_threads=0, human_threads=0,
                    open_threads=0)
        st = {7: dict(bot_threads=3, open_threads=3), 8: dict(human_threads=1, open_threads=1),
              9: dict(checks="fail", checks_failed=1, bot_threads=2, open_threads=2),
              10: dict(review="APPROVED", in_queue=True, queue_position=4),
              11: dict(review="APPROVED", open_threads=2),          # answered by the user: reviewers must resolve
              12: dict(changes_by=["dave"])}
        for n, extra in st.items():
            self.prs._entries[pr(n)] = PRStatus(url=pr(n), **dict(base, **extra))
        cards = [make_card(id=f"c{n}", stage="pr", links=[pr(n)]) for n in st]
        moves = {m["id"]: m["action"] for m in self.build(cards)["my_move"]}
        self.assertEqual(moves, {"c7": "Answer 3 bot threads on #7", "c8": "Answer 1 review thread on #8",
                                 "c9": "Check the CI failure on #9 (and 1 more)",
                                 "c12": "Address the changes dave requested on #12"})

    def test_text_filter_matches_body_and_links(self):
        cards = [make_card(id="a", body="Fix Настройка\n"), make_card(id="b", links=[PR1]), make_card(id="c")]
        self.assertEqual(self.ids(self.build(cards, filters=view.Filters(text="настройка")), "work", "backlog"), ["a"])
        self.assertEqual(self.ids(self.build(cards, filters=view.Filters(text="pull/1")), "work", "backlog"), ["b"])

    def test_session_live_expired_dimmed(self):
        s1, s2, s3 = make_session(1), make_session(2), make_session(3)
        (self.paths.claude_sessions_dir / "100.json").write_text(json.dumps({"pid": 100, "sessionId": s1.id}))
        self.alive.add(100)
        card = make_card(sessions=[s1, s2, s3])
        b = self.build([card], sessions=[info(1, days_ago=20), info(2, days_ago=20)])
        got = {s["id"]: (s["live"], s["expired"], s["dimmed"]) for s in
               self.column(b, "work", "backlog")["cards"][0]["sessions"]}
        self.assertEqual(got, {s1.id: (True, False, False), s2.id: (False, False, True), s3.id: (False, True, False)})
        self.assertEqual(self.column(b, "work", "backlog")["cards"][0]["sessions"][0]["id"], s1.id)  # live first

    def test_session_shows_its_name_before_the_generated_title(self):
        named = SessionInfo(**{**info(1).__dict__, "name": "test-card: fix"})
        card = make_card(sessions=[make_session(1), make_session(2)])
        c = self.column(self.build([card], sessions=[named, info(2)]), "work", "backlog")["cards"][0]
        self.assertEqual({s["id"]: s["title"] for s in c["sessions"]},
                         {make_session(1).id: "test-card: fix", make_session(2).id: "Info 2"})

    def test_old_sessions_split(self):
        card = make_card(sessions=[make_session(1), make_session(2, current=False)])
        c = self.column(self.build([card]), "work", "backlog")["cards"][0]
        self.assertEqual([s["id"] for s in c["sessions"]], [make_session(1).id])
        self.assertEqual([s["id"] for s in c["old_sessions"]], [make_session(2).id])

    def test_unlinked_with_pr_suggestion(self):
        cards = [make_card(id="has-pr", links=[PR1 + "/"], sessions=[make_session(1)])]
        sessions = [info(1), info(2, days_ago=1, prs=[PR1]), info(3, days_ago=2), info(4, days_ago=30)]
        u = self.build(cards, sessions=sessions)["unlinked"]
        self.assertEqual([(x["session"]["id"], x["suggested_card"]) for x in u],
                         [(make_session(2).id, "has-pr"), (make_session(3).id, None)])

    def test_malformed_card_listed_in_errors(self):
        b = self.build([make_card(id="good")], errors=[CardError("broken", "bad TOML")], bad_lines=2)
        self.assertEqual(self.ids(b, "work", "backlog"), ["good"])
        self.assertIn({"card": "broken", "message": "bad TOML"}, b["errors"])
        self.assertIn({"card": "", "message": "2 unreadable session lines"}, b["errors"])

    def test_next_step_and_suggestion(self):
        from kanban.prstatus import PRStatus
        self.prs._entries[PR1] = PRStatus(url=PR1, state="MERGED", review="APPROVED", checks="pass", fetched=0.0)
        card = make_card(stage="review", links=[PR1], body="\n- [ ] Merge the sync PR\nmore\n")
        c = self.column(self.build([card]), "work", "review")["cards"][0]
        self.assertEqual(c["next_step"], "Merge the sync PR")
        self.assertEqual(c["suggestion"], {"stage": "backports", "reason": "all PRs merged", "auto": True})
        self.assertTrue(c["approved"])
        self.assertEqual(c["links"][0]["pr"]["state"], "MERGED")

    def test_stale_records_are_one_error_line(self):
        from kanban.live import LiveRecord
        for n in (1, 2):
            self.reg.start(LiveRecord(session_id=make_session(n).id, cwd="/x", iterm_session_id=f"t{n}", pid=900 + n,
                                      started=""))
        stale = [e for e in self.build([])["errors"] if "stale" in e["message"]]
        self.assertEqual(len(stale), 1)
        self.assertIn("2 stale live records", stale[0]["message"])

    def test_version_changes_when_card_changes(self):
        a = self.build([make_card()])["version"]
        loaded = LoadResult(cards=[(make_card(), 2)], errors=[])
        b = view.build(loaded, {}, self.reg, self.prs, view.Filters(), NOW)["version"]
        self.assertNotEqual(a, b)
        self.assertEqual(a, self.build([make_card()])["version"])

    def test_version_ignores_activity_within_a_minute(self):
        a = self.build([make_card()], sessions=[info(1, days_ago=0)])["version"]
        moved = info(1, days_ago=0)
        moved = SessionInfo(**{**moved.__dict__, "last_activity": moved.last_activity + 1})
        self.assertEqual(a, self.build([make_card()], sessions=[moved])["version"])
        within = SessionInfo(**{**moved.__dict__, "last_activity": moved.last_activity + 300})
        self.assertEqual(a, self.build([make_card()], sessions=[within])["version"])   # same 10-minute step
        later = SessionInfo(**{**moved.__dict__, "last_activity": moved.last_activity + 700})
        self.assertNotEqual(a, self.build([make_card()], sessions=[later])["version"])

    def test_source_label_and_summary_fields(self):
        cases = {"https://github.com/example-org/incidents/issues/1001": "INC 1001",
                 "https://github.com/example-org/escalations/issues/1002": "ESC 1002",
                 "https://github.com/example-org/app/issues/100004": "#100004",
                 "https://github.com/example-org/app-private/issues/1003": "private#1003",
                 "https://github.com/example-org/app-private/pull/1004": "private#1004",
                 "https://example.slack.com/archives/C0000000000/p1000000000000000": "Slack"}
        for url, label in cases.items():
            card = make_card(source=url, summary="Где мы\nnext", summary_updated="2026-12-14T11:00:00Z",
                             summary_by="refresher")
            c = self.column(self.build([card]), "work", "backlog")["cards"][0]
            self.assertEqual((c["source"], c["source_label"]), (url, label))
            self.assertEqual((c["summary"], c["summary_by"], c["summary_stale"]), ("Где мы\nnext", "refresher", False))

    def test_source_label_not_spoofed_by_lookalike_host(self):
        from kanban.refs import source_label
        self.assertEqual(source_label("https://evilslack.com/archives/x"), "evilslack.com")
        self.assertEqual(source_label("https://slack.com/x"), "Slack")
        self.assertEqual(source_label("https://example.slack.com/archives/x"), "Slack")

    def test_summary_stale_after_24h(self):
        card = make_card(summary="s", summary_updated="2026-12-13T11:59:00Z", summary_by="session")
        self.assertTrue(self.column(self.build([card]), "work", "backlog")["cards"][0]["summary_stale"])

    def test_refresh_status_attached(self):
        refresh = {"running": None, "queue": 1, "runs_today": 3, "limit": 60, "next_pass": "x",
                   "cards": {"test-card": {"state": "queued", "detail": "", "reason": "on request"}}}
        loaded = LoadResult(cards=[(make_card(), 1)], errors=[])
        b = view.build(loaded, {}, self.reg, self.prs, view.Filters(), NOW, refresh=refresh)
        self.assertEqual(b["refresher"], {"running": None, "queue": 1, "runs_today": 3, "limit": 60, "next_pass": "x"})
        self.assertEqual(self.column(b, "work", "backlog")["cards"][0]["refresh"]["state"], "queued")

    def test_version_ignores_pr_recheck_without_change(self):
        from kanban.prstatus import PRStatus
        self.prs._entries[PR1] = PRStatus(url=PR1, state="OPEN", review="", checks="pass", fetched=100.0)
        a = self.build([make_card(links=[PR1])])["version"]
        self.prs._entries[PR1] = PRStatus(url=PR1, state="OPEN", review="", checks="pass", fetched=800.0)
        self.assertEqual(a, self.build([make_card(links=[PR1])])["version"])
        self.prs._entries[PR1] = PRStatus(url=PR1, state="OPEN", review="", checks="fail", fetched=900.0)
        self.assertNotEqual(a, self.build([make_card(links=[PR1])])["version"])

    def ci_card(self, statuses, **kw):
        from kanban.prstatus import PRStatus
        links = []
        for n, (checks, extra) in enumerate(statuses, start=1):
            url = f"https://github.com/example-org/app/pull/{n}"
            links.append(url)
            fields = dict(url=url, state="OPEN", review="", checks=checks, fetched=0.0, head=f"h{n}",
                          checks_total=10, checks_pending=0, checks_failed=0)
            fields.update(extra)
            self.prs._entries[url] = PRStatus(**fields)
        card = make_card(stage="pr", links=links, **kw)
        return self.column(self.build([card]), "work", "pr")["cards"][0]["ci"]

    def test_ci_running_counts(self):
        ci = self.ci_card([("pending", {"checks_pending": 4, "checks_total": 52})])
        self.assertEqual((ci["state"], ci["text"]), ("running", "CI running — 4 of 52 checks still running"))
        self.assertEqual(self.ci_card([("pending", {"checks_total": 0})])["text"], "CI running")   # counts not known yet

    def test_ci_failed_not_checked(self):
        ci = self.ci_card([("fail", {"checks_failed": 3})])
        self.assertEqual((ci["state"], ci["verdict"], ci["text"]), ("failed", None, "CI failed: not checked yet — 3 checks"))
        self.assertEqual(self.ci_card([("fail", {"checks_failed": 0})])["text"], "CI failed: not checked yet")

    def test_ci_failed_with_verdict(self):
        ci = self.ci_card([("fail", {"checks_failed": 1})], ci_verdict="unrelated", ci_note="05315 flaky on master",
                          ci_head="h1:1")
        self.assertEqual((ci["verdict"], ci["text"]), ("unrelated", "CI failed: unrelated — 05315 flaky on master"))

    def test_verdict_dropped_when_more_checks_fail_and_running_shown(self):
        ci = self.ci_card([("fail", {"checks_failed": 3, "checks_pending": 5})], ci_verdict="unrelated", ci_note="flaky",
                          ci_head="h1:1")
        self.assertIsNone(ci["verdict"])                                  # judged at 1 failure, now 3
        self.assertEqual(ci["text"], "CI failed: not checked yet — 3 checks (5 still running)")
        ci = self.ci_card([("fail", {"checks_failed": 1})], ci_verdict="unrelated", ci_note="flaky", ci_head="h1:1")
        self.assertEqual(ci["verdict"], "unrelated")

    def test_column_count_shows_matching_of_total_when_filtered(self):
        cards = [make_card(id="a", kind="crash"), make_card(id="b"), make_card(id="c"),
                 make_card(id="old", stage="done", updated="2026-01-01T00:00:00Z")]   # long done: not on the board
        self.assertEqual(self.column(self.build(cards), "work", "backlog")["count"], "3")
        self.assertEqual(self.column(self.build(cards), "work", "done")["count"], "0")
        b = self.build(cards, filters=view.Filters(kinds=frozenset({"crash"})))
        self.assertEqual(self.column(b, "work", "backlog")["count"], "1 / 3")
        self.assertEqual(self.column(b, "work", "pr")["count"], "0 / 0")

    def test_review_new_column_sorted_by_fit_then_priority(self):
        def review(cid, prio, fit=None, why=None):
            return make_card(id=cid, kind="review", stage="new", priority=prio, fit=fit, fit_why=why)
        cards = [review("r-none", "P1"), review("r-no", "P1", "no", "other area"), review("r-ok", "P4", "ok", "small"),
                 review("r-best", "P4", "best", "MergeTree core"), review("r-must-p3", "P3", "must", "requested"),
                 review("r-must-p1", "P1", "must", "requested")]
        b = self.build(cards)
        self.assertEqual(self.ids(b, "review", "new"), ["r-must-p1", "r-must-p3", "r-best", "r-ok", "r-none", "r-no"])
        first = self.column(b, "review", "new")["cards"][0]
        self.assertEqual((first["fit"], first["fit_why"]), ("must", "requested"))

    def test_left_line_on_work_cards_with_open_prs(self):
        ci = self.ci_card([("fail", {"checks_failed": 2, "bot_threads": 1, "human_threads": 0})])   # builds the card
        card = self.column(self.build([make_card(stage="pr", links=["https://github.com/example-org/app/pull/1"])]),
                           "work", "pr")["cards"][0]
        self.assertEqual(card["left"]["items"], ["fix CI: 2 failed, not judged", "answer 1 bot thread"])
        self.assertEqual(card["suggestion"], None)                    # stage pr with work left: no move
        review = make_card(id="r", kind="review", stage="reviewing", links=["https://github.com/example-org/app/pull/1"])
        self.assertIsNone(self.column(self.build([review]), "review", "reviewing")["cards"][0]["left"])   # not the user's PR

    def test_sync_pr_follows_its_public_pr_in_the_links(self):
        from kanban.prstatus import PRStatus
        public = "https://github.com/example-org/app/pull/100001"
        sync = "https://github.com/example-org/app-private/pull/50001"
        other = "https://github.com/example-org/app/pull/5"
        for url, head in ((public, "fix"), (sync, "sync/pr/100001"), (other, "x")):
            self.prs._entries[url] = PRStatus(url=url, state="OPEN", review="", checks="pass", fetched=0.0, head="h",
                                              head_ref=head, bot_threads=0, human_threads=0)
        card = self.column(self.build([make_card(stage="pr", links=[sync, other, public])]), "work", "pr")["cards"][0]
        self.assertEqual([(l["url"], l["sync_of"]) for l in card["links"]],
                         [(other, None), (public, None), (sync, public)])
        self.assertEqual(card["links"][0]["pr"]["label"], "open")

    def test_security_review_cards_marked_and_in_the_security_filter(self):
        from kanban.prstatus import PRStatus
        pr = "https://github.com/example-org/app-private/pull/50002"
        self.prs._entries[pr] = PRStatus(url=pr, state="OPEN", review="", checks="pass", fetched=0.0,
                                         labels=["security", "sec-high"])
        cards = [make_card(id="r-sec", kind="review", stage="new", source=pr),
                 make_card(id="r-other", kind="review", stage="new"), make_card(id="s", kind="security")]
        b = self.build(cards)
        self.assertEqual({c["id"]: c["security"] for c in self.column(b, "review", "new")["cards"]},
                         {"r-sec": True, "r-other": False})
        f = self.build(cards, filters=view.Filters(kinds=frozenset({"security"})))
        self.assertEqual(self.ids(f, "review", "new"), ["r-sec"])
        self.assertEqual(self.ids(f, "work", "backlog"), ["s"])
        # A PR without a security label that is also on one of the user's security cards.
        fix = "https://github.com/example-org/app/pull/100002"
        cards = [make_card(id="sec1", kind="security", links=[fix]),
                 make_card(id="r-fix", kind="review", stage="new", source=fix + "/")]
        self.assertTrue(self.column(self.build(cards), "review", "new")["cards"][0]["security"])
        # Only reviews get the marker: a work card that shares a PR with a security card keeps its own kind.
        cards.append(make_card(id="follow-up", kind="fix", stage="code", links=[fix]))
        b = self.build(cards)
        self.assertFalse(self.column(b, "work", "code")["cards"][0]["security"])
        f = self.build(cards, filters=view.Filters(kinds=frozenset({"security"})))
        self.assertEqual(self.ids(f, "work", "code"), [])

    def test_status_block_next_line_and_related_links(self):
        from kanban.prstatus import PRStatus
        pr = "https://github.com/example-org/app/pull/1"
        issue = "https://github.com/example-org/app/issues/7"
        report = "https://example.com/ci/report.html?PR=1"
        self.prs._entries[pr] = PRStatus(url=pr, state="OPEN", review="", checks="fail", fetched=0.0, head="h",
                                         checks_failed=2, checks_total=10, bot_threads=1, human_threads=0, open_threads=1)
        card = make_card(stage="pr", links=[issue, pr, report], source="https://github.com/example-org/app/issues/5",
                         waiting_for="CI re-run", waiting_since="2026-12-13", body="Re-run the 2 failed jobs\nnotes\n",
                         summary="#1 is open.\nLater: follow-up PR.",
                         summary_updated="2026-12-14T11:00:00Z", summary_by="refresher")
        c = self.column(self.build([card]), "work", "pr")["cards"][0]
        # One track for the PR: its steps in order, each with whose move it is.
        self.assertEqual([(r["label"], [(p["pr"], p["text"], p["tone"]) for p in r["parts"]]) for r in c["status"]], [
            ("#1", [("CI", "2 failed, not judged", "todo"), ("Bot", "1 to answer", "todo"), ("Human", "no reviewer yet", "wait")]),
            ("Waiting", [("", "1 d · CI re-run", "wait")])])
        self.assertEqual(c["status"][0]["url"], pr)
        self.assertEqual(c["next_step"], "Re-run the 2 failed jobs")
        self.assertEqual([(l["url"], l["related"]) for l in c["links"]], [(issue, True), (pr, False), (report, True)])
        plain = make_card(id="plain", stage="blocked", resume_stage="code", blocked_by="the 26.8 release",
                          body="- [ ] Write the fix\n")
        p = self.column(self.build([plain]), "work", "blocked")["cards"][0]
        self.assertEqual(p["next_step"], "Write the fix")
        self.assertEqual([(r["label"], r["parts"][0]["text"], r["parts"][0]["tone"]) for r in p["status"]],
                         [("Blocked", "the 26.8 release", "todo")])
        review = make_card(id="r", kind="review", stage="reviewing", links=[pr])   # someone else's PR: its CI only
        r = self.column(self.build([review]), "review", "reviewing")["cards"][0]
        self.assertEqual([(x["label"], x["parts"][0]["text"], x["parts"][0]["tone"]) for x in r["status"]],
                         [("CI", "failed: not checked yet — 2 checks", "wait")])     # the author's job, not the user's

    def backport_board(self, entries, stage="backports"):
        from kanban.backports import BackportCache
        from kanban.prstatus import PRStatus
        pub, priv = "https://github.com/example-org/app/pull/100", "https://github.com/example-org/app-private/pull/50"
        for url, head in ((pub, "fix"), (priv, "sync/pr/100")):
            self.prs._entries[url] = PRStatus(url=url, state="MERGED", review="APPROVED", checks="pass", fetched=0.0,
                                              head_ref=head)
        cache = BackportCache(self.paths, run_gh=lambda a: "[]")
        entry = lambda n, kind, rel, state="OPEN", checks="none", failed=0, pending=0, total=0, repo="app": {
            "url": f"https://github.com/example-org/{repo}/pull/{n}", "number": n, "kind": kind, "release": rel,
            "state": state, "checks": checks, "failed": failed, "pending": pending, "total": total}
        cache._entries = {url: {"fetched": 0.0, "prs": [entry(*e[:3], **e[3]) for e in prs]} for url, prs in entries(pub, priv).items()}
        card = make_card(stage=stage, links=[pub, priv])
        loaded = LoadResult(cards=[(card, 1)], errors=[])
        b = view.build(loaded, {}, self.reg, self.prs, view.Filters(), NOW, backports=cache)
        return self.column(b, "work", stage)["cards"][0], b

    def test_families_put_the_sync_pr_and_the_backports_under_their_pr(self):
        pub, priv = "https://github.com/example-org/app/pull/100", "https://github.com/example-org/app-private/pull/50"
        card, _ = self.backport_board(lambda pub, priv: {
            pub: [(205, "backport", "26.3", dict(state="MERGED"))],
            priv: [(301, "backport", "26.12", dict(checks="pending", pending=1, total=4, repo="app-private"))]}, stage="watch")
        (f,) = card["families"]
        self.assertEqual((f["url"], f["pr"]["label"]), (pub, "merged"))
        self.assertEqual([(x["release"], x["text"]) for x in f["backports"]], [("26.3", "merged")])
        self.assertEqual((f["sync"]["url"], f["sync"]["pr"]["label"]), (priv, "merged"))
        self.assertEqual([(x["release"], x["tone"]) for x in f["sync"]["backports"]], [("26.12", "wait")])   # under the sync PR
        # The sync PR that somebody typed on the card is part of the family: the page does not list it twice.
        self.assertEqual([(l["url"], l["member"]) for l in card["links"]], [(pub, False), (priv, True)])
        self.assertEqual([r["label"] for r in card["status"]], ["#100"])   # one track for the PR, with all of its family

    def test_a_family_takes_the_sync_pr_that_the_board_found(self):
        from kanban.family import SyncCache
        from kanban.prstatus import PRStatus
        pub, priv = "https://github.com/example-org/app/pull/100", "https://github.com/example-org/app-private/pull/50"
        issue = "https://github.com/example-org/app/issues/9"
        self.prs._entries[pub] = PRStatus(url=pub, state="OPEN", review="", checks="pass", fetched=0.0, head_ref="fix")
        syncs = SyncCache(self.paths, run_gh=lambda a: "[]")
        syncs._entries = {pub: {"fetched": 0.0, "pr": {"url": priv, "number": 50, "state": "OPEN", "checks": "fail",
                                                       "total": 9, "pending": 0, "failed": 2}}}
        loaded = LoadResult(cards=[(make_card(stage="pr", links=[pub, issue]), 1)], errors=[])
        board = view.build(loaded, {}, self.reg, self.prs, view.Filters(), NOW, syncs=syncs)
        card = self.column(board, "work", "pr")["cards"][0]
        (f,) = card["families"]
        self.assertEqual((f["sync"]["url"], f["sync"]["pr"]["state"], f["sync"]["pr"]["checks"], f["sync"]["backports"]),
                         (priv, "OPEN", "fail", []))
        self.assertEqual([(l["url"], l["member"], l["related"]) for l in card["links"]], [(pub, False, False), (issue, False, True)])
        other = view.build(loaded, {}, self.reg, self.prs, view.Filters(), NOW)       # a found sync PR changes the page
        self.assertNotEqual(board["version"], other["version"])
        review = LoadResult(cards=[(make_card(id="r", kind="review", stage="to-review", source=pub), 1)], errors=[])
        r = self.column(view.build(review, {}, self.reg, self.prs, view.Filters(), NOW, syncs=syncs), "review", "to-review")["cards"][0]
        self.assertEqual(r["families"], [])

    def test_a_move_that_only_the_track_knows_decides_between_pr_and_review(self):
        from kanban.family import SyncCache
        from kanban.prstatus import PRStatus
        pub, priv = "https://github.com/example-org/app/pull/100", "https://github.com/example-org/app-private/pull/50"
        ready = dict(url=pub, state="OPEN", review="APPROVED", checks="pass", fetched=0.0, head_ref="fix", bot_threads=0,
                     human_threads=0, bot_answered=0, human_answered=0, open_threads=0, bot_review="approved")

        def card(stage, syncs=None, **status):
            self.prs._entries[pub] = PRStatus(**dict(ready, **status))
            loaded = LoadResult(cards=[(make_card(stage=stage, links=[pub]), 1)], errors=[])
            board = view.build(loaded, {}, self.reg, self.prs, view.Filters(), NOW, syncs=syncs)
            return self.column(board, "work", stage)["cards"][0], board
        # Approved and green: the merge is the user's move, so the card belongs in pr.
        self.assertIsNone(card("pr")[0]["suggestion"])
        self.assertEqual(card("review")[0]["suggestion"], {"stage": "pr", "reason": "#100: Merge ready: add it to the merge queue", "auto": True})
        # A sync PR that the board found, with a red CI: nobody else fixes it.
        syncs = SyncCache(self.paths, run_gh=lambda a: "[]")
        syncs._entries = {pub: {"fetched": 0.0, "pr": {"url": priv, "number": 50, "state": "OPEN", "checks": "fail",
                                                       "total": 9, "pending": 0, "failed": 2}}}
        waiting = dict(review="", bot_review="approved")                  # nothing left on the PR itself
        self.assertEqual(card("review", syncs, **waiting)[0]["suggestion"], {"stage": "pr", "reason": "#100: Sync 2 failed", "auto": True})
        in_pr, board = card("pr", syncs, **waiting)
        self.assertIsNone(in_pr["suggestion"])
        self.assertEqual([m["action"] for m in board["my_move"]], ["Fix the CI of the sync PR private#50"])
        self.assertEqual(card("pr", **waiting)[0]["suggestion"], {"stage": "review", "reason": "nothing left for you", "auto": True})

    def test_a_posted_review_comes_back_when_the_author_answers_or_pushes(self):
        from kanban.prstatus import PRStatus
        pr = "https://github.com/example-org/app/pull/1"

        def review_card(card_fields={}, **status):
            fields = dict(url=pr, state="OPEN", review="", checks="pass", fetched=0.0, my_review="COMMENTED",
                          my_review_old=False, my_threads=2, my_answered=0)
            self.prs._entries[pr] = PRStatus(**dict(fields, **status))
            board = self.build([make_card(id="r", kind="review", stage="posted", source=pr, **card_fields)])
            card = self.column(board, "review", "posted")["cards"][0]
            row = next(([(p["text"], p["tone"]) for p in r["parts"]] for r in card["status"] if r["label"] == "Review"), None)
            return row, card["suggestion"], [m["action"] for m in board["my_move"]]
        self.assertEqual(review_card(), ([("posted; the author's turn", "wait")], None, []))
        self.assertEqual(review_card(my_answered=1), (
            [("look again: the author answered 1 of your threads", "todo")],
            {"stage": "reviewing", "reason": "the author answered 1 of your threads", "auto": False},
            ["Look again at #1: the author answered 1 of your threads"]))
        # The card waited for that answer: the wait is over, so it does not hide the move.
        waiting = dict(waiting_for="the author's answer", waiting_since="2026-12-13")
        self.assertEqual(review_card(waiting, my_answered=1)[2], ["Look again at #1: the author answered 1 of your threads"])
        self.assertEqual(review_card(waiting)[2], [])
        self.assertEqual(review_card(my_review_old=True)[0], [("look again: the author pushed after your review", "todo")])
        self.assertEqual(review_card(my_review_old=True, my_threads=0)[0], [("posted; the author's turn", "wait")])
        self.assertEqual(review_card(my_review="APPROVED", my_review_old=True), ([("you approved", "done")], None, []))
        # "Looked": the user saw the answer and has nothing to add. The card waits for the next answer or push.
        from kanban.moves import look_key
        seen = dict(my_answered=1, my_latest="2026-12-16T10:00:00Z", head="H2")
        key = look_key(PRStatus(url=pr, state="OPEN", review="", checks="pass", fetched=0.0, **seen))
        self.assertEqual(review_card(dict(looked=key), **seen),
                         ([("you looked; waits for the next answer or push", "wait")], None, []))
        self.assertEqual(review_card(dict(looked=key), **dict(seen, my_latest="2026-12-17T08:00:00Z"))[2],
                         ["Look again at #1: the author answered 1 of your threads"])          # one more answer
        self.assertEqual(review_card(dict(looked=key), **dict(seen, head="H3", my_review_old=True))[2],
                         ["Look again at #1: the author answered 1 of your threads"])          # a push after it
        self.assertEqual(review_card(my_threads=None, my_answered=None, my_review="")[0], None)   # not read: no row

    def test_backports_row_per_merged_pr_with_one_state_per_release(self):
        card, b = self.backport_board(lambda pub, priv: {
            pub: [(201, "backport", "26.12", dict(checks="fail", failed=2, total=9)), (202, "cherrypick", "26.11", {}),
                  (203, "cherrypick", "26.9", dict(state="CLOSED")), (204, "cherrypick", "26.8", dict(state="CLOSED")),
                  (205, "backport", "26.3", dict(state="MERGED"))],
            priv: [(301, "backport", "26.12", dict(checks="pending", pending=1, total=4, repo="app-private"))]})
        rows = [(r["label"], [(p["pr"], p["text"], p["tone"], p["url"].rsplit("/", 1)[-1]) for p in r["parts"]])
                for r in card["status"]]
        self.assertEqual(rows, [
            ("#100", [("", "merged", "done", ""),
                      ("Backports", "26.12 2 failed", "todo", "201"), ("", "26.11 resolve conflicts", "todo", "202"),
                      ("", "26.3 merged", "done", ""), ("", "26.9, 26.8 declined", "done", ""),
                      ("Sync", "merged", "done", "50"),
                      ("Sync backports", "26.12 CI running, 1 of 4 left", "wait", "301")])])
        self.assertEqual([(x["origin"].rsplit("/", 1)[-1], x["release"], x["text"]) for x in card["backports"]][:2],
                         [("100", "26.12", "2 failed"), ("100", "26.11", "resolve conflicts")])
        self.assertIsNone(card["suggestion"])
        again = self.backport_board(lambda pub, priv: {pub: [(201, "backport", "26.12", dict(checks="pass", total=9))]})[1]
        self.assertNotEqual(b["version"], again["version"])          # a backport change redraws the page

    def test_my_move_in_backports_follows_the_backports_rows(self):
        move = lambda entries: [m["action"] for m in self.backport_board(entries)[1]["my_move"]]
        self.assertEqual(move(lambda pub, priv: {
            pub: [(201, "backport", "26.12", dict(checks="pending", pending=1, total=9)), (202, "cherrypick", "26.11", {}),
                  (203, "cherrypick", "26.10", {})],
            priv: [(301, "backport", "26.12", dict(checks="fail", failed=4, total=9, repo="app-private"))]}),
            ["Resolve the conflicts of the 26.11 backport of #100 (and 2 more)"])
        self.assertEqual(move(lambda pub, priv: {priv: [(301, "backport", "26.12", dict(checks="fail", failed=4, total=9,
                                                                                         repo="app-private"))]}),
                         ["Check the CI failure on the 26.12 backport of private#50"])
        self.assertEqual(move(lambda pub, priv: {pub: [(201, "backport", "26.12", dict(checks="pass", total=9))]}),
                         ["Merge the 26.12 backport of #100"])
        self.assertEqual(move(lambda pub, priv: {pub: [(201, "backport", "26.12", dict(checks="pending", pending=1, total=9))]}),
                         [])                                             # only CI runs: not your move
        self.assertEqual(move(lambda pub, priv: {pub: [(205, "backport", "26.3", dict(state="MERGED"))]}),
                         ["Move the card to watch: all backports are merged or declined"])
        self.assertEqual(move(lambda pub, priv: {}), ["Next step"])      # no backports found: the card's next step

    def test_all_backports_done_suggests_watch_and_other_stages_show_none(self):
        done = lambda pub, priv: {pub: [(205, "backport", "26.3", dict(state="MERGED")),
                                        (203, "cherrypick", "26.9", dict(state="CLOSED"))]}
        card, _ = self.backport_board(done)
        self.assertEqual(card["suggestion"], {"stage": "watch", "reason": "all backports merged or declined", "auto": True})
        track = [(p["pr"], p["text"]) for p in card["status"][0]["parts"]]
        self.assertEqual(track, [("", "merged"), ("Backports", "26.3 merged"), ("", "26.9 declined"), ("Sync", "merged")])
        card, _ = self.backport_board(done, stage="watch")
        # The track of a PR shows in every stage; the moves and the suggestion of the backports stage do not.
        self.assertEqual(([(p["pr"], p["text"]) for p in card["status"][0]["parts"]], card["backports"], card["suggestion"]),
                         (track, [], None))

    def test_board_gives_the_page_the_repository_references(self):
        from tests.helpers import TEST_CONFIG
        self.assertEqual(self.build([])["refs"], TEST_CONFIG.public())
        self.assertEqual(self.build([])["refs"]["repos"]["example-org/app-private"], "private#{n}")

    def test_review_row_has_merge_queue_and_a_review_card_shows_its_source_pr(self):
        from kanban.model import REVIEW_STAGES
        from kanban.prstatus import PRStatus
        self.assertEqual(REVIEW_STAGES[REVIEW_STAGES.index("posted"):][:3], ("posted", "merge-queue", "done"))
        pr = "https://github.com/example-org/app/pull/1"
        self.prs._entries[pr] = PRStatus(url=pr, state="OPEN", review="APPROVED", checks="pass", fetched=0.0, head="h",
                                         in_queue=True, queue_position=2, bot_threads=0, human_threads=0, open_threads=0)
        b = self.build([make_card(kind="review", stage="posted", source=pr)])
        card = self.column(b, "review", "posted")["cards"][0]
        self.assertEqual(card["suggestion"], {"stage": "merge-queue", "reason": "in the merge queue", "auto": True})
        self.assertEqual([(r["label"], r["parts"][0]["text"], r["parts"][0]["tone"]) for r in card["status"]],
                         [("CI", "green, approved — ready to merge", "done"), ("Merge", "in merge queue (#2)", "done")])
        queued = self.build([make_card(kind="review", stage="merge-queue", source=pr)])
        self.assertEqual(self.ids(queued, "review", "merge-queue"), ["test-card"])
        self.assertEqual(queued["my_move"], [])

    def test_merge_queue_column_and_not_my_move(self):
        from kanban.model import WORK_STAGES
        self.assertEqual(WORK_STAGES[WORK_STAGES.index("review"):][:3], ("review", "merge-queue", "backports"))
        b = self.build([make_card(stage="merge-queue", body="Wait for the merge\n")])
        self.assertEqual(self.ids(b, "work", "merge-queue"), ["test-card"])
        self.assertEqual(b["my_move"], [])

    def test_verdict_dropped_after_new_push(self):
        ci = self.ci_card([("fail", {"checks_failed": 1, "head": "h-new"})], ci_verdict="related", ci_note="x",
                          ci_head="h1")
        self.assertIsNone(ci["verdict"])
        self.assertIn("not checked yet", ci["text"])

    def test_ci_green_ready_for_review_or_merge(self):
        self.assertEqual(self.ci_card([("pass", {})])["text"], "CI green — ready for review")
        self.assertEqual(self.ci_card([("pass", {"review": "APPROVED"})])["text"], "CI green, approved — ready to merge")
        self.assertIsNone(self.ci_card([("pass", {"state": "MERGED"})]))     # merged PRs: no CI line

    def test_intake_status_attached(self):
        loaded = LoadResult(cards=[], errors=[])
        intake = {"time": "2026-12-14T07:30:00Z", "created": ["ch-1", "rev-2"], "skipped_old": 3, "errors": ["x"], "cost": 0.1}
        b = view.build(loaded, {}, self.reg, self.prs, view.Filters(), NOW, intake=intake)
        self.assertEqual(b["intake"], {"time": "2026-12-14T07:30:00Z", "created": 2, "errors": ["x"]})
        self.assertNotEqual(b["version"], view.build(loaded, {}, self.reg, self.prs, view.Filters(), NOW)["version"])

    def test_build_100_cards_under_1s(self):
        sessions = [info(n, days_ago=n % 20, prs=[f"{PR1}{n}"]) for n in range(1, 301)]
        cards = [make_card(id=f"c{n}", priority=("P0", "P1", "P2")[n % 3], stage=("backlog", "code", "pr", "done")[n % 4],
                           links=[f"{PR1}{n}"], sessions=[make_session(n), make_session(n + 100), make_session(n + 200)],
                           updated=iso(NOW - timedelta(hours=n)))
                 for n in range(1, 101)]
        start = time.perf_counter()
        self.build(cards, sessions=sessions)
        self.assertLess(time.perf_counter() - start, 1.0)


if __name__ == "__main__":
    unittest.main()
