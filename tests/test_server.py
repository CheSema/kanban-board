import json
import time
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from kanban import cardfile
from kanban.app import App
from kanban.server import make_server
from tests.helpers import make_card, temp_paths


class FakeLauncher:
    def __init__(self):
        self.started = []

    def new_session(self, card, empty=False):
        self.started.append((card.id, empty))

    def open_session(self, sid, info, live, is_live, listed=None, tab=""):
        return "resumed"


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        web = self.paths.board_home / "web"
        web.mkdir(parents=True)
        (web / "index.html").write_text('<meta name="board-token" content="{{TOKEN}}">', encoding="utf-8")
        (web / "common.js").write_text("// js", encoding="utf-8")
        (web / "card.html").write_text('<meta name="board-token" content="{{TOKEN}}"><title>card</title>', encoding="utf-8")
        self.app = App(self.paths, launcher=FakeLauncher(), run_gh=lambda a: "{}")
        self.app.store.save(make_card(), None)
        self.server = make_server(self.app, port=0, web_dir=web)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        html = self.get("/")[1]
        self.token = html.split('content="')[1].split('"')[0]

    def test_report_endpoint(self):
        status, body = self.get("/api/report?since=2026-12-01&until=2026-12-31")
        data = json.loads(body)
        self.assertEqual((status, data["since"], data["until"]), (200, "2026-12-01", "2026-12-31"))
        self.assertTrue(data["markdown"].startswith("# Work report 2026-12-01 – 2026-12-31"))    # the details
        self.assertEqual(data["compact"]["lines"][0]["parts"][0]["text"], "No recorded work in this period.")
        self.assertIn("since", json.loads(self.get("/api/report")[1]))          # default: this week
        import urllib.error
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.get("/api/report?since=yesterday")
        self.assertEqual(ctx.exception.code, 400)

    def test_card_for_a_page_address(self):
        import urllib.parse
        from dataclasses import replace
        pr = "https://github.com/example-org/app/pull/5"
        card, mtime = self.app.store.load("test-card")
        self.app.store.save(replace(card, stage="code", links=[pr]), mtime)
        ask = lambda url: json.loads(self.get("/api/card-for?url=" + urllib.parse.quote(url, safe=""))[1])
        found = ask(pr + "/files")                      # a sub-page of the PR is the PR
        self.assertEqual((found["card"]["id"], found["card"]["stage"], found["can_create"]), ("test-card", "code", False))
        self.assertEqual(found["stages"][:3], ["new", "backlog", "investigate"])
        self.assertEqual(found["move"], "Next step")    # the user's move on this card
        other = ask("https://github.com/example-org/app/issues/6#issuecomment-1")
        self.assertEqual((other["card"], other["can_create"], other["source"]),
                         (None, True, "https://github.com/example-org/app/issues/6"))
        self.assertEqual((ask("https://example.com/")["can_create"], ask("https://example.com/")["card"]), (False, None))
        self.assertIn("my_move", other)
        own = ask(f"{self.base}/card/test-card?x=1")       # the board's own page of a card is that card
        self.assertEqual((own["card"]["id"], own["can_create"]), ("test-card", False))
        self.assertEqual(ask(f"{self.base}/card/no-such-card")["card"], None)

    def test_card_for_prefers_the_card_that_has_the_page_as_its_source(self):
        import urllib.parse
        issue = "https://github.com/example-org/app/issues/8"
        pr = "https://github.com/example-org/app/pull/9"
        ask = lambda url: json.loads(self.get("/api/card-for?url=" + urllib.parse.quote(url, safe=""))[1])
        save = lambda **kw: self.app.store.save(make_card(**kw), None)
        # Saved in an order that the old "last match" rule gets wrong.
        save(id="a-source", source=issue, updated="2026-12-01T10:00:00Z")
        save(id="b-related", links=[issue], updated="2026-12-14T10:00:00Z")          # the issue is only related here
        found = ask(issue + "#issuecomment-3")
        self.assertEqual(found["card"]["id"], "a-source")
        self.assertEqual([o["id"] for o in found["others"]], ["b-related"])           # the popup names the other cards
        # A PR: the card whose work it is (a PR link) comes before a card that has it as its source (a review)?
        # No: the source still wins, then a link.
        save(id="c-review", kind="review", stage="to-review", source=pr, updated="2026-12-01T10:00:00Z")
        save(id="d-work", stage="pr", links=[pr], updated="2026-12-14T10:00:00Z")
        self.assertEqual(ask(pr + "/files")["card"]["id"], "c-review")
        # The same rank: an open card before a done one, then the card that changed last.
        save(id="e-done", stage="done", links=[issue], updated="2026-12-15T10:00:00Z")
        save(id="f-newer", links=[issue], updated="2026-12-15T09:00:00Z")
        card, mtime = self.app.store.load("a-source")
        from dataclasses import replace
        self.app.store.save(replace(card, source=None), mtime)                        # now nobody has it as the source
        found = ask(issue)
        self.assertEqual(found["card"]["id"], "f-newer")
        self.assertEqual([o["id"] for o in found["others"]], ["b-related", "e-done"])
        self.assertEqual(ask("https://example.com/")["others"], [])

    def test_card_for_finds_the_card_from_a_sync_pr_or_a_backport_of_its_pr(self):
        import urllib.parse
        from kanban.prstatus import PRStatus
        pub, sync = "https://github.com/example-org/app/pull/100", "https://github.com/example-org/app-private/pull/50"
        backport = "https://github.com/example-org/app-private/pull/61"
        self.app.prs._entries[pub] = PRStatus(url=pub, state="MERGED", review="", checks="pass", fetched=0.0, head_ref="fix")
        self.app.syncs._entries = {pub: {"fetched": 0.0, "pr": {"url": sync, "number": 50, "state": "MERGED",
                                                                 "checks": "pass", "total": 1, "pending": 0, "failed": 0}}}
        self.app.backports._entries = {sync: {"fetched": 0.0, "prs": [
            {"url": backport, "number": 61, "kind": "backport", "release": "26.12", "state": "OPEN", "checks": "pass",
             "total": 1, "pending": 0, "failed": 0}]}}
        self.app.store.save(make_card(id="family-card", links=[pub]), None)          # only the PR is on the card
        self.app.store.save(make_card(id="typed-card", links=[backport]), None)      # this one names the backport itself
        ask = lambda url: json.loads(self.get("/api/card-for?url=" + urllib.parse.quote(url, safe=""))[1])
        self.assertEqual((ask(sync + "/files")["card"]["id"], ask(sync)["can_create"]), ("family-card", False))
        found = ask(backport)
        self.assertEqual((found["card"]["id"], [o["id"] for o in found["others"]]), ("typed-card", ["family-card"]))

    def test_the_board_extension_may_act_and_another_extension_may_not(self):
        from kanban.config import EXTENSION_ID
        ok, _ = self.post({"action": "wait", "card": "test-card", "text": "CI"}, token=self.token,
                          origin=f"chrome-extension://{EXTENSION_ID}")
        self.assertEqual(ok, 200)
        for origin in ("chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", f"https://{EXTENSION_ID}"):
            self.assertEqual(self.post({"action": "unwait", "card": "test-card"}, token=self.token, origin=origin)[0], 403)
        self.assertEqual(self.post({"action": "unwait", "card": "test-card"},
                                   origin=f"chrome-extension://{EXTENSION_ID}")[0], 403)      # no token

    def test_the_board_tells_what_its_own_runs_cost_this_month(self):
        from kanban import activity
        before = json.loads(self.get("/api/board")[1])
        self.assertEqual((before["spend"]["total"], before["spend"]["by"]), (0.0, {}))
        activity.record(self.paths, {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "what": "refresh",
                                     "card": "test-card", "result": "ok", "detail": "", "cost": 0.07, "reason": ""})
        after = json.loads(self.get("/api/board")[1])
        self.assertEqual((round(after["spend"]["total"], 2), after["spend"]["by"]["refresh"]["runs"]), (0.07, 1))
        self.assertNotEqual(after["version"], before["version"])        # the page shows the new total

    def test_activity_endpoint(self):
        from kanban import activity
        activity.record(self.paths, {"time": "2026-12-14T09:00:00Z", "what": "intake", "card": None, "result": "ok",
                                     "detail": "1 new: ch-1", "cost": 0.05, "reason": ""})
        status, body = self.get("/api/activity")
        self.assertEqual(status, 200)
        self.assertEqual([e["detail"] for e in json.loads(body)["activity"]], ["1 new: ch-1"])

    def get(self, path):
        with urllib.request.urlopen(self.base + path) as r:
            return r.status, r.read().decode()

    def post(self, body, token=None, origin="default"):
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["X-Board-Token"] = token
        if origin == "default":
            origin = self.base
        if origin is not None:
            headers["Origin"] = origin
        req = urllib.request.Request(self.base + "/api/action", data=json.dumps(body).encode(), headers=headers)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_index_has_token(self):
        self.assertGreaterEqual(len(self.token), 32)
        self.assertNotIn("{{TOKEN}}", self.get("/")[1])

    def test_page_has_content_security_policy(self):
        with urllib.request.urlopen(self.base + "/") as r:
            csp = r.headers["Content-Security-Policy"]
        self.assertIn("script-src 'self'", csp)
        self.assertIn("object-src 'none'", csp)

    def test_board_json_shape(self):
        status, text = self.get("/api/board?kind=fix&priority=P1&q=test")
        board = json.loads(text)
        self.assertEqual(set(board), {"version", "errors", "rows", "unlinked", "refresher", "my_move", "refs", "spend",
                                      "background"})
        self.assertEqual(board["rows"][0]["columns"][1]["cards"][0]["id"], "test-card")
        mine = json.loads(self.get("/api/board?kind=fix&priority=P1&my_move=1&q=test")[1])
        self.assertEqual(mine["rows"][0]["columns"][1]["cards"], [])   # a backlog card is not the user's move
        self.assertEqual(json.loads(self.get("/api/version")[1])["version"], board["version"])

    def test_action_without_token_403(self):
        self.assertEqual(self.post({"action": "move", "card": "test-card", "stage": "code"})[0], 403)

    def test_action_with_foreign_origin_403(self):
        self.assertEqual(self.post({"action": "move", "card": "test-card", "stage": "code"},
                                   token=self.token, origin="https://evil.example")[0], 403)

    def test_action_without_origin_403(self):
        self.assertEqual(self.post({"action": "move", "card": "test-card", "stage": "code"},
                                   token=self.token, origin=None)[0], 403)
        self.assertEqual(self.app.store.load("test-card")[0].stage, "backlog")

    def test_session_actions_need_the_token_and_start_passes_empty(self):
        for body in ({"action": "start", "card": "test-card"}, {"action": "close", "all": True},
                     {"action": "close", "session_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}):
            self.assertEqual(self.post(body)[0], 403)
            self.assertEqual(self.post(body, token=self.token, origin="https://evil.example")[0], 403)
        self.assertEqual(self.app.launcher.started, [])
        status, _ = self.post({"action": "start", "card": "test-card", "empty": True}, token=self.token)
        self.assertEqual((status, self.app.launcher.started), (200, [("test-card", True)]))

    def test_action_ok(self):
        status, body = self.post({"action": "move", "card": "test-card", "stage": "code"}, token=self.token)
        self.assertEqual((status, body["ok"]), (200, True))
        self.assertEqual(self.app.store.load("test-card")[0].stage, "code")

    def test_stale_action_returns_409(self):
        board = json.loads(self.get("/api/board")[1])
        mtime = board["rows"][0]["columns"][1]["cards"][0]["mtime_ns"]
        import os
        path = self.paths.cards_dir / "test-card.md"
        path.write_text(cardfile.serialize(make_card(title="Edited by Claude")), encoding="utf-8")
        os.utime(path, ns=(int(mtime) + 5_000_000, int(mtime) + 5_000_000))
        status, body = self.post({"action": "move", "card": "test-card", "stage": "code", "mtime_ns": mtime},
                                 token=self.token)
        self.assertEqual(status, 409)
        self.assertIn("changed", body["error"])
        card = self.app.store.load("test-card")[0]
        self.assertEqual((card.title, card.stage), ("Edited by Claude", "backlog"))

    def test_mtime_survives_javascript_numbers(self):
        # A browser parses JSON numbers as doubles; the version token must survive that.
        board = json.loads(self.get("/api/board")[1], parse_int=float)
        mtime = board["rows"][0]["columns"][1]["cards"][0]["mtime_ns"]
        status, body = self.post({"action": "move", "card": "test-card", "stage": "code", "mtime_ns": mtime},
                                 token=self.token)
        self.assertEqual(status, 200, body)

    def test_refresh_action_writes_request(self):
        status, body = self.post({"action": "refresh", "card": "test-card"}, token=self.token)
        self.assertEqual((status, body["requested"]), (200, "test-card"))
        self.assertTrue((self.paths.cache_dir / "refresh-requests" / "test-card").exists())
        self.assertIn("refresher", json.loads(self.get("/api/board")[1]))

    def test_background_tick_runs_requested_refresh(self):
        from kanban.refresher import Refresher, RunResult
        from kanban.server import background_tick
        ran = []
        refresher = Refresher(self.paths, self.app.store, self.app.index, self.app.prs,
                              lambda cid: ran.append(cid) or RunResult(True, "ok"), self.app.clock)
        self.app.request_refresh("test-card")
        background_tick(self.app, refresher)
        self.assertEqual(ran, ["test-card"])
        self.assertEqual(json.loads(self.get("/api/board")[1])["rows"][0]["columns"][1]["cards"][0]["refresh"]["state"], "ok")

    def test_background_tick_observes_between_refresh_runs(self):
        from kanban.server import background_tick

        from kanban.refresher import Job, RunResult

        class FakeRefresher:
            def __init__(self):
                self.left, self.log = 3, []

            def take_requests(self):
                pass

            def schedule_passes(self):
                pass

            def observe(self):
                self.log.append("observe")

            def start_job(self):
                if not self.left:
                    return None
                self.left -= 1
                return Job(f"c{self.left}", "scheduled", "scheduled pass")

            def runner(self, card_id):
                return RunResult(True, "ok")

            def finish_job(self, job, result):
                self.log.append("finish")
        refresher = FakeRefresher()
        self.app.refresh_prs = lambda force=False: refresher.log.append("poll")
        background_tick(self.app, refresher)
        # PR changes the poller thread read during a run are looked at after every finished run;
        # the refresh loop itself does not read GitHub.
        log = refresher.log
        self.assertEqual((log.count("finish"), log.count("poll")), (3, 0))
        for i, step in enumerate(log):
            if step == "finish":
                self.assertEqual(log[i + 1], "observe")

    def test_background_tick_runs_three_refreshes_at_once(self):
        import threading
        from kanban.refresher import Refresher, RunResult
        from kanban.server import PARALLEL_RUNS, background_tick
        self.assertEqual(PARALLEL_RUNS, 3)
        for i in range(4):
            self.app.store.save(make_card(id=f"p{i}"), None)
        barrier = threading.Barrier(3, timeout=5)   # only runs that are under way at the same time pass it
        lock, active, peak, ran = threading.Lock(), [0], [0], []

        def runner(card_id):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            try:
                if card_id != "p3":
                    barrier.wait()
                return RunResult(True, "ok")
            finally:
                with lock:
                    active[0] -= 1
                    ran.append(card_id)
        refresher = Refresher(self.paths, self.app.store, self.app.index, self.app.prs, runner, self.app.clock)
        for i in range(4):
            self.app.request_refresh(f"p{i}")
        background_tick(self.app, refresher)
        self.assertEqual((sorted(ran), peak[0]), (["p0", "p1", "p2", "p3"], 3))
        self.assertEqual({c: refresher.status()["cards"][c]["state"] for c in ran}, {c: "ok" for c in ran})

    def test_pr_poller_reads_on_request_at_once_and_on_its_interval(self):
        from kanban.server import PR_REFRESH_SECONDS, pr_poll_step
        calls = []
        self.app.refresh_prs = lambda force=False: calls.append(force)
        self.assertFalse(self.app.pr_wake.is_set())
        self.assertEqual(self.app.act("prs", {})["requested"], "prs")
        self.assertTrue(self.app.pr_wake.is_set())                    # the server's poller wakes at once
        last = pr_poll_step(self.app, last_poll=1000.0, now=1001.0)    # a request: a forced read now
        last = pr_poll_step(self.app, last_poll=last, now=1002.0)      # taken once; the interval has not passed
        pr_poll_step(self.app, last_poll=last, now=1001.0 + PR_REFRESH_SECONDS)
        self.assertEqual(calls, [True, False])

    def test_refresh_prs_watches_sources_too(self):
        calls = []
        self.app.prs.run_gh = lambda args: calls.append(args[2]) or '{"state": "OPEN", "comments": []}'
        self.app.act("source", {"card": "test-card", "url": "https://github.com/example-org/app/issues/9"})
        self.app.refresh_prs()
        self.assertIn("https://github.com/example-org/app/issues/9", calls)

    def test_refused_action_is_logged(self):
        self.post({"action": "move", "card": "test-card", "stage": "nope"}, token=self.token)
        self.post({"action": "move", "card": "test-card", "stage": "code", "mtime_ns": "1"}, token=self.token)
        log = self.paths.server_log.read_text(encoding="utf-8")
        self.assertIn("action move card test-card -> 400", log)
        self.assertIn("-> 409 card changed since loaded", log)

    def test_bad_refresher_state_does_not_stop_the_background_loop(self):
        import threading
        from unittest import mock
        from kanban import server
        stop = threading.Event()
        tries = []
        def broken(app):
            tries.append(1)
            if len(tries) >= 2:
                stop.set()
            raise ValueError("bad refresh.json")
        with mock.patch.object(server, "make_refresher", broken), mock.patch.object(server, "TICK_SECONDS", 0):
            server._background(self.app, stop)      # must return, not raise
        self.assertEqual(len(tries), 2)

    def test_background_tick_runs_due_intake(self):
        from kanban.refresher import Refresher, RunResult
        from kanban.server import background_tick
        class FakeIntake:
            runs = 0
            def due(self):
                return self.runs == 0
            def run(self):
                self.runs += 1
        intake = FakeIntake()
        refresher = Refresher(self.paths, self.app.store, self.app.index, self.app.prs,
                              lambda cid: RunResult(True, "ok"), self.app.clock)
        background_tick(self.app, refresher, intake=intake)
        background_tick(self.app, refresher, intake=intake)
        self.assertEqual(intake.runs, 1)

    def test_bad_action_400(self):
        self.assertEqual(self.post({"action": "move", "card": "test-card", "stage": "nope"}, token=self.token)[0], 400)
        self.assertEqual(self.post({"action": "explode"}, token=self.token)[0], 400)
        self.assertEqual(self.post({"action": "move", "card": "../x", "stage": "code"}, token=self.token)[0], 400)

    def test_card_page_has_token_and_csp(self):
        with urllib.request.urlopen(self.base + "/card/test-card") as r:
            html = r.read().decode()
            self.assertIn("script-src 'self'", r.headers["Content-Security-Policy"])
        self.assertIn(self.token, html)
        self.assertIn("<title>card</title>", html)
        for path in ("/card/", "/card/Bad_Id", "/card/a/b", "/card/..%2Fx"):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self.get(path)
            self.assertEqual(ctx.exception.code, 404)

    def test_static_only_whitelisted(self):
        self.assertEqual(self.get("/static/common.js")[0], 200)
        for path in ("/static/../kanban/app.py", "/static/index.html", "/nothing"):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self.get(path)
            self.assertEqual(ctx.exception.code, 404)

    def test_a_page_for_a_workgroup_member_with_nothing_to_show(self):
        import urllib.error
        status, html = self.get("/card/test-card/none/pr")
        self.assertEqual(status, 200)
        for text in ("This card has no PR yet.", '<a href="/card/test-card">', "test-card",
                     f'<meta name="board-token" content="{self.token}">',   # the page saves the link you paste
                     '<script src="/static/nothing.js"></script>', '<input id="link"'):
            self.assertIn(text, html)
        self.assertIn("has no source", self.get("/card/test-card/none/source")[1])
        for path in ("/card/test-card/none/other", "/card/test-card/none/", "/card/x%3Cb%3E/none/pr"):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self.get(path)
            self.assertEqual(ctx.exception.code, 404)

    def test_the_nothing_page_script_is_served(self):
        from kanban.server import WEB_DIR
        script = (WEB_DIR / "nothing.js").read_bytes()
        (self.paths.board_home / "web" / "nothing.js").write_bytes(script)
        self.assertEqual(self.get("/static/nothing.js"), (200, script.decode()))

    def test_card_pages_follow_a_link_added_to_the_card(self):
        import urllib.error
        import urllib.parse
        pages = lambda: json.loads(self.get("/api/card-pages?card=test-card")[1])["pages"]
        card = self.base.replace(str(self.port), "4747") + "/card/test-card"
        self.assertEqual((pages()["pr"], pages()["source"]), (card + "/none/pr", card + "/none/source"))
        pr = "https://github.com/example-org/app/pull/7"
        for _ in range(2):                                              # the second time adds nothing
            self.assertEqual(self.post({"action": "add-link", "card": "test-card", "url": pr + "/files#x"}, token=self.token)[0], 200)
        self.assertEqual(self.app.store.load("test-card")[0].links, [pr])   # the PR of the pasted sub-page
        self.assertEqual((pages()["pr"], pages()["files"]), (pr, pr + "/files"))
        self.assertEqual(self.post({"action": "add-link", "card": "test-card", "url": "not a link"}, token=self.token)[0], 400)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.get("/api/card-pages?card=no-such-card")
        self.assertEqual(ctx.exception.code, 404)

    def test_the_pages_have_the_board_icon(self):
        import urllib.request
        from kanban.server import WEB_DIR
        icon = (WEB_DIR / "icon.svg").read_bytes()
        (self.paths.board_home / "web" / "icon.svg").write_bytes(icon)
        with urllib.request.urlopen(self.base + "/static/icon.svg") as r:
            self.assertEqual((r.status, r.headers["Content-Type"], r.read()), (200, "image/svg+xml", icon))
        for page in ("index.html", "card.html"):
            self.assertIn('<link rel="icon" type="image/svg+xml" href="/static/icon.svg">', (WEB_DIR / page).read_text())
        # The extension has its own copy (Chrome loads only its folder): the two stay the same picture.
        self.assertEqual((WEB_DIR.parent / "extension" / "icons" / "icon.svg").read_bytes(), icon)

    def test_foreign_host_header_403(self):
        import http.client
        for path in ("/", "/api/board", "/api/version", "/static/common.js"):
            conn = http.client.HTTPConnection("127.0.0.1", self.port)
            conn.request("GET", path, headers={"Host": f"evil.example:{self.port}"})
            resp = conn.getresponse()
            self.assertEqual(resp.status, 403, path)
            self.assertNotIn(self.token, resp.read().decode())
            conn.close()
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        conn.request("POST", "/api/action", body=b'{"action":"move","card":"test-card","stage":"code"}',
                     headers={"Host": f"evil.example:{self.port}", "X-Board-Token": self.token,
                              "Origin": self.base, "Content-Type": "application/json"})
        self.assertEqual(conn.getresponse().status, 403)
        conn.close()
        self.assertEqual(self.get("/")[0], 200)   # the real host still works

    def test_refuses_non_local_host(self):
        with self.assertRaises(ValueError):
            make_server(self.app, host="0.0.0.0", port=0)


if __name__ == "__main__":
    unittest.main()
