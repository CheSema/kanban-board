"""Claude Code hook: keeps live records and card links current.

Wired to SessionStart, SessionEnd and UserPromptSubmit. It never breaks the user's
session: internal errors go to hook.log and the hook exits 0. The one blocking exit
is '/task <unknown card>' (exit 2 with a message).

When a linked session starts or resumes, or /task links it, the hook shows the card's source
page in the Browser member of the session's iTerm2 workgroup (user.browserURL).

It also names a linked session after its card ("<card-id>: <role>", see naming.py): at
SessionStart for startup, resume and fork, and at UserPromptSubmit when the name changed,
for example after /task, a link or role change on the board, or /clear.
"""
import json
import os
import re
import subprocess
import sys
import time
import traceback
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Mapping, Optional

from kanban import actions
from kanban.background import Tabs
from kanban.live import LiveRecord, LiveRegistry
from kanban.brief import Reminders, card_brief
from kanban.naming import AppliedNames, card_for, name_for
from kanban.pages import MEMBERS, SentPages, card_pages
from kanban.prstatus import PRStatusCache
from kanban.paths import Paths
from kanban.sessions import SessionIndex
from kanban.store import CARD_ID_RE, ConflictError, Store

TASK_RE = re.compile(r"^/task\s+(\S+)\s*$")
# SessionStart sources where Claude Code applies hookSpecificOutput.sessionTitle.
TITLE_SOURCES = ("startup", "resume", "fork")


@dataclass
class HookDeps:
    paths: Paths
    store: Store
    registry: LiveRegistry
    index: SessionIndex
    now: datetime
    claude_pid: Optional[int]
    # Shows a URL in a member of an iTerm2 session's workgroup: (iTerm2 session id, member, variable, url).
    # None turns it off (tests).
    show_page: Optional[Callable[[str, str, str, str], None]] = None
    # Names an iTerm2 tab: (iTerm2 session id, name). None turns it off (tests).
    name_tab: Optional[Callable[[str, str], None]] = None
    # Finishes the tab setup when the tab is not in its workgroup yet: (iTerm2 session id, session id).
    later: Optional[Callable[[str, str], None]] = None


def show_in_workgroup(iterm_session: str, peer: str, variable: str, url: str) -> None:
    """Set the URL variable of the workgroup member `peer` of an iTerm2 session: its browser goes there.
    it2 finds a member only in the workgroup of "its own" tab, which it reads from TERM_SESSION_ID. A
    background session does not run in a tab, so the tab is named here."""
    from kanban.launcher import IT2
    subprocess.run([IT2, "session", "set-var", "--session", iterm_session, "--peer-name", peer, variable, url],
                   check=True, capture_output=True, text=True, timeout=5,
                   env={**os.environ, "TERM_SESSION_ID": f"w0t0p0:{iterm_session}"})


TAB_NAME_MAX = 100


def name_iterm_tab(iterm_session: str, name: str) -> None:
    from kanban.launcher import IT2
    subprocess.run([IT2, "session", "set-name", "--session", iterm_session, name], check=True, capture_output=True,
                   timeout=5)


def _tab(paths: Paths, env: Mapping[str, str], session_id: str) -> str:
    """The iTerm2 tab that shows the session, or "". A session in a plain tab has it in its environment.
    A background session has none: the tab that attached to it wrote its id down (attach.py)."""
    iterm = env.get("ITERM_SESSION_ID", "")
    if ":" in iterm:
        return iterm.split(":", 1)[1]
    try:
        return Tabs(paths).get(session_id)
    except ValueError:
        return ""


def _name_tab(deps: "HookDeps", env: Mapping[str, str], cards: list, session_id: str) -> None:
    """Name the session's iTerm2 tab after its card. A tab the board opens belongs to a workgroup, and
    iTerm2 names it "Chat" after the command starts, over any title the terminal got before; a name
    set through the iTerm2 API stays."""
    if deps.name_tab is None:
        return
    tab = _tab(deps.paths, env, session_id)
    name = name_for(cards, session_id)
    if not tab or name is None:
        return
    clean = "".join(ch for ch in name if ch.isprintable())[:TAB_NAME_MAX]
    try:
        deps.name_tab(tab, clean)
    except Exception as e:   # no iTerm2: the session goes on
        log(deps.paths, f"name the tab of {session_id}: {e}")


def _not_in_workgroup(e: Exception) -> bool:
    """The it2 error of a tab that is in no workgroup (yet)."""
    detail = " ".join(str(getattr(e, "stderr", "") or "").split())
    return "in a workgroup" in detail and "member named" not in detail


def _spelled(url: str, form: str) -> str:
    """The same page in another spelling: an empty fragment added. An address with its own fragment stays."""
    return url if "#" in url else url + form


