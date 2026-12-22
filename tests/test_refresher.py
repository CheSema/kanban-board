import unittest
from datetime import datetime, timedelta, timezone

from kanban.refresher import DAILY_LIMIT, Refresher, RunResult
from kanban.sessions import SessionInfo
from kanban.store import Store
from tests.helpers import make_card, make_session, temp_paths

CET = timezone(timedelta(hours=1))
PR = "https://github.com/example-org/app/pull/1"


class FakeIndex:
    def __init__(self):
        self.sessions = {}

    def refresh(self):
        return dict(self.sessions)


class FakePrs:
    def __init__(self):
        self.fps = {}

    def link_fingerprint(self, url):
        return self.fps.get(url)


class RefresherTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.store = Store(self.paths)
        self.index = FakeIndex()
        self.prs = FakePrs()
        self.now = datetime(2026, 12, 14, 10, 0, tzinfo=CET)   # Monday 10:00 local
        self.ran = []
        self.result = RunResult(True, "ok")

    def runner(self, card_id):
        self.ran.append(card_id)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def refresher(self):
        return Refresher(self.paths, self.store, self.index, self.prs, self.runner, lambda: self.now, tz=CET)

    def card(self, cid, **kw):
        fields = dict(id=cid, links=[PR] if cid == "a" else [], summary="s", summary_updated="2026-12-14T08:55:00Z",
                      summary_by="refresher", updated="2026-12-14T08:50:00Z")
        fields.update(kw)
        self.store.save(make_card(**fields), None)

    def advance(self, **delta):
        self.now += timedelta(**delta)

    def drain(self, r):
        while r.run_one():
            pass

    def test_event_debounce_and_cap(self):
        self.card("a")
        r = self.refresher()
        self.prs.fps[PR] = ("OPEN", "h", "", "pass", 0, 0)
        r.observe()                                   # first sight: no event
        self.assertFalse(r.run_one())
        for i in range(1, 25):                        # a change every 5 minutes for 2 hours
            self.prs.fps[PR] = ("OPEN", "h", "", "pending", i, 0)
            r.observe()
            self.advance(minutes=5)
            r.run_one()
            if self.ran:
                break
        self.assertEqual(self.ran, ["a"])
        self.assertLessEqual(i * 5, 65)               # never later than ~60 min after the first change
        self.assertGreaterEqual(i * 5, 55)

    def test_event_runs_10_minutes_after_quiet(self):
        self.card("a")
        r = self.refresher()
        self.prs.fps[PR] = ("OPEN", "h", "", "pass", 0, 0)
        r.observe()
        self.prs.fps[PR] = ("OPEN", "h", "", "pass", 1, 0)
        r.observe()
        self.advance(minutes=9)
        self.assertFalse(r.run_one())
        self.advance(minutes=2)
        self.assertTrue(r.run_one())

    def test_pass_selects_changed_cards_only(self):
        self.card("fresh")                                                   # summary newer than its change
        self.card("old", summary_updated="2026-12-13T07:00:00Z", updated="2026-12-13T06:00:00Z")   # old, unchanged
        self.card("edited", updated="2026-12-14T09:10:00Z", updated_by="session")   # changed by a session
        # A move by the board is no reason for a new summary: the PR change behind it is one already.
        self.card("moved", updated="2026-12-14T09:10:00Z", updated_by="board")
        self.card("nosum", summary=None, summary_updated=None, summary_by=None)
        s = make_session(1)
        self.card("busy", sessions=[s])
        self.index.sessions[s.id] = SessionInfo(id=s.id, cwd="/w", title="t", pr_urls=frozenset(), path=None,
                                                last_activity=datetime(2026, 12, 14, 9, 20, tzinfo=timezone.utc).timestamp())
        self.now = datetime(2026, 12, 14, 14, 0, tzinfo=CET)
        r = self.refresher()                                                 # first start: no pass yet
        self.now = datetime(2026, 12, 14, 15, 1, tzinfo=CET)
        r.schedule_passes()
        self.drain(r)
        self.assertEqual(sorted(self.ran), ["busy", "edited", "nosum"])

    def test_missed_passes_run_once(self):
        self.card("x", summary=None, summary_updated=None, summary_by=None)
        self.now = datetime(2026, 12, 14, 8, 0, tzinfo=CET)
        r = self.refresher()
        self.now = datetime(2026, 12, 14, 16, 0, tzinfo=CET)               # slept over 09:00 and 15:00
        r.schedule_passes()
        self.drain(r)
        r.schedule_passes()
        self.drain(r)
        self.assertEqual(self.ran, ["x"])
        self.assertTrue(r.status()["next_pass"].startswith("2026-12-15T09:00"))

    def test_daily_limit_is_200(self):
        self.assertEqual(DAILY_LIMIT, 200)   # user, 2026-12-15 (was 60, then 120)

    def summarize(self, cid):
        """What a good refresh run writes: a new summary."""
        from dataclasses import replace
        card, mtime = self.store.load(cid)
        stamp = self.now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.store.save(replace(card, summary="s", summary_updated=stamp, summary_by="refresher",
                                updated_by="refresher"), mtime)

    def edit(self, cid):
        """The user or a session changes the card."""
        from dataclasses import replace
        card, mtime = self.store.load(cid)
        stamp = self.now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.store.save(replace(card, updated=stamp, updated_by="session"), mtime)

    def test_pr_loop_cards_refreshed_every_30_minutes_in_the_day(self):
        self.card("p", stage="pr")
        self.card("r", stage="review")
        self.card("c", stage="code")
        self.now = datetime(2026, 12, 14, 10, 0, tzinfo=CET)
        r = self.refresher()                                  # the 09:00 pass is done
        for cid in ("p", "r", "c"):
            self.edit(cid)                                    # after their summaries (09:55)
        self.advance(minutes=10)
        r.schedule_passes()
        self.drain(r)
        self.assertEqual(self.ran, [])                        # not 30 minutes yet
        self.advance(minutes=21)                              # 10:31
        r.schedule_passes()
        self.drain(r)
        self.assertEqual(sorted(self.ran), ["p", "r"])        # the PR loop; code waits for the 15:00 pass
        for cid in ("p", "r"):
            self.summarize(cid)
        self.ran.clear()
        self.advance(minutes=31)
        r.schedule_passes()
        self.drain(r)
        self.assertEqual(self.ran, [])                        # nothing changed since their summaries
        self.edit("p")
        self.now = datetime(2026, 12, 14, 20, 40, tzinfo=CET)
        r.state["last_pass"] = self.now.timestamp()           # the 15:00 pass is done
        r.schedule_passes()
        self.drain(r)
        self.assertEqual(self.ran, [])                        # evening: no PR-loop pass

    def test_order_demand_event_scheduled(self):
        self.card("a")
        self.card("b", summary=None, summary_updated=None, summary_by=None)
        self.card("c")
        self.now = datetime(2026, 12, 14, 8, 0, tzinfo=CET)
        r = self.refresher()
        self.prs.fps[PR] = ("OPEN", "h", "", "pass", 0, 0)
        r.observe()
        self.prs.fps[PR] = ("OPEN", "h", "", "pass", 1, 0)
        r.observe()                                                          # event for a
        self.now = datetime(2026, 12, 14, 9, 30, tzinfo=CET)
        r.schedule_passes()                                                  # scheduled for b
        App = __import__("kanban.app", fromlist=["App"]).App
        App(self.paths).request_refresh("c")
        r.take_requests()                                                    # demand for c
        self.drain(r)
        self.assertEqual(self.ran, ["c", "a", "b"])

    def test_daily_limit_exempts_demand(self):
        for n in range(DAILY_LIMIT + 1):
            self.card(f"c{n:02d}", summary=None, summary_updated=None, summary_by=None)
        self.now = datetime(2026, 12, 14, 8, 0, tzinfo=CET)
        r = self.refresher()
        self.now = datetime(2026, 12, 14, 9, 1, tzinfo=CET)
        r.schedule_passes()
        self.drain(r)
        self.assertEqual(len(self.ran), DAILY_LIMIT)
        self.assertEqual(r.status()["cards"][sorted(set(f"c{n:02d}" for n in range(DAILY_LIMIT + 1)) - set(self.ran))[0]]["state"], "limit")
        __import__("kanban.app", fromlist=["App"]).App(self.paths).request_refresh("c00")
        r.take_requests()
        self.drain(r)
        self.assertEqual(len(self.ran), DAILY_LIMIT + 1)                   # demand ran over the limit
        self.now = datetime(2026, 12, 15, 0, 1, tzinfo=CET)                 # local midnight resets
        self.drain(r)
        self.assertEqual(len(self.ran), DAILY_LIMIT + 2)

    def test_waits_while_session_active(self):
        s = make_session(1)
        self.card("a", sessions=[s])
        self.index.sessions[s.id] = SessionInfo(id=s.id, cwd="/w", title="t", pr_urls=frozenset(), path=None,
                                                last_activity=(self.now - timedelta(minutes=10)).timestamp())
        r = self.refresher()
        self.prs.fps[PR] = ("OPEN", "h", "", "pass", 0, 0)
        r.observe()
        self.prs.fps[PR] = ("OPEN", "h", "", "pass", 1, 0)
        r.observe()
        self.advance(minutes=11)
        self.assertFalse(r.run_one())
        self.assertEqual(r.status()["cards"]["a"]["state"], "waiting")
        self.advance(minutes=10)                                             # session quiet for 31 min
        self.assertTrue(r.run_one())

    def test_running_marker_from_previous_process_becomes_interrupted(self):
        self.card("a")
        r = self.refresher()
        r.state["running"] = "a"
        r._save()
        r2 = self.refresher()
        self.assertEqual(r2.status()["running"], [])
        self.assertEqual(r2.status()["cards"]["a"]["state"], "failed")
        self.assertIn("interrupted", r2.status()["cards"]["a"]["detail"])

    def test_interrupted_run_of_a_card_with_an_entry_but_no_result(self):
        self.card("a")
        r = self.refresher()
        __import__("kanban.app", fromlist=["App"]).App(self.paths).request_refresh("a")
        r.take_requests()                         # entry exists: pending set, last None
        r.state["running"] = "a"
        r._save()
        r2 = self.refresher()                     # the server restarts during the run
        self.assertEqual(r2.status()["cards"]["a"]["state"], "queued")   # still pending: runs again
        self.assertIn("interrupted", r2.state["cards"]["a"]["last"]["detail"])

    def test_parallel_jobs_skip_running_cards_and_count_at_start(self):
        for cid in ("a", "b", "c"):
            self.card(cid, summary=None, summary_updated=None, summary_by=None)
        self.now = datetime(2026, 12, 14, 8, 0, tzinfo=CET)
        r = self.refresher()
        self.now = datetime(2026, 12, 14, 9, 1, tzinfo=CET)
        r.schedule_passes()
        jobs = [r.start_job(), r.start_job()]
        self.assertEqual([j.card_id for j in jobs], ["a", "b"])
        self.assertEqual((r.status()["running"], r.state["runs_today"]), (["a", "b"], 2))   # counted at start
        self.assertEqual(r.status()["cards"]["a"]["state"], "running")
        r._pend("a", "event", self.now.timestamp(), "changed: x")                         # a change during the run
        r.finish_job(jobs[0], RunResult(True, "ok"))
        r.finish_job(jobs[1], RunResult(False, "failed: x"))
        self.assertEqual(r.status()["running"], [])
        self.assertEqual(r.state["cards"]["a"]["pending"]["kind"], "event")   # the change gets its own run
        self.assertEqual(r.status()["cards"]["b"]["state"], "failed")
        self.assertEqual(r.start_job().card_id, "c")

    def test_all_running_jobs_interrupted_by_a_restart_run_again(self):
        self.card("a")
        self.card("b")
        r = self.refresher()
        App = __import__("kanban.app", fromlist=["App"]).App
        for cid in ("a", "b"):
            App(self.paths).request_refresh(cid)
        r.take_requests()
        r.start_job()
        r.start_job()
        r2 = self.refresher()                      # the server restarts during both runs
        self.assertEqual(r2.status()["running"], [])
        for cid in ("a", "b"):
            self.assertEqual(r2.status()["cards"][cid]["state"], "queued")
            self.assertIn("interrupted", r2.state["cards"][cid]["last"]["detail"])

    def test_pending_job_for_deleted_card_is_dropped(self):
        self.card("a")
        r = self.refresher()
        __import__("kanban.app", fromlist=["App"]).App(self.paths).request_refresh("a")
        r.take_requests()
        (self.paths.cards_dir / "a.md").unlink()
        self.assertFalse(r.run_one())
        self.assertEqual(self.ran, [])
        self.assertEqual(r.status()["queue"], 0)

    def test_failure_recorded_not_retried_in_a_loop(self):
        self.card("a")
        self.result = RunResult(False, "failed: timeout")
        r = self.refresher()
        __import__("kanban.app", fromlist=["App"]).App(self.paths).request_refresh("a")
        r.take_requests()
        self.drain(r)
        self.drain(r)
        self.assertEqual(self.ran, ["a"])
        self.assertEqual(r.status()["cards"]["a"], {"state": "failed", "detail": "failed: timeout", "reason": "on request"})

    def test_runner_exception_is_a_failure(self):
        self.card("a")
        self.result = RuntimeError("boom")
        r = self.refresher()
        __import__("kanban.app", fromlist=["App"]).App(self.paths).request_refresh("a")
        r.take_requests()
        self.assertTrue(r.run_one())
        self.assertIn("boom", r.status()["cards"]["a"]["detail"])

    def test_read_status_does_not_touch_a_running_marker(self):
        from kanban.refresher import read_status
        self.card("a")
        r = self.refresher()
        r.state["running"] = "a"
        r._save()
        status = read_status(self.paths, lambda: self.now, tz=CET)
        self.assertEqual((status["running"], status["cards"]["a"]["state"]), (["a"], "running"))   # old format read
        self.assertEqual(r._load()["running"] if False else __import__("json").loads(
            (self.paths.cache_dir / "refresh.json").read_text())["running"], "a")

    def request(self, card_id):
        __import__("kanban.app", fromlist=["App"]).App(self.paths).request_refresh(card_id)

    def control(self, what):
        return __import__("kanban.app", fromlist=["App"]).App(self.paths).act("summaries", {"do": what})

    def test_pause_stops_new_runs_and_resume_runs_the_queue(self):
        self.card("a")
        self.card("b")
        r = self.refresher()
        self.request("a")
        r.take_requests()
        self.control("pause")
        r.take_requests()
        self.assertTrue(r.status()["paused"])
        self.drain(r)
        self.assertEqual(self.ran, [])                                    # nothing starts
        self.request("b")                                                 # a request waits in the queue
        r.take_requests()
        self.assertEqual(r.status()["queue"], 2)
        self.card("c", summary=None, summary_updated=None, summary_by=None)
        self.advance(hours=6)                                             # the 15:00 pass comes and goes
        r.schedule_passes()
        self.assertEqual(r.status()["queue"], 2)                          # no scheduled pass while paused
        r = self.refresher()                                              # the board server restarts: still paused
        self.assertTrue(r.status()["paused"])
        self.drain(r)
        self.assertEqual(self.ran, [])
        self.control("resume")
        r.take_requests()
        self.assertFalse(r.status()["paused"])
        r.schedule_passes()                                               # the missed pass is made up
        self.drain(r)
        self.assertEqual(sorted(self.ran), ["a", "b", "c"])
        with self.assertRaises(ValueError):
            self.control("explode")

    def test_clear_queue_drops_the_waiting_jobs(self):
        self.card("a")
        self.card("b")
        r = self.refresher()
        self.request("a")
        self.request("b")
        r.take_requests()
        self.assertEqual(r.status()["queue"], 2)
        self.control("clear")
        r.take_requests()
        self.assertEqual(r.status()["queue"], 0)
        self.drain(r)
        self.assertEqual(self.ran, [])
        self.request("a")                                                 # asked for after the clear: it stays
        self.control("clear")
        self.request("b")
        r.take_requests()
        self.drain(r)
        self.assertEqual(sorted(self.ran), ["a", "b"])                    # the clear comes first, whatever the file order

    def test_refresh_all_skips_the_cards_where_nothing_changed(self):
        self.card("a")                                                    # its summary is newer than its last change
        self.card("b", summary=None, summary_updated=None, summary_by=None)   # no summary yet
        self.card("c", updated="2026-12-14T09:30:00Z")                    # changed after its summary
        self.card("d", stage="done")                                      # done, and nothing changed
        self.card("e", stage="done", updated="2026-12-14T09:30:00Z")      # done cards only on request: this is one
        r = self.refresher()
        self.request(None)
        r.take_requests()
        self.drain(r)
        self.assertEqual(sorted(self.ran), ["b", "c", "e"])

    def test_refresh_of_one_column(self):
        App = __import__("kanban.app", fromlist=["App"]).App
        self.card("a", stage="code")
        self.card("b", stage="pr")
        self.card("c", kind="review", stage="code" if False else "to-review")
        r = self.refresher()
        out = App(self.paths).act("refresh", {"row": "work", "stage": "code"})
        self.assertEqual(out["count"], 1)
        r.take_requests()
        self.drain(r)
        self.assertEqual(self.ran, ["a"])
        with self.assertRaises(ValueError):
            App(self.paths).act("refresh", {"row": "work", "stage": "no-such-stage"})

    def test_invalid_card_does_not_stop_other_jobs(self):
        self.card("a")
        self.card("bad")
        r = self.refresher()
        r._pend("bad", "scheduled", self.now.timestamp(), "scheduled pass")
        (self.paths.cards_dir / "bad.md").write_text("+++\nbroken\n+++\n", encoding="utf-8")
        self.request("a")
        r.take_requests()
        self.drain(r)
        self.assertEqual(self.ran, ["a"])
        self.assertEqual(r.status()["cards"]["bad"]["state"], "invalid")

    def test_stray_files_in_requests_are_ignored(self):
        self.card("a")
        folder = self.paths.cache_dir / "refresh-requests"
        folder.mkdir(parents=True)
        (folder / ".DS_Store").write_text("x")
        (folder / ".a.123.tmp").write_text("x")
        (folder / "Not A Card").write_text("x")
        r = self.refresher()
        r.take_requests()
        self.assertFalse(r.run_one())

    def test_running_cleared_when_card_breaks_during_run(self):
        self.card("a")
        def breaking_runner(card_id):
            (self.paths.cards_dir / "a.md").write_text("+++\nbroken\n+++\n", encoding="utf-8")
            return RunResult(True, "ok")
        self.runner = breaking_runner
        r = self.refresher()
        r._pend("a", "scheduled", self.now.timestamp(), "scheduled pass")
        self.assertTrue(r.run_one())
        self.assertEqual(r.status()["running"], [])
        self.assertEqual(r.state["runs_today"], 1)

    def test_untouched_card_is_not_refreshed(self):
        # Summarized days ago and nothing changed since: no paid run, however old the summary is.
        self.card("x", summary_updated="2026-12-11T14:05:00Z", updated="2026-12-11T14:00:00Z")
        self.now = datetime(2026, 12, 14, 8, 0, tzinfo=CET)
        r = self.refresher()
        for hour in (9, 15):
            self.now = datetime(2026, 12, 14, hour, 1, tzinfo=CET)
            r.schedule_passes()
            self.drain(r)
        self.assertEqual(self.ran, [])

    def test_failed_run_retried_at_next_pass(self):
        self.card("a")
        self.now = datetime(2026, 12, 14, 8, 0, tzinfo=CET)
        r = self.refresher()
        self.prs.fps[PR] = ("OPEN", "h", "", "pass", 0, 0)
        r.observe()
        self.prs.fps[PR] = ("OPEN", "h", "", "pass", 1, 0)
        r.observe()
        self.result = RunResult(False, "failed: timeout")
        self.advance(minutes=11)
        self.drain(r)
        self.result = RunResult(True, "ok")
        self.now = datetime(2026, 12, 14, 9, 1, tzinfo=CET)
        r.schedule_passes()
        self.drain(r)
        self.assertEqual(self.ran, ["a", "a"])

    def test_per_card_daily_cap(self):
        self.card("a")
        r = self.refresher()
        for n in range(8):
            self.prs.fps[PR] = ("OPEN", "h", "", "pass", n, 0)
            r.observe()
            self.advance(minutes=11)
            self.drain(r)
        self.assertEqual(len(self.ran), 6)
        self.assertEqual(r.status()["cards"]["a"]["state"], "limit")

    def test_each_run_goes_to_the_activity_log(self):
        from kanban import activity
        self.card("b")
        self.card("c")
        r = self.refresher()
        r._pend("b", "demand", self.now.timestamp(), "on request")
        self.result = RunResult(True, "updated: summary", 0.12)
        r.run_one()
        r._pend("c", "scheduled", self.now.timestamp(), "scheduled pass")
        self.result = RuntimeError("claude crashed")
        r.run_one()
        got = [(e["what"], e["card"], e["result"], e["reason"], e["cost"]) for e in activity.recent(self.paths)]
        self.assertEqual(got, [("refresh", "c", "failed", "scheduled pass", 0.0),
                               ("refresh", "b", "ok", "on request", 0.12)])
        self.assertIn("claude crashed", activity.recent(self.paths)[0]["detail"])
        self.assertEqual(activity.recent(self.paths)[1]["time"], "2026-12-14T09:00:00Z")

    def test_new_cards_first_summary_then_only_when_their_pr_changed(self):
        from dataclasses import replace
        self.card("fresh-new", stage="new", summary=None, summary_updated=None, summary_by=None)
        self.card("old-new", stage="new", summary_updated="2026-12-12T07:00:00Z", updated="2026-12-12T06:00:00Z")
        self.card("a", stage="new")
        self.now = datetime(2026, 12, 14, 8, 0, tzinfo=CET)
        r = self.refresher()
        self.prs.fps[PR] = ("OPEN", "h", "", "pass", 0, 0)
        r.observe()
        self.prs.fps[PR] = ("OPEN", "h", "", "pass", 1, 0)
        r.observe()
        self.drain(r)
        self.assertEqual(self.ran, [])                     # no immediate event refreshes for cards in "new"
        self.now = datetime(2026, 12, 14, 9, 1, tzinfo=CET)
        r.schedule_passes()
        self.drain(r)
        self.assertEqual(self.ran, ["a", "fresh-new"])     # a: its PR changed since its summary; old-new: nothing did
        card, mtime = self.store.load("fresh-new")         # what the run wrote
        self.store.save(replace(card, summary="s", summary_updated="2026-12-14T08:05:00Z", summary_by="refresher",
                                updated_by="refresher"), mtime)
        self.ran.clear()
        self.now = datetime(2026, 12, 14, 15, 1, tzinfo=CET)
        r.schedule_passes()
        self.drain(r)
        self.assertEqual(self.ran, [])                     # nothing changed since the morning

    def test_same_level_runs_by_priority_and_new_cards_last(self):
        for cid, prio, stage in (("a1", "P3", "backlog"), ("b1", "P1", "backlog"), ("c1", "P0", "new")):
            self.card(cid, priority=prio, stage=stage, summary=None, summary_updated=None, summary_by=None)
        self.now = datetime(2026, 12, 14, 8, 0, tzinfo=CET)
        r = self.refresher()
        self.now = datetime(2026, 12, 14, 9, 1, tzinfo=CET)
        r.schedule_passes()
        self.drain(r)
        self.assertEqual(self.ran, ["b1", "a1", "c1"])

    def test_taken_cards_are_not_refreshed(self):
        self.card("t", kind="review", stage="taken", summary=None, summary_updated=None, summary_by=None, links=[PR])
        self.now = datetime(2026, 12, 14, 8, 0, tzinfo=CET)
        r = self.refresher()
        self.prs.fps[PR] = ("OPEN", "h", "", "pass", 0, 0)
        r.observe()
        self.prs.fps[PR] = ("MERGED", "h", "", "pass", 1, 0)
        r.observe()
        self.now = datetime(2026, 12, 14, 9, 1, tzinfo=CET)
        r.schedule_passes()
        self.drain(r)
        self.assertEqual(self.ran, [])

    def test_done_and_deferred_only_on_demand(self):
        self.card("d", stage="done", summary=None, summary_updated=None, summary_by=None)
        self.now = datetime(2026, 12, 14, 8, 0, tzinfo=CET)
        r = self.refresher()
        self.now = datetime(2026, 12, 14, 9, 1, tzinfo=CET)
        r.schedule_passes()
        self.drain(r)
        self.assertEqual(self.ran, [])
        __import__("kanban.app", fromlist=["App"]).App(self.paths).request_refresh(None)   # --all
        r.take_requests()
        self.drain(r)
        self.assertEqual(self.ran, ["d"])


if __name__ == "__main__":
    unittest.main()
