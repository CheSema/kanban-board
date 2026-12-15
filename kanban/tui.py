"""Terminal board for an iTerm2 pane: one row of stages at a time, keyboard only.

TuiState is the pure part (selection and keys -> commands) and is unit tested;
run() is the curses loop that draws it and executes the commands through App.
"""
import calendar
import curses
import os
import shlex
import subprocess
import textwrap
import time
import unicodedata
from pathlib import Path

from kanban.view import Filters

ROWS = ("work", "review")
ROW_TITLES = {"work": "Work", "review": "Reviews"}
COL_MIN = 24
POLL_SECONDS = 2.0
LOOP_TIMEOUT_MS = 500
FIT_TAG = {"must": "[must] ", "best": "[best] "}   # reviews that fit the user, marked in the column
HELP = "←→↑↓ move  Tab row  Enter open  s show  r refresh  n new  m move  l link  e edit  / filter  u unlinked  q quit"
HELP_SHOW = "↑↓ session  Enter open  r refresh  e edit  s/Esc back  q quit"
HELP_UNLINKED = "↑↓ move  Enter open  l link to card  u back  q quit"
FILTER_HELP = "Filter: k:fix,security p:P0 mine <text> (empty: none)"


def parse_filter(text: str) -> Filters:
    """'k:fix,security p:P0 mine s3' -> kinds, priorities, my move, and the rest as text."""
    kinds, prios, mine, words = frozenset(), frozenset(), False, []
    for token in text.split():
        if token.startswith("k:"):
            kinds = frozenset(x for x in token[2:].split(",") if x)
        elif token.startswith("p:"):
            prios = frozenset(x for x in token[2:].split(",") if x)
        elif token == "mine":
            mine = True
        else:
            words.append(token)
    return Filters(kinds=kinds, priorities=prios, my_move=mine, text=" ".join(words))


def describe_filter(f: Filters) -> str:
    parts = []
    if f.kinds:
        parts.append("k:" + ",".join(sorted(f.kinds)))
    if f.priorities:
        parts.append("p:" + ",".join(sorted(f.priorities)))
    if f.my_move:
        parts.append("mine")
    if f.text:
        parts.append(f.text)
    return " ".join(parts)


def char_width(ch: str) -> int:
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def display_width(text: str) -> int:
    return sum(char_width(c) for c in text)


def cell_text(text: str, width: int) -> str:
    """Cut text to exactly `width` terminal cells (wide chars count 2), padding with spaces."""
    text = text.replace("\n", " ")
    if display_width(text) <= width:
        return text + " " * (width - display_width(text))
    out, used = [], 0
    for ch in text:
        w = char_width(ch)
        if used + w > width - 1:
            break
        out.append(ch)
        used += w
    out.append("…")
    used += 1
    return "".join(out) + " " * (width - used)