def _set_pages(paths: Paths, show: Callable, iterm_session: str, urls: dict, session_id: str,
               changed_only: bool = False) -> bool:
    """Point the workgroup members at the card's pages. False: the tab is not in its workgroup yet.
    A member the workgroup does not have is skipped. A page that iTerm2 did not take is not recorded:
    the next prompt sends it again.

    changed_only (every prompt): send only the pages that differ from the ones this tab got before, and
    nothing to a tab that is known to be in no workgroup.
    Otherwise every page is sent, and in another spelling than the last time (with or without an empty
    fragment): iTerm2 can lose a page, and it does not load an address that it believes it has loaded.
    A member that shows the page stays on it: only the fragment changes."""
    sent = SentPages(paths)
    last = sent.get(session_id)
    if last.get("iterm") != iterm_session:
        last = {}
    if changed_only and last.get("workgroup") is False:
        return False
    got = dict(last.get("pages", {}))
    form = last.get("form", "")
    if not changed_only:
        form = "#" if got and form == "" else ""
    for peer, variable, key in MEMBERS:
        if changed_only and got.get(peer) == urls[key]:
            continue
        try:
            show(iterm_session, peer, variable, _spelled(urls[key], form))
        except Exception as e:   # no iTerm2, no such member: the session goes on
            if _not_in_workgroup(e):
                return False     # iTerm2 puts the tab into the workgroup a moment after Claude starts
            detail = " ".join(str(getattr(e, "stderr", "") or "").split())
            if "No such session" in detail:
                Tabs(paths).forget(session_id, iterm_session)   # the tab is closed: the session has no tab now
                return True
            if "has no member named" not in detail:
                got.pop(peer, None)
                log(paths, f"show {urls[key]} in {peer} for {session_id}: {detail or e}")
                if isinstance(e, subprocess.TimeoutExpired):
                    break        # iTerm2 does not answer: no wait for every member
                continue
        got[peer] = urls[key]
    sent.set(session_id, iterm_session, got, form=form)
    return True


def _show_card_page(deps: "HookDeps", env: Mapping[str, str], session_id: str, card=None, update: bool = False,
                    starting: bool = False) -> None:
    """Point the members of the session's workgroup (Card, Source, PR, Files, CI) at the card's pages.
    starting (a session start): the tab may be new, and iTerm2 loses a page that is set before the tab's
    members are ready, so the background helper sets the pages when the tab is ready (see tab_setup).
    update (every prompt): only the pages that changed since the tab got them, and no helper."""
    if deps.show_page is None:
        return
    iterm_session = _tab(deps.paths, env, session_id)
    if not iterm_session:
        return
    if starting and ":" not in env.get("ITERM_SESSION_ID", ""):
        return   # a background session: the tab that attaches to it starts the helper itself (attach.py)
    if card is None:
        found = card_for([c for c, _ in deps.store.load_all().cards], session_id)
        card = found[0] if found else None
    if card is None:
        return
    if starting and deps.later is not None:
        deps.later(iterm_session, session_id)
        return
    done = _set_pages(deps.paths, deps.show_page, iterm_session, card_pages(card, PRStatusCache(deps.paths)), session_id,
                      changed_only=update)
    if not done and not update and deps.later is not None:
        deps.later(iterm_session, session_id)


POLL_SECONDS = 0.25  # between two questions "is the tab in its workgroup?"
SETUP_TRIES = 100    # about 30 seconds with the time of the questions
# When the helper sends the pages, in seconds after the tab is in its workgroup. iTerm2 makes the members
# of a new tab one after another and has no sign for "ready"; a page that comes too early is lost. So the
# pages go out at once and three more times: each pass repairs what the pass before lost.
PASS_AT = (0, 2, 5, 10)
PROBE_VARIABLE = "user.boardProbe"   # a variable no member shows


def _in_workgroup(show: Callable, iterm_session: str) -> bool:
    """Asks iTerm2 with a variable that no member shows. A page variable would do harm here: iTerm2
    (3.7.10) loses the page of a member when the page is set before the member is ready, and it does
    not load the same address a second time."""
    try:
        show(iterm_session, MEMBERS[0][0], PROBE_VARIABLE, "1")
    except Exception as e:
        return "has no member named" in " ".join(str(getattr(e, "stderr", "") or "").split())
    return True


