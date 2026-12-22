"""`board attach`: the command that an iTerm2 tab of the board runs.

It starts a background session for a card, or wakes a session that does not run, and then becomes
`claude attach`. The session is not a child of the tab: it goes on when the tab closes.
A new session of a review card starts with a first prompt (firstprompt.py): it works at once.

The tab does this, not the board server, because a background session gets the environment of the
command that started Claude Code's background service: a tab runs a login shell, the server does not.

Before it attaches, the command records which tab it is (Tabs) and starts the helper that fills the
members of the tab's workgroup: the session itself does not know its tab.
"""
import os
from datetime import datetime, timezone
from typing import Callable, Mapping, Optional

from kanban import actions
from kanban.background import Background, Listed, Tabs
from kanban.firstprompt import first_prompt
from kanban.naming import session_name
from kanban.paths import Paths
from kanban.store import ConflictError, Store


def _link(store: Store, card_id: str, session_id: str, now: datetime) -> None:
    def fn(card):
        return actions.link(card, session_id, None, actions.iso_now(now))
    try:
        actions.mutate(store, card_id, fn, now)
    except ConflictError:   # the card changed between the read and the write: read it again once
        actions.mutate(store, card_id, fn, now)


def prepare(paths: Paths, background: Background, cwd: str, session_id: Optional[str] = None,
            card_id: Optional[str] = None, now: Optional[datetime] = None, empty: bool = False) -> Listed:
    """The background session to attach to: a new one for the card (linked to it), or the given one,
    woken when it does not run. `empty`: the new session gets no first prompt and waits for the user.
    ValueError: there is nothing to attach to."""
    if card_id:
        store = Store(paths)
        card = store.load(card_id)[0]
        prompt = None if empty else first_prompt(paths, card)
        listed = background.start(card.dir, session_name(card.id, card.title), prompt)
        try:
            _link(store, card_id, listed.session_id, now or datetime.now(timezone.utc))
        except Exception as e:
            # Without its link the session would run on with no card, and the next click would start
            # a second one: stop it and say which one it was.
            try:
                background.stop(listed.session_id)
                fate = "it was stopped"
            except Exception as stop_error:
                fate = f"and it could not be stopped ({stop_error}): `claude stop {listed.short}` stops it"
            raise ValueError(f"session {listed.short} started, but card {card_id!r} could not link it ({e}); {fate}") from e
        return listed
    if not session_id:
        raise ValueError("attach: a session id or --card is required")
    listed = background.listing().get(session_id)
    if listed is None:
        return background.wake(cwd, session_id)
    # A stopped background session is still in the list. `claude attach` starts it again by itself
    # (measured 2026-12-18: stop, then attach: the session ran again under the same id), so no wake here.
    if not listed.background:
        raise ValueError("the session is open in another tab, not in the background")
    return listed


def attach(paths: Paths, env: Mapping[str, str], background: Background, cwd: str, later: Callable[[str, str], None],
           execute: Callable[[str, list], None] = os.execv, session_id: Optional[str] = None,
           card_id: Optional[str] = None, now: Optional[datetime] = None, empty: bool = False) -> None:
    listed = prepare(paths, background, cwd, session_id, card_id, now, empty)
    iterm = env.get("ITERM_SESSION_ID", "")
    if ":" in iterm:
        tab = iterm.split(":", 1)[1]
        Tabs(paths).set(listed.session_id, tab)
        later(tab, listed.session_id)   # fills the workgroup members and names the tab
    claude = background.find_claude()
    if not claude:
        raise ValueError("claude not found: not on PATH and not in ~/.local/bin")
    execute(claude, [claude, "attach", listed.short])