class TuiState:
    def __init__(self, board: dict, cards_dir: Path):
        self.cards_dir = Path(cards_dir)
        self.row = "work"
        self.col = 0
        self.card_index = 0
        self.scroll = 0
        self.filters = Filters()
        self.mode = "board"
        self.unlinked_index = 0
        self.show_index = 0
        self.board = board
        # Start where there is something to act on (the first column, "new", is often empty).
        self.col = next((i for i, c in enumerate(self.columns()) if c["cards"]), 0)

    def columns(self) -> list:
        return next(r["columns"] for r in self.board["rows"] if r["row"] == self.row)

    def current_card(self):
        cards = self.columns()[self.col]["cards"]
        return cards[self.card_index] if cards else None

    def _clamp(self) -> None:
        self.col = max(0, min(self.col, len(self.columns()) - 1))
        n = len(self.columns()[self.col]["cards"])
        self.card_index = max(0, min(self.card_index, n - 1)) if n else 0

    def set_board(self, board: dict) -> None:
        selected = self.current_card()
        self.board = board
        if selected:
            for ci, col in enumerate(self.columns()):
                for i, c in enumerate(col["cards"]):
                    if c["id"] == selected["id"]:
                        self.col, self.card_index = ci, i
                        return
        self._clamp()

    def _card_params(self, card, **extra) -> dict:
        return {"card": card["id"], **extra, "mtime_ns": card["mtime_ns"]}

    def _move_prompt(self, card):
        def then(stage):
            stage = stage.strip()
            if stage == "blocked":
                return ("prompt", {"label": "Blocked by", "then": lambda by: ("move", self._card_params(
                    card, stage="blocked", blocked_by=by.strip()))})
            if stage == "deferred":
                return ("prompt", {"label": "Deferred until YYYY-MM-DD (empty: no date)", "then": lambda until: (
                    "prompt", {"label": "Reason (optional)", "then": lambda reason: ("move", self._card_params(
                        card, stage="deferred", deferred_until=until.strip() or None,
                        deferred_reason=reason.strip() or None))})})
            return ("move", self._card_params(card, stage=stage)) if stage else None
        stages = " ".join(c["stage"] for c in self.columns())
        return ("prompt", {"label": f"Move to ({stages})", "then": then})

    def _link_prompt(self, card):
        unlinked = self.board.get("unlinked", [])[:9]

        def then(text):
            text = text.strip()
            if not text.isdigit() or not 1 <= int(text) <= len(unlinked):
                return None
            return ("link", self._card_params(card, session_id=unlinked[int(text) - 1]["session"]["id"]))
        names = "  ".join(f"{i + 1}:{u['session']['title'][:24] or u['session']['id'][:8]}"
                          for i, u in enumerate(unlinked))
        return ("prompt", {"label": f"Link session {names}", "then": then})

    def _unlinked_key(self, key: str):
        items = self.board.get("unlinked", [])
        if key == "q":
            return ("quit", {})
        if key in ("u", "\x1b"):
            self.mode = "board"
            return None
        if key == "KEY_UP":
            self.unlinked_index -= 1
        elif key == "KEY_DOWN":
            self.unlinked_index += 1
        self.unlinked_index = max(0, min(self.unlinked_index, len(items) - 1))
        if not items:
            return None
        item = items[self.unlinked_index]
        sid = item["session"]["id"]
        if key == "\n":
            return ("open", {"session_id": sid})
        if key == "l":
            if item["suggested_card"]:
                return ("link", {"card": item["suggested_card"], "session_id": sid})
            return ("prompt", {"label": "Link to card id",
                               "then": lambda cid: ("link", {"card": cid.strip(), "session_id": sid}) if cid.strip() else None})
        return None

    @staticmethod
    def show_sessions(card) -> list:
        return list(card["sessions"]) + list(card.get("old_sessions", []))

    def _show_key(self, key: str):
        card = self.current_card()
        if key == "q":
            return ("quit", {})
        if card is None or key in ("s", "\x1b"):
            self.mode = "board"
            return None
        sessions = self.show_sessions(card)
        if key == "KEY_UP":
            self.show_index -= 1
        elif key == "KEY_DOWN":
            self.show_index += 1
        self.show_index = max(0, min(self.show_index, len(sessions) - 1)) if sessions else 0
        if key == "\n" and sessions and not sessions[self.show_index]["expired"]:
            return ("open", {"session_id": sessions[self.show_index]["id"]})
        if key == "r":
            return ("refresh", {"card": card["id"]})
        if key == "e":
            return ("edit", {"path": str(self.cards_dir / f"{card['id']}.md")})
        return None

    def handle_key(self, key: str):
        if self.mode == "unlinked":
            return self._unlinked_key(key)
        if self.mode == "show":
            return self._show_key(key)
        card = self.current_card()
        if key == "KEY_LEFT":
            self.col -= 1
        elif key == "KEY_RIGHT":
            self.col += 1
        elif key == "KEY_UP":
            self.card_index -= 1
        elif key == "KEY_DOWN":
            self.card_index += 1
        elif key == "\t":
            self.row = ROWS[(ROWS.index(self.row) + 1) % len(ROWS)]
            self.col = self.card_index = self.scroll = 0
        elif key == "q":
            return ("quit", {})
        elif key == "/":
            return ("prompt", {"label": FILTER_HELP, "then": lambda t: ("filter", {"filters": parse_filter(t)})})
        elif key == "u":
            self.mode, self.unlinked_index = "unlinked", 0
            return None
        elif card is None:
            return None
        elif key == "\n":
            for s in card["sessions"]:
                if not s["expired"]:
                    return ("open", {"session_id": s["id"]})
            # Nothing to open: say so and offer to start one, so Enter never does nothing.
            return ("prompt", {"label": "No session on this card. Start a new one? (y/N)",
                               "then": lambda answer: ("start", self._card_params(card))
                               if answer.strip().lower() in ("y", "yes") else None})
        elif key == "n":
            return ("start", self._card_params(card))
        elif key == "m":
            return self._move_prompt(card)
        elif key == "l":
            return self._link_prompt(card)
        elif key == "e":
            return ("edit", {"path": str(self.cards_dir / f"{card['id']}.md")})
        elif key == "r":
            return ("refresh", {"card": card["id"]})
        elif key == "s":
            self.mode, self.show_index = "show", 0
            return None
        self._clamp()
        return None