def tab_setup(paths: Paths, iterm_session: str, session_id: str, show: Callable = show_in_workgroup,
              name: Callable = name_iterm_tab, sleep: Callable = time.sleep) -> None:
    """Wait until the session's tab is in its workgroup, then set the members' pages (in several passes,
    PASS_AT) and the tab name (the workgroup names the tab "Chat" when it takes it in).
    Run by the background helper."""
    store = Store(paths)
    for _ in range(SETUP_TRIES):
        if card_for([c for c, _ in store.load_all().cards], session_id) is None:
            return
        if _in_workgroup(show, iterm_session):
            break
        sleep(POLL_SECONDS)
    else:
        # Remembered, so that the prompts of this session do not try again one by one.
        SentPages(paths).set(session_id, iterm_session, {}, workgroup=False)
        log(paths, f"tab {iterm_session} of {session_id} is not in a workgroup after {SETUP_TRIES} tries: its members have no pages")
        return
    before = 0
    for number, at in enumerate(PASS_AT):
        if at > before:
            sleep(at - before)
        before = at
        cards = [c for c, _ in store.load_all().cards]
        found = card_for(cards, session_id)
        if found is None:
            return
        # Every pass spells the pages the other way (see _set_pages): iTerm2 loads a page it lost, and a
        # member that shows its page stays on it.
        if not _set_pages(paths, show, iterm_session, card_pages(found[0], PRStatusCache(paths)), session_id):
            log(paths, f"tab {iterm_session} of {session_id} left its workgroup before it got its pages")
            return
        if number in (0, len(PASS_AT) - 1):   # the workgroup names the tab "Chat" while it makes its members
            clean = "".join(ch for ch in name_for(cards, session_id) if ch.isprintable())[:TAB_NAME_MAX]
            try:
                name(iterm_session, clean)
            except Exception as e:
                log(paths, f"name the tab of {session_id}: {e}")


