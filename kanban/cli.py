"""Command line of the board. Claude, the hooks and scripts use it too."""
import argparse
import json
import os
import subprocess
import sys

from kanban.model import CardError
from kanban.store import ConflictError


def _activity_line(e: dict) -> str:
    from datetime import datetime, timezone
    try:
        when = datetime.strptime(e["time"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone()
        stamp = when.strftime("%Y-%m-%d %H:%M")
    except (KeyError, TypeError, ValueError):
        stamp = "?"
    what = f"{e.get('what', '?')} {e['card']}" if e.get("card") else e.get("what", "?")
    reason = f"{e['reason']}: " if e.get("reason") else ""
    return f"{stamp}  {what:<32} {e.get('result', '?'):<8} ${float(e.get('cost') or 0):.2f}  {reason}{e.get('detail', '')}"

SET_FIELDS = ("title", "kind", "priority", "deadline", "dir", "memory", "body")


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="board", description="Kanban board of tasks and their Claude sessions.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the web board")
    s.add_argument("--port", type=int, default=4747)
    sub.add_parser("tui", help="run the terminal board")
    sub.add_parser("hook", help="Claude Code hook (reads the event on stdin)")
    s = sub.add_parser("tab-setup", help="internal: finish the iTerm2 tab of a session once it is in its workgroup")
    s.add_argument("iterm_session")
    s.add_argument("session")
    s = sub.add_parser("attach", help="internal: what a tab of the board runs. It starts or wakes the background "
                                      "session, then attaches this terminal to it")
    s.add_argument("session", nargs="?")
    s.add_argument("--card", help="start a new session for this card")
    s.add_argument("--empty", action="store_true", help="with --card: no first prompt")
    sub.add_parser("detached", help="internal: this tab shows its session no more")
    s = sub.add_parser("list", help="list cards")
    s.add_argument("--json", action="store_true")
    s.add_argument("--archived", action="store_true", help="list archived cards instead")
    s = sub.add_parser("show", help="print a card file (archived cards too)")
    s.add_argument("card")
    s = sub.add_parser("archive", help="take a done card off the board; its outcome goes to archive.md")
    s.add_argument("card")
    s.add_argument("outcome", help="one line: what was done, PRs and backports, what was cleaned up, follow-ups")
    s = sub.add_parser("new", help="create a card: from a title, or from --source alone (the board fills in the rest)")
    s.add_argument("title", nargs="?")
    s.add_argument("--source", help="a GitHub issue, a PR or a Slack thread")
    s.add_argument("--kind", help="default: fix")
    s.add_argument("--priority", help="P0..P4, default P2")
    s.add_argument("--id")
    s.add_argument("--stage")
    s.add_argument("--dir")
    s.add_argument("--link", action="append", default=[])
    s.add_argument("--body")
    s = sub.add_parser("move", help="move a card to a stage")
    s.add_argument("card")
    s.add_argument("stage")
    s.add_argument("--blocked-by")
    s.add_argument("--until")
    s.add_argument("--reason")
    for name in ("resume", "unwait"):
        sub.add_parser(name).add_argument("card")
    s = sub.add_parser("start", help="open a tab with a new session of the card")
    s.add_argument("card")
    s.add_argument("--empty", action="store_true", help="a review card: without the review prompt")
    s = sub.add_parser("wait", help="set what the card waits for")
    s.add_argument("card")
    s.add_argument("text")
    for name in ("link", "unlink", "retire", "restore"):
        s = sub.add_parser(name)
        s.add_argument("card")
        s.add_argument("session")
    s = sub.add_parser("role", help="set a session's role on a card")
    s.add_argument("card")
    s.add_argument("session")
    s.add_argument("role")
    s = sub.add_parser("set", help="set card fields")
    s.add_argument("card")
    for name in SET_FIELDS:
        s.add_argument(f"--{name}")
    s.add_argument("--link", action="append", help="replaces all links when given")
    sub.add_parser("forget-stale", help="remove live records of Claude processes that are gone")
    s = sub.add_parser("source", help="set the source link of a card ('-' clears it)")
    s.add_argument("card")
    s.add_argument("url")
    s = sub.add_parser("summary", help="set the summary of a card")
    s.add_argument("card")
    s.add_argument("text")
    s = sub.add_parser("refresh", help="ask the refresher to refresh a card now")
    s.add_argument("card", nargs="?")
    s.add_argument("--all", action="store_true")
    sub.add_parser("refresher", help="print the refresher status")
    sub.add_parser("activity", help="list the last refresh and intake runs, newest first")
    sub.add_parser("prs", help="ask the board server to re-read every open PR and issue now")
    s = sub.add_parser("report", help="the weekly update: what you worked on in a period (default: this week from Monday)")
    s.add_argument("--since", help="first day, YYYY-MM-DD")
    s.add_argument("--until", help="last day, YYYY-MM-DD")
    s.add_argument("--details", action="store_true", help="one section per card with its stage moves, PR events and note")
    s = sub.add_parser("intake", help="look for new tasks now (asks the board server; --now runs it here)")
    s.add_argument("--now", action="store_true")
    s = sub.add_parser("reviews", help="look for suggested reviews now (asks the board server; --now runs it here)")
    s.add_argument("--now", action="store_true")
    s = sub.add_parser("ci", help="judge the current CI failure of a card: related, unrelated, or clear")
    s.add_argument("card")
    s.add_argument("verdict", choices=["related", "unrelated", "clear"])
    s.add_argument("note", nargs="?", default="")
    s = sub.add_parser("looked", help="a review card: you saw the author's answers; wait for the next answer or push")
    s.add_argument("card")
    s = sub.add_parser("fit", help="how well a review card fits you: must, best, ok, no, or clear")
    s.add_argument("card")
    s.add_argument("level", choices=["must", "best", "ok", "no", "clear"])
    s.add_argument("why", nargs="?", default="")
    s = sub.add_parser("read", help="read a GitHub link of a card (comments, checks, diff, files, or a run of its repo)")
    s.add_argument("card")
    s.add_argument("url")
    s.add_argument("what", nargs="?", default="", choices=["", "comments", "checks", "diff", "files", "run"])
    s = sub.add_parser("open", help="open a session in iTerm2")
    s.add_argument("session")
    s = sub.add_parser("close", help="stop a background session (its conversation stays); prints how many stopped")
    s.add_argument("session", nargs="?")
    s.add_argument("--all", action="store_true", help="every background session that a card links")
    s.add_argument("--no-tab", action="store_true",
                   help="the detached ones: every such session that no iTerm2 tab shows and that does nothing now")
    return ap


def _run(args, app) -> int:
    cmd = args.cmd
    if cmd == "list" and args.archived:
        cards = sorted((c for c, _ in app.store.load_all_archived().cards), key=lambda c: (c.archived, c.id))
        for c in cards:
            print(f"{c.archived}\t{c.priority}\t{c.id}\t{c.title}")
        return 0
    if cmd == "list":
        cards = sorted((c for c, _ in app.store.load_all().cards), key=lambda c: (c.stage, c.priority, c.id))
        if args.json:
            print(json.dumps([{"id": c.id, "title": c.title, "kind": c.kind, "stage": c.stage,
                               "priority": c.priority} for c in cards], ensure_ascii=False, indent=1))
        else:
            for c in cards:
                print(f"{c.stage}\t{c.priority}\t{c.id}\t{c.title}")
        for e in app.store.load_all().errors:
            print(f"board: {e}", file=sys.stderr)
        return 0
    if cmd == "read":
        pinned = os.environ.get("KANBAN_REFRESH_CARD") if os.environ.get("KANBAN_REFRESH") == "1" else None
        if pinned is not None and args.card != pinned:
            raise ValueError(f"a refresh run may only read card {pinned!r}")
        try:
            out = app.read_link(args.card, args.url, args.what)
        except subprocess.CalledProcessError as e:
            raise ValueError(f"gh failed: {(e.stderr or '').strip()[:300]}") from None
        sys.stdout.write(out if out.endswith("\n") or not out else out + "\n")
        return 0
    if cmd == "show":
        pinned = os.environ.get("KANBAN_REFRESH_CARD") if os.environ.get("KANBAN_REFRESH") == "1" else None
        if pinned is not None and args.card != pinned:
            raise ValueError(f"a refresh run may only read card {pinned!r}")
        sys.stdout.write(app.store.file_of(args.card).read_text(encoding="utf-8"))
        left = app.pr_left(args.card)
        if left is not None:
            # Review threads and their resolution are not in 'gh pr view': the board's poll has them.
            print(f"\n--- left on open PRs (board's GitHub poll): {left['text']}")
        return 0
    if cmd == "archive":
        print(app.act("archive", {"card": args.card, "outcome": args.outcome})["archived"])
        return 0
    if cmd == "new":
        r = app.act("new", {"title": args.title, "source": args.source, "kind": args.kind, "priority": args.priority,
                            "id": args.id, "stage": args.stage, "dir": args.dir, "links": args.link, "body": args.body})
        print(r["card"] + (" (already on the board)" if r.get("exists") else ""))
        return 0
    if cmd == "move":
        app.act("move", {"card": args.card, "stage": args.stage, "blocked_by": args.blocked_by,
                         "deferred_until": args.until, "deferred_reason": args.reason})
    elif cmd in ("resume", "unwait"):
        app.act(cmd, {"card": args.card})
    elif cmd == "start":
        app.act("start", {"card": args.card, "empty": args.empty})
    elif cmd == "wait":
        app.act("wait", {"card": args.card, "text": args.text})
    elif cmd in ("link", "unlink", "retire", "restore"):
        app.act(cmd, {"card": args.card, "session_id": args.session})
    elif cmd == "role":
        app.act("role", {"card": args.card, "session_id": args.session, "role": args.role})
    elif cmd == "set":
        fields = {k: getattr(args, k) for k in SET_FIELDS if getattr(args, k) is not None}
        if args.link is not None:
            fields["links"] = args.link
        app.act("set", {"card": args.card, "fields": fields})
    elif cmd == "source":
        app.act("source", {"card": args.card, "url": None if args.url == "-" else args.url})
    elif cmd == "summary":
        app.act("summary", {"card": args.card, "text": args.text})
    elif cmd == "refresh":
        if args.all == bool(args.card):
            raise ValueError("give a card id or --all")
        print(app.act("refresh", {"all": True} if args.all else {"card": args.card})["requested"])
    elif cmd == "looked":
        app.act("looked", {"card": args.card})
    elif cmd == "fit":
        app.act("fit", {"card": args.card, "level": args.level, "why": args.why})
    elif cmd == "ci":
        app.act("ci", {"card": args.card, "verdict": args.verdict, "note": args.note})
    elif cmd == "intake":
        if args.now:
            from kanban.server import make_intake
            result = make_intake(app).run()
            print(json.dumps(result, ensure_ascii=False, indent=1))
        else:
            app.act("intake", {})
            print("requested; the board server runs it within 15 s")
    elif cmd == "reviews":
        if args.now:
            from kanban.server import make_review_search
            print(json.dumps(make_review_search(app).run(), ensure_ascii=False, indent=1))
        else:
            app.act("reviews", {})
            print("requested; the board server runs it within 15 s")
    elif cmd == "report":
        found = app.report(args.since, args.until)
        sys.stdout.write(found["markdown"] if args.details else found["compact"]["markdown"])
    elif cmd == "prs":
        app.act("prs", {})
        print("requested; the board server re-reads the open PRs within 15 s")
    elif cmd == "activity":
        from kanban import activity
        entries = activity.recent(app.paths)
        print("\n".join(_activity_line(e) for e in entries) if entries else "no runs yet")
    elif cmd == "refresher":
        path = app.paths.cache_dir / "refresh.json"
        print(path.read_text(encoding="utf-8") if path.exists() else "{}")
    elif cmd == "forget-stale":
        print(f"removed {app.registry.forget_stale()} stale live records")
    elif cmd == "open":
        print(app.act("open", {"session_id": args.session})["result"])
    elif cmd == "close":
        if sum((bool(args.session), args.all, args.no_tab)) != 1:
            raise ValueError("close: give one session id, or --all, or --no-tab")
        if args.no_tab:
            r = app.act("close", {"all": True, "keep_tabs": True})
            print(f"{r['count']} closed; kept: {r['kept']} with an open tab, {r['working']} that work now")
        else:
            print(app.act("close", {"all": True} if args.all else {"session_id": args.session})["count"])
    return 0


def _attach(args) -> int:
    """Runs in a tab that the board opened. On success it does not return: it becomes `claude attach`."""
    from kanban import attach, hook
    from kanban.background import Background
    from kanban.paths import Paths
    paths = Paths.default()
    try:
        attach.attach(paths, os.environ, Background(), os.getcwd(), hook.finish_tab_later,
                      session_id=args.session, card_id=args.card, empty=args.empty)
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as e:
        hook.log(paths, f"attach {args.card or args.session}: {e}")
        print(f"board: the session did not open: {e}", file=sys.stderr)
        if sys.stdin.isatty():   # the tab closes when this command ends: keep the message on the screen
            input("Press Enter to close this tab. ")
        return 1
    return 0


def main(argv=None, app=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    args = _parser().parse_args(argv)
    if args.cmd == "hook":
        from kanban import hook
        return hook.main()
    if args.cmd == "tab-setup":
        from kanban import hook
        from kanban.paths import Paths
        if os.environ.get("KANBAN_REFRESH") == "1":
            return 0
        hook.tab_setup(Paths.default(), args.iterm_session, args.session)
        return 0
    if args.cmd == "attach":
        return _attach(args)
    if args.cmd == "detached":
        from kanban.background import Tabs
        from kanban.paths import Paths
        tab = os.environ.get("ITERM_SESSION_ID", "")
        if ":" in tab:
            Tabs(Paths.default()).forget_tab(tab.split(":", 1)[1])
        return 0
    from kanban.app import App
    from kanban.background import Background
    from kanban.paths import Paths
    app = app or App(Paths.default(), background=Background())
    if args.cmd == "serve":
        from kanban import server
        app.actor = "web"  # changes made through the page
        return server.serve(app, port=args.port)
    if args.cmd == "tui":
        from kanban import tui
        return tui.run(app)
    try:
        return _run(args, app)
    except (ValueError, CardError, ConflictError) as e:
        print(f"board: {e}", file=sys.stderr)
        return 1
    except KeyError as e:
        print(f"board: missing parameter {e.args[0]}", file=sys.stderr)
        return 1
