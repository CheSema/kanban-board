"""Local HTTP server of the web board. Listens on 127.0.0.1 only.

Every request must name the board itself in its Host header (against DNS rebinding).
Every request that changes data or starts a process must also carry the page's random
token and an Origin of the board itself, so another web site cannot act on it.
"""
import json
import secrets
import sys
import threading
import time
import traceback
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from kanban import activity, config
from kanban.model import CardError
from kanban.pages import NOTHING
from kanban.refresher import RunResult
from kanban.store import CARD_ID_RE, ConflictError
from kanban.view import Filters

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
STATIC = {"common.js": "text/javascript; charset=utf-8", "board.js": "text/javascript; charset=utf-8",
          "card.js": "text/javascript; charset=utf-8",
          "style.css": "text/css; charset=utf-8", "icon.svg": "image/svg+xml",
          "nothing.js": "text/javascript; charset=utf-8"}
MAX_BODY = 1 << 20
PR_REFRESH_SECONDS = 60
PARALLEL_RUNS = 3   # refresh runs at the same time (user, 2026-12-15: the queue must not run one by one)
TICK_SECONDS = 15   # requests from the page or the CLI start within this time
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def _filters(query: str) -> Filters:
    q = parse_qs(query)

    def items(name):
        return frozenset(x for v in q.get(name, []) for x in v.split(",") if x)
    return Filters(kinds=items("kind"), priorities=items("priority"),
                   my_move=q.get("my_move", ["0"])[0] == "1", text=q.get("q", [""])[0])


def _nothing_page(card_id: str, what: str, token: str) -> str:
    """The page of an iTerm2 workgroup member when the card has nothing for it. Its script follows the
    card (it goes to the real page when the card gets it) and saves a link the user pastes. The card id
    is checked by the caller (CARD_ID_RE), so it is safe inside HTML."""
    headline, link_of = NOTHING[what]
    return ('<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
            f'<meta name="board-token" content="{token}">\n'
            f'<title>{card_id}: nothing to show</title>\n'
            '<link rel="icon" type="image/svg+xml" href="/static/icon.svg">\n'
            '<link rel="stylesheet" href="/static/style.css">\n</head>\n<body class="nothing-page">\n<main>\n'
            f'<h1>{headline}</h1>\n'
            f'<p>Paste the link of {link_of} here, or add it to the card. This tab goes there by itself.</p>\n'
            '<form id="form"><input id="link" type="url" required placeholder="https://…"> '
            '<button type="submit">Save on the card</button></form>\n<p id="note"></p>\n'
            f'<p><a href="/card/{card_id}">Open the card {card_id}</a></p>\n</main>\n'
            '<script src="/static/nothing.js"></script>\n</body>\n</html>\n')