def finish_tab_later(iterm_session: str, session_id: str) -> None:
    """Start the helper that runs tab_setup, detached: the hook must return at once."""
    board = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "board")
    subprocess.Popen([board, "tab-setup", iterm_session, session_id], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def log(paths: Paths, message: str) -> None:
    paths.board_home.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(paths.hook_log, "a", encoding="utf-8") as f:
        f.write(f"{stamp} {message}\n")


def _ps(pid: int):
    out = subprocess.run(["ps", "-o", "ppid=", "-o", "comm=", "-p", str(pid)],
                         capture_output=True, text=True, check=True).stdout.strip()
    ppid, _, comm = out.partition(" ")
    return int(ppid), comm.strip()


def find_claude_pid(start_pid: int, ps: Callable[[int], tuple] = _ps) -> Optional[int]:
    pid = start_pid
    for _ in range(10):
        ppid, comm = ps(pid)
        # A background session names its process "claude bg-spare". Its parents are also named after
        # claude (the pty host, the background service), so the first match from below is the session.
        name = os.path.basename(comm)
        if name == "claude" or name.startswith("claude "):
            return pid
        if ppid <= 1:
            return None
        pid = ppid
    return None


def _cards_linking(store: Store, session_id: str) -> list:
    return [c.id for c, _ in store.load_all().cards if any(s.id == session_id for s in c.sessions)]


def _inherit(deps: HookDeps, prev_id: str, new_id: str) -> None:
    linked_at = actions.iso_now(deps.now)
    for card_id in _cards_linking(deps.store, prev_id):
        def fn(card, card_id=card_id):
            old = next(s for s in card.sessions if s.id == prev_id)
            card = actions.link(card, new_id, old.title, linked_at)
            card = actions.set_role(card, new_id, old.role)
            # The tab moved on: the cleared session goes to "Old sessions" (user decision 2026-12-14).
            return actions.set_current(card, prev_id, False)
        _mutate_retrying(deps, card_id, fn)


def _mutate_retrying(deps: HookDeps, card_id: str, fn) -> None:
    # A card can change between our read and write (Claude, the page); read it again once.
    try:
        actions.mutate(deps.store, card_id, fn, deps.now)
    except ConflictError:
        actions.mutate(deps.store, card_id, fn, deps.now)


def _new_title(deps: HookDeps, cards: list, session_id: str) -> Optional[str]:
    """The name for the session after its card, or None when no card links it or the hook
    already set this name (a name from /rename stays until the link or role changes)."""
    name = name_for(cards, session_id)
    if name is None:
        return None
    names = AppliedNames(deps.paths)
    if names.get(session_id) == name:
        return None
    names.set(session_id, name)
    return name


def _output(event_name: str, title: Optional[str] = None, context: Optional[str] = None) -> Optional[dict]:
    spec = {"hookEventName": event_name}
    if title:
        spec["sessionTitle"] = title
    if context:
        spec["additionalContext"] = context
    return {"hookSpecificOutput": spec} if len(spec) > 1 else None


def _brief(deps: HookDeps, cards: list, session_id: str) -> Optional[str]:
    """The card brief for a session its card links (None: no card); the reminder clock restarts."""
    found = card_for(cards, session_id)
    if found is None:
        return None
    Reminders(deps.paths).set(session_id, deps.now.timestamp())
    return card_brief(found[0])


def handle(event: dict, env: Mapping[str, str], deps: HookDeps):
    """Returns (exit code, message for stderr, JSON output for stdout or None)."""
    name = event.get("hook_event_name")
    session_id = event.get("session_id", "")
    if name == "SessionStart":
        pid = deps.claude_pid or 0
        if not pid:
            log(deps.paths, f"SessionStart {session_id}: claude process not found")
        if event.get("source") != "clear":
            # A cleared session's record must survive until this start takes it over (below).
            deps.registry.forget_stale()
        deps.registry.start(LiveRecord(session_id=session_id, cwd=event.get("cwd", ""),
                                       iterm_session_id=env.get("ITERM_SESSION_ID", ""), pid=pid,
                                       started=actions.iso_now(deps.now)))
        if event.get("source") == "clear":
            prev = deps.registry.take_cleared(pid) if pid else None
            if prev is None:
                log(deps.paths, f"SessionStart {session_id}: clear without previous session (pid {pid})")
            else:
                _inherit(deps, prev.session_id, session_id)
        cards = [c for c, _ in deps.store.load_all().cards]
        brief = _brief(deps, cards, session_id)   # also after /clear and a compaction: the context is new
        _name_tab(deps, env, cards, session_id)   # at every start: a resumed session is in a new tab
        if event.get("source") not in TITLE_SOURCES:
            return 0, "", _output(name, context=brief)   # after /clear the next prompt names the session
        _show_card_page(deps, env, session_id, starting=True)
        return 0, "", _output(name, title=_new_title(deps, cards, session_id), context=brief)
    if name == "SessionEnd":
        deps.registry.end(session_id, event.get("reason", ""), deps.claude_pid or 0)
        return 0, "", None
    if name == "UserPromptSubmit":
        m = TASK_RE.match(event.get("prompt", ""))
        if m:
            card_id = m.group(1)
            if not CARD_ID_RE.match(card_id) or not deps.store.exists(card_id):
                return 2, f"board: no card '{card_id}'. Run: board list", None
            deps.index.refresh()
            info = deps.index.get(session_id)
            title = info.title if info and info.title else None
            try:
                _mutate_retrying(deps, card_id,
                                 lambda c: actions.link(c, session_id, title, actions.iso_now(deps.now)))
            except Exception as e:  # the user asked for this link: say it failed instead of pretending
                log(deps.paths, f"/task {card_id} for {session_id} failed: {e}")
                return 2, f"board: could not link this session to '{card_id}': {e}. Try /task again.", None
            _show_card_page(deps, env, session_id, deps.store.load(card_id)[0])
            cards = [c for c, _ in deps.store.load_all().cards]
            _name_tab(deps, env, cards, session_id)
            return 0, "", _output(name, title=_new_title(deps, cards, session_id),
                                  context=_brief(deps, cards, session_id))
        cards = [c for c, _ in deps.store.load_all().cards]
        found = card_for(cards, session_id)
        if found and Reminders(deps.paths).get(session_id) == float("-inf"):
            # The session has no brief yet: its card linked it after it started (a new background session,
            # a link made on the board). This prompt brings the brief.
            reminder = _brief(deps, cards, session_id)
        else:
            reminder = Reminders(deps.paths).due(found[0], session_id, deps.now) if found else None
        title = _new_title(deps, cards, session_id)
        if title:
            _name_tab(deps, env, cards, session_id)   # the name changed (a new role, a new link)
        if found:
            _show_card_page(deps, env, session_id, found[0], update=True)   # a new PR or source reaches its tab
        return 0, "", _output(name, title=title, context=reminder)
    return 0, "", None


def main(stdin=None, env: Optional[Mapping[str, str]] = None, paths: Optional[Paths] = None) -> int:
    if (os.environ if env is None else env).get("KANBAN_REFRESH") == "1":
        return 0  # a background refresh run is not a user session
    paths = paths or Paths.default()
    try:
        event = json.load(stdin or sys.stdin)
        # Session start and end need the Claude process; looking it up costs ~90 ms, too much for every prompt.
        pid = find_claude_pid(os.getppid()) if event.get("hook_event_name") in ("SessionStart", "SessionEnd") else None
        deps = HookDeps(paths=paths, store=Store(paths), registry=LiveRegistry(paths),
                        index=SessionIndex(paths), now=datetime.now(timezone.utc), claude_pid=pid,
                        show_page=show_in_workgroup, name_tab=name_iterm_tab,
                        later=finish_tab_later)
        code, err, out = handle(event, os.environ if env is None else env, deps)
        if err:
            print(err, file=sys.stderr)
        if out:
            print(json.dumps(out))
        return code
    except Exception:
        try:
            log(paths, "error: " + traceback.format_exc().replace("\n", " | "))
        except Exception:
            pass
        return 0