# ---------------------------------------------------------------- curses part

def _key_name(ch) -> str:
    if isinstance(ch, int):
        if ch in (curses.KEY_ENTER, 10, 13):
            return "\n"
        return curses.keyname(ch).decode()
    return "\n" if ch in ("\r", "\n") else ch


def _read_line(stdscr, label: str):
    h, w = stdscr.getmaxyx()
    text = ""
    curses.curs_set(1)
    stdscr.timeout(-1)  # the main loop polls with a timeout; a prompt waits for the user
    try:
        while True:
            prompt = cell_text(f"{label}: {text}", w - 1)
            stdscr.addstr(h - 1, 0, prompt, curses.A_REVERSE)
            stdscr.move(h - 1, min(w - 2, display_width(f"{label}: {text}")))
            stdscr.refresh()
            ch = stdscr.get_wch()
            if ch in ("\n", "\r") or ch == curses.KEY_ENTER:
                return text
            if ch == "\x1b":
                return None
            if ch in ("\x7f", "\b") or ch == curses.KEY_BACKSPACE:
                text = text[:-1]
            elif isinstance(ch, str) and ch.isprintable():
                text += ch
    finally:
        stdscr.timeout(LOOP_TIMEOUT_MS)
        curses.curs_set(0)


def _session_line(card) -> str:
    live = sum(1 for s in card["sessions"] if s["live"])
    n = len(card["sessions"])
    if not n:
        return ""
    return f"{'●' if live else '○'} {n} session{'s' if n > 1 else ''}" + (f", {live} live" if live else "")