def make_server(app, host: str = "127.0.0.1", port: int = 4747, web_dir: Path = WEB_DIR) -> ThreadingHTTPServer:
    if host not in ("127.0.0.1", "localhost"):
        raise ValueError("the board server listens on 127.0.0.1 only")
    token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send(self, status: int, body: bytes, ctype: str, extra: dict = None) -> None:
            self.send_response(status)
            for name, value in (extra or {}).items():
                self.send_header(name, value)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, obj) -> None:
            self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _local_names(self) -> set:
            bound = self.server.server_address[1]
            return {f"127.0.0.1:{bound}", f"localhost:{bound}"}

        def _host_ok(self) -> bool:
            # DNS rebinding: a foreign site whose name resolves to 127.0.0.1 sends its own Host.
            return self.headers.get("Host", "") in self._local_names()

        def do_GET(self):
            url = urlsplit(self.path)
            if not self._host_ok():
                return self._json(403, {"error": "forbidden"})
            try:
                page = None
                if url.path == "/":
                    page = "index.html"
                elif url.path.startswith("/card/") and CARD_ID_RE.match(url.path[len("/card/"):]):
                    page = "card.html"   # the card page: the script reads the card id from the path
                parts = url.path.split("/")   # /card/<id>/none/<what>: a workgroup member with nothing to show
                if (len(parts) == 5 and parts[1] == "card" and parts[3] == "none" and parts[4] in NOTHING
                        and CARD_ID_RE.match(parts[2])):
                    return self._send(200, _nothing_page(parts[2], parts[4], token).encode("utf-8"), "text/html; charset=utf-8",
                                      {"Content-Security-Policy": CSP})
                if page:
                    html = (web_dir / page).read_text(encoding="utf-8").replace("{{TOKEN}}", token)
                    return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8", {"Content-Security-Policy": CSP})
                if url.path.startswith("/static/") and url.path[len("/static/"):] in STATIC:
                    name = url.path[len("/static/"):]
                    return self._send(200, (web_dir / name).read_bytes(), STATIC[name])
                if url.path == "/api/board":
                    return self._json(200, app.board(_filters(url.query)))
                if url.path == "/api/activity":
                    return self._json(200, {"activity": activity.recent(app.paths)})
                if url.path == "/api/card-for":
                    return self._json(200, app.card_for(parse_qs(url.query).get("url", [""])[0]))
                if url.path == "/api/card-pages":
                    try:
                        return self._json(200, {"pages": app.pages(parse_qs(url.query).get("card", [""])[0])})
                    except KeyError:
                        return self._json(404, {"error": "no such card"})
                if url.path == "/api/report":
                    q = parse_qs(url.query)
                    try:
                        return self._json(200, app.report(q.get("since", [None])[0], q.get("until", [None])[0]))
                    except ValueError as e:
                        return self._json(400, {"error": str(e)})
                if url.path == "/api/version":
                    return self._json(200, {"version": app.board(Filters())["version"]})
                return self._json(404, {"error": "not found"})
            except Exception as e:
                traceback.print_exc(file=sys.stderr)
                return self._json(500, {"error": str(e)})

        def _refused(self, status: int, error: str, action, body) -> None:
            # A refused action is an answer, not a server error: log it so the user's report can be traced.
            card = body.get("card", "-") if isinstance(body, dict) else "-"
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
            try:
                with open(app.paths.server_log, "a", encoding="utf-8") as log:
                    log.write(f"{stamp} action {action} card {card} -> {status} {error}\n")
            except OSError:
                traceback.print_exc(file=sys.stderr)
            return self._json(status, {"error": error})

        def _allowed(self) -> bool:
            # The board's own pages, and the Chrome extensions the config allows (the browser sets the
            # Origin of an extension; a web page cannot claim it).
            origins = {f"http://{name}" for name in self._local_names()}
            origins |= {f"chrome-extension://{ext}" for ext in config.get().extension_ids}
            return (self._host_ok()
                    and secrets.compare_digest(self.headers.get("X-Board-Token", ""), token)
                    and self.headers.get("Origin", "") in origins)

        def do_POST(self):
            if urlsplit(self.path).path != "/api/action":
                return self._json(404, {"error": "not found"})
            if not self._allowed():
                return self._json(403, {"error": "forbidden"})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length > MAX_BODY:
                    return self._json(413, {"error": "request too large"})
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("request body must be a JSON object")
                action = body.pop("action", None)
                return self._json(200, app.act(action, body))
            except ConflictError:
                return self._refused(409, "card changed since loaded", locals().get("action"), locals().get("body"))
            except (ValueError, CardError) as e:
                return self._refused(400, str(e), locals().get("action"), locals().get("body"))
            except KeyError as e:
                return self._refused(400, f"missing parameter {e.args[0]}", locals().get("action"), locals().get("body"))
            except Exception as e:
                traceback.print_exc(file=sys.stderr)
                return self._json(500, {"error": str(e)})

    return ThreadingHTTPServer((host, port), Handler)


def pr_poll_step(app, last_poll: float, now: float) -> float:
    """One step of the PR poller: a requested read ("Read PRs") at once, else a poll of the stale links
    every PR_REFRESH_SECONDS. Returns the time of the last read."""
    request = app.paths.cache_dir / "prs-request"
    if request.exists():
        request.unlink(missing_ok=True)
        app.refresh_prs(force=True)
        app.apply_suggestions()   # the moves that the new states make obvious
        return now
    if now - last_poll >= PR_REFRESH_SECONDS:
        app.refresh_prs()
        app.apply_suggestions()
        return now
    return last_poll