def _ago(iso) -> str:
    if not iso:
        return "expired"
    s = time.time() - calendar.timegm(time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ"))
    return f"{int(s // 60)} m" if s < 3600 else (f"{int(s // 3600)} h" if s < 86400 else f"{int(s // 86400)} d")


def _draw_unlinked(stdscr, st: TuiState, status: str) -> None:
    stdscr.erase()
    h, w = stdscr.getmaxyx()
    stdscr.addstr(0, 0, cell_text(" Board · Unlinked sessions", w - 1), curses.A_BOLD)
    items = st.board.get("unlinked", [])
    if not items:
        stdscr.addstr(2, 0, cell_text("  No unlinked sessions in the last 14 days.", w - 1))
    for i, item in enumerate(items[:max(0, h - 4)]):
        s = item["session"]
        sug = f"  → {item['suggested_card']}" if item["suggested_card"] else ""
        line = f"{'●' if s['live'] else '○'} {s['title'] or s['id'][:8]} · {_ago(s['last_activity'])} · {s['cwd']}{sug}"
        stdscr.addstr(1 + i, 0, cell_text(line, w - 1), curses.A_REVERSE if i == st.unlinked_index else 0)
    stdscr.addstr(h - 2, 0, cell_text(status, w - 1), curses.A_DIM)
    stdscr.addstr(h - 1, 0, cell_text(HELP_UNLINKED, w - 1), curses.A_DIM)
    stdscr.refresh()


def _show_lines(card, width: int) -> list:
    """(text, attribute key) lines of the card view."""
    lines = [(card["title"], "bold")]
    head = f"{card['priority']} {card['kind']}{' (security)' if card.get('security') and card['kind'] != 'security' else ''}" \
           f" · stage {card['stage']}"
    if card.get("fit"):
        head += f" · fit {card['fit']}: {card.get('fit_why') or ''}".rstrip()
    if card.get("deadline"):
        head += f" · due {card['deadline']}"
    lines.append((head, ""))
    if card.get("waiting"):
        lines.append((f"waiting {card['waiting']['days']} d: {card['waiting']['for']}", "warn"))
    if card.get("blocked_by"):
        lines.append((f"blocked by: {card['blocked_by']}", "red"))
    if card.get("source"):
        lines.append((f"source: {card.get('source_label') or ''}  {card['source']}", ""))
    if card.get("left"):
        left = card["left"]
        lines.append((("left: " if left["items"] else "") + left["text"], "red" if left["actionable"] else ""))
    if card.get("ci"):
        ci = card["ci"]
        lines.append((ci["text"], "red" if ci["state"] == "failed" and ci.get("verdict") != "unrelated" else "bold"))
    refresh = card.get("refresh")
    if refresh and refresh["state"] != "ok":
        lines.append((f"refresh: {refresh['state']} {refresh.get('reason', '')} {refresh.get('detail', '')}".rstrip(), "warn"))
    lines.append(("", ""))
    if card.get("summary"):
        lines.append((f"Summary ({_ago(card['summary_updated'])} ago, by {card['summary_by']}):", "bold"))
        for para in card["summary"].split("\n"):
            for chunk in textwrap.wrap(para, max(10, width - 4)) or [""]:
                lines.append(("  " + chunk, "dim" if card.get("summary_stale") else ""))
        lines.append(("", ""))
    if card["links"]:
        lines.append(("Links:", "bold"))
        for link in card["links"]:
            pr = link.get("pr")
            state = f"  [{pr['state']} checks:{pr['checks']} {pr['review']}]".rstrip() if pr else ""
            lines.append((f"  {link['url']}{state}", ""))
        lines.append(("", ""))
    if card.get("body"):
        lines.append(("Body:", "bold"))
        for para in card["body"].rstrip("\n").split("\n"):
            for chunk in textwrap.wrap(para, max(10, width - 4)) or [""]:
                lines.append(("  " + chunk, ""))
        lines.append(("", ""))
    lines.append(("Sessions:", "bold"))
    return lines


def _draw_show(stdscr, st: TuiState, status: str) -> None:
    stdscr.erase()
    h, w = stdscr.getmaxyx()
    card = st.current_card()
    if card is None:
        st.mode = "board"
        return
    attrs = {"bold": curses.A_BOLD, "dim": curses.A_DIM, "warn": curses.A_BOLD,
             "red": curses.color_pair(1), "": 0}
    lines = _show_lines(card, w - 1)
    sessions = st.show_sessions(card)
    y = 0
    for text, kind in lines:
        if y >= h - 3:
            break
        stdscr.addstr(y, 0, cell_text(text, w - 1), attrs[kind])
        y += 1
    if not sessions and y < h - 2:
        stdscr.addstr(y, 0, cell_text("  none (Enter on the board offers to start one)", w - 1), curses.A_DIM)
    for i, s in enumerate(sessions):
        if y >= h - 2:
            break
        old = " (old)" if i >= len(card["sessions"]) else ""
        dot = "●" if s["live"] else "○"
        when = "expired" if s["expired"] else _ago(s["last_activity"])
        text = f"  {dot} {s['role'] or s['title']} · {s['title']} · {when}{old}"
        stdscr.addstr(y, 0, cell_text(text, w - 1), curses.A_REVERSE if i == st.show_index else 0)
        y += 1
    stdscr.addstr(h - 2, 0, cell_text(status, w - 1), curses.A_DIM)
    stdscr.addstr(h - 1, 0, cell_text(HELP_SHOW, w - 1), curses.A_DIM)
    stdscr.refresh()


def _draw(stdscr, st: TuiState, status: str) -> None:
    if st.mode == "unlinked":
        return _draw_unlinked(stdscr, st, status)
    if st.mode == "show":
        return _draw_show(stdscr, st, status)
    stdscr.erase()
    h, w = stdscr.getmaxyx()
    shown = describe_filter(st.filters)
    unlinked = len(st.board.get("unlinked", []))
    title = f" Board · {ROW_TITLES[st.row]}" + (f" · filter: {shown}" if shown else "") + \
        (f" · {unlinked} unlinked (u)" if unlinked else "")
    stdscr.addstr(0, 0, cell_text(title, w - 1), curses.A_BOLD)
    y0 = 1
    if st.board["errors"]:
        e = st.board["errors"][0]
        msg = f"! {e['card'] + ': ' if e['card'] else ''}{e['message']}"
        if len(st.board["errors"]) > 1:
            msg += f"  (+{len(st.board['errors']) - 1} more)"
        stdscr.addstr(1, 0, cell_text(msg, w - 1), curses.color_pair(1))
        y0 = 2
    cols = st.columns()
    n_vis = max(1, (w - 1) // (COL_MIN + 1))
    width = max(COL_MIN, (w - 1) // min(n_vis, len(cols)) - 1)
    if st.col < st.scroll:
        st.scroll = st.col
    if st.col >= st.scroll + n_vis:
        st.scroll = st.col - n_vis + 1
    for i, col in enumerate(cols[st.scroll:st.scroll + n_vis]):
        ci = st.scroll + i
        x = i * (width + 1)
        head = f"{col['stage']} ({col['count']})"
        stdscr.addstr(y0, x, cell_text(head, width), curses.A_UNDERLINE | (curses.A_BOLD if ci == st.col else 0))
        y = y0 + 1
        for k, card in enumerate(col["cards"]):
            if y + 3 > h - 2:
                stdscr.addstr(y, x, cell_text(f"… {len(col['cards']) - k} more", width))
                break
            selected = ci == st.col and k == st.card_index
            attr = curses.A_REVERSE if selected else 0
            stdscr.addstr(y, x, cell_text(f"{card['priority']} {FIT_TAG.get(card.get('fit'), '')}{card['title']}", width),
                          attr | (curses.color_pair(1) if card["deadline_red"] else 0))
            summary_first = (card.get("summary") or "").split("\n")[0]
            detail = card["blocked_by"] and f"blocked: {card['blocked_by']}" or \
                (card["waiting"] and f"waiting {card['waiting']['days']} d: {card['waiting']['for']}") or \
                summary_first or card["next_step"]
            stdscr.addstr(y + 1, x, cell_text(f"  {detail}", width), attr | curses.A_DIM)
            stdscr.addstr(y + 2, x, cell_text(f"  {_session_line(card)}", width), attr | curses.A_DIM)
            y += 3
    more = []
    if st.scroll > 0:
        more.append("◀ more")
    if st.scroll + n_vis < len(cols):
        more.append("more ▶")
    stdscr.addstr(h - 2, 0, cell_text(f"{status}  {' '.join(more)}", w - 1), curses.A_DIM)
    stdscr.addstr(h - 1, 0, cell_text(HELP, w - 1), curses.A_DIM)
    stdscr.refresh()


def _loop(stdscr, app) -> None:
    curses.curs_set(0)
    curses.use_default_colors()
    curses.init_pair(1, curses.COLOR_RED, -1)
    stdscr.timeout(LOOP_TIMEOUT_MS)
    st = TuiState(app.board(), app.paths.cards_dir)
    status, last_poll = "", time.monotonic()
    while True:
        _draw(stdscr, st, status)
        try:
            ch = stdscr.get_wch()
        except curses.error:
            ch = None
        if ch is None:
            if time.monotonic() - last_poll >= POLL_SECONDS:
                last_poll = time.monotonic()
                try:
                    fresh = app.board(st.filters)
                except Exception as e:  # keep the board on screen; say what failed
                    status = f"refresh failed: {e}"
                    continue
                if fresh["version"] != st.board["version"]:
                    st.set_board(fresh)
            continue
        if ch == curses.KEY_RESIZE:
            continue
        cmd = st.handle_key(_key_name(ch))
        while cmd and cmd[0] == "prompt":
            text = _read_line(stdscr, cmd[1]["label"])
            cmd = cmd[1]["then"](text) if text is not None else None
        if not cmd:
            continue
        action, params = cmd
        status = ""
        try:
            if action == "quit":
                return
            if action == "filter":
                st.filters = params["filters"]
            elif action == "edit":
                curses.endwin()
                subprocess.call([*shlex.split(os.environ.get("EDITOR") or "vi"), params["path"]])
                stdscr.refresh()
            else:
                result = app.act(action, params)
                status = f"{action}: {result.get('result', 'ok')}"
        except Exception as e:  # shown to the user; the board keeps running
            status = f"error: {e}"
        try:
            st.set_board(app.board(st.filters))
        except Exception as e:
            status = f"refresh failed: {e}"


def run(app) -> int:
    curses.wrapper(_loop, app)
    return 0