def _pr_poller(app, stop: threading.Event) -> None:
    """Reads GitHub in its own thread: a refresh queue or the review search never delays it."""
    last = float("-inf")
    while not stop.is_set():
        try:
            last = pr_poll_step(app, last, time.time())
        except Exception:
            traceback.print_exc(file=sys.stderr)
        app.pr_wake.wait(TICK_SECONDS)
        app.pr_wake.clear()


def background_tick(app, refresher, stop: threading.Event = None, intake=None, reviews=None) -> None:
    """One step of the background loop: daily intake, hourly review search, feed the refresher, run due
    refreshes. GitHub's PR states come from the PR poller thread (_pr_poller)."""
    if intake is not None and intake.due():
        intake.run()
    if reviews is not None and reviews.due():
        reviews.run()
    refresher.take_requests()
    refresher.observe()
    refresher.schedule_passes()
    # Due refreshes, PARALLEL_RUNS at a time. Only this thread changes the refresher's state; the
    # pool threads only run the locked-down `claude -p` of one card each.
    pool = ThreadPoolExecutor(max_workers=PARALLEL_RUNS, thread_name_prefix="refresh")
    futures = {}
    try:
        while True:
            while len(futures) < PARALLEL_RUNS and not (stop and stop.is_set()):
                job = refresher.start_job()
                if job is None:
                    break
                futures[pool.submit(refresher.runner, job.card_id)] = job
            if not futures:
                break
            done, _ = wait(futures, return_when=FIRST_COMPLETED)
            for future in done:
                job = futures.pop(future)
                try:
                    result = future.result()
                except Exception as e:   # recorded on the card; the other runs go on
                    result = RunResult(False, f"failed: {e}")
                refresher.finish_job(job, result)
                refresher.observe()   # PR changes the poller read during the runs
                refresher.take_requests()   # a request made during a long run goes next
    finally:
        pool.shutdown(wait=False)


def _background(app, stop: threading.Event) -> None:
    refresher = intake = reviews = None
    while not stop.is_set():
        try:
            if refresher is None:
                refresher = make_refresher(app)   # here, not at server start: a bad state file must not stop the board
            if intake is None:
                intake = make_intake(app)
            if reviews is None:
                reviews = make_review_search(app)
            background_tick(app, refresher, stop=stop, intake=intake, reviews=reviews)
        except Exception:
            traceback.print_exc(file=sys.stderr)
        stop.wait(TICK_SECONDS)


def make_refresher(app):
    from datetime import datetime, timezone
    from functools import partial
    from kanban.refresh_run import run_refresh
    from kanban.refresher import Refresher
    from kanban.sessions import SessionIndex
    from kanban.store import Store
    store = Store(app.paths)
    # Own session index: the request threads use the App's under its lock.
    return Refresher(app.paths, store, SessionIndex(app.paths), app.prs, partial(run_refresh, app.paths, store),
                     lambda: datetime.now(timezone.utc))


def make_intake(app):
    from datetime import datetime, timezone
    from functools import partial
    from kanban.intake import Intake
    from kanban.intake_run import run_intake_agent
    from kanban.prstatus import gh_json
    from kanban.store import Store
    return Intake(app.paths, Store(app.paths), gh_json, partial(run_intake_agent, app.paths),
                  lambda: datetime.now(timezone.utc))


def make_review_search(app):
    from datetime import datetime, timezone
    from kanban.prstatus import gh_json
    from kanban.review_search import ReviewSearch
    from kanban.store import Store
    return ReviewSearch(app.paths, Store(app.paths), gh_json, lambda: datetime.now(timezone.utc))


def serve(app, port: int = 4747) -> int:
    server = make_server(app, port=port)
    stop = threading.Event()
    threading.Thread(target=_background, args=(app, stop), daemon=True).start()
    threading.Thread(target=_pr_poller, args=(app, stop), daemon=True).start()
    print(f"board: http://127.0.0.1:{server.server_address[1]}", file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()
    return 0
