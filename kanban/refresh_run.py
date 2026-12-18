"""One background refresh of a card: a locked-down headless Claude run.

The command line is the security boundary: `dontAsk` refuses every tool outside allowed_tools(card),
no user or project settings are loaded (no allow rules, hooks or plugins), and the only MCP
server is Slack, reduced by the allowlist to reading one thread.
"""
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from kanban import config
from kanban.background import default_find_claude
from kanban.paths import Paths
from kanban.refresher import RunResult
from kanban.review_search import Interests
from kanban.store import Store

REPO = Path(__file__).resolve().parent.parent
MCP_CONFIG = REPO / "install" / "refresh-mcp.json"
PROMPT_FILE = Path(__file__).resolve().parent / "refresh_prompt.md"
TIMEOUT = 600

def allowed_tools(card_id: str, memory: Optional[str] = None, card_file: Optional[str] = None) -> tuple:
    """The run's whole allowlist. Every board rule names the one card; GitHub is read only through
    `board read`, which accepts the card's own links (raw `gh` would contact any host in a URL);
    of the memory folder (config: memory_dir) only the card's own note is readable."""
    memory_dir = config.get().memory_dir
    card_file = card_file or str(Paths.default().cards_dir / f"{card_id}.md")
    board = [f"Bash(board {cmd} {card_id}:*)" for cmd in ("summary", "move", "resume", "wait", "unwait", "set",
                                                           "source", "read", "ci", "fit")]
    memory_rule = ([f"Read(/{memory_dir}/{memory})"]
                   if memory_dir and memory and "/" not in memory and ".." not in memory else [])
    return (
        f"Read(/{card_file})",
        *memory_rule,
        *board,
        f"Bash(board show {card_id})",
        "mcp__plugin_slack_slack__slack_read_thread",
    )


# The lines of a summary (the board checks them: actions.run_summary). The examples use made-up numbers.
WORK_SHAPE = """  `What: <the task in one sentence: the problem or the goal. It stays the same from run to run.>`
  `Done: <the finished steps, newest first, with their dates; at most three. Leave the line out when nothing is done.>`
  `Open: <what is left, in order, and on whom or what it waits; at most three items. When only CI or the review is left: "Open: only CI and the review.">`
  `Next: <one command for the user's next action>`
  Good:
  What: A merge of a compact part reads one file through a buffer per column and overloads the object storage.
  Done: #101 (one buffer per merge) merged 2026-11-03; #102 (prefetch limits) merged 2026-11-04.
  Open: The retry budget change is written but has no PR; the reply to the customer waits for the figures.
  Next: Open the PR for the retry budget change
  Bad (one paragraph, CI and review detail, a hash, notes about the run):
  PR #102 is open at head f0d649d4. The AI review approved. CI: the tidy build failed, I could not read the log (timed out twice). Slack not used. Next: fix it"""

REVIEW_SHAPE = """  `What: <what the PR changes and why, in one sentence>`
  `Size: <files and changed lines in round numbers, the areas, tests or not; the risk in a few words>`
  `Decide: <what a reviewer must look at or decide; who reviews it already>`
  `Next: <one command for the user's next action>`
  Good:
  What: The PR counts the bytes that already move off a disk, so background moves stop at the configured share.
  Size: 4 files, about 120 lines, in the parts mover; one new integration test; low risk.
  Decide: Is the process-wide counter correct when a move fails half-way? No human reviewer yet.
  Next: Decide whether to review #103
  Bad (one paragraph, CI detail, notes about the run):
  PR #103 by someone fixes moves. 4 files. The CI AI review approved it and the checks I could see passed. Review not requested from you."""

REVIEW_SECTION = """## This is a review card: how well the review fits the user

The card is about a PR the user may review; the PR is the card's `source` or one of its links.
- Also read the list of files the PR changes: `board read {card_id} <pr-url> files`. Do not read the full diff.
- Then judge how well the review fits the user and record it: `board fit {card_id} <level> "<why, one line>"`.
  The user's GitHub login is `{login}`. The user's expert areas (component labels): {expert}. Areas the user knows, but less: {interested}.
  - `must`: the user has to review it: the PR requests a review from `{login}` by name (not only from a team), the PR is assigned to `{login}`, or someone in the PR asks `{login}` to review it.
  - `best`: the change is in the core code of the user's expert areas and needs an expert reviewer.
  - `ok`: it is in the user's areas, but another reviewer would do as well: small, mechanical, or mostly outside these areas.
  - `no`: not for the user: another component, or it touches the user's areas only at the edge.
  In the why, name what decided it: the requested reviewer, or the files and areas. Judge the fit on every refresh; change it only when the facts changed.

"""


def build_prompt(card_id: str, card_file: str, review: Optional[Interests] = None) -> str:
    text = PROMPT_FILE.read_text(encoding="utf-8").format(card_id=card_id, card_file=card_file,
                                                          memory_dir=config.get().memory_dir or "(no memory folder is configured)",
                                                          summary_shape=REVIEW_SHAPE if review is not None else WORK_SHAPE)
    if review is None:
        return text
    # The login and the labels are checked by Interests.load (a login, comp-* labels): safe in the prompt.
    section = REVIEW_SECTION.format(card_id=card_id, login=review.login, expert=", ".join(review.expert) or "none",
                                    interested=", ".join(review.interested) or "none")
    if "\n## Rules\n" not in text:
        raise ValueError("refresh_prompt.md has no '## Rules' section to put the review section before")
    return text.replace("\n## Rules\n", "\n" + section + "## Rules\n", 1)


def build_command(card_id: str, claude: str, mcp_config: Path = MCP_CONFIG, card_file: str = "",
                  memory: Optional[str] = None, review: Optional[Interests] = None) -> list:
    return [claude, "-p", build_prompt(card_id, card_file or f"~/.orch/brain/board/cards/{card_id}.md", review),
            "--model", "sonnet", "--no-session-persistence", "--output-format", "json",
            "--max-budget-usd", "0.50", "--permission-mode", "dontAsk", "--setting-sources", "",
            "--strict-mcp-config", "--mcp-config", str(mcp_config),
            "--allowedTools", *allowed_tools(card_id, memory, card_file or None)]


def _tail(text: str, n: int = 300) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:120] + " … " + text[-(n - 125):]


def run_refresh(paths: Paths, store: Store, card_id: str, run: Callable = subprocess.run,
                clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                find_claude: Callable[[], Optional[str]] = default_find_claude) -> RunResult:
    claude = find_claude()
    if not claude:
        return RunResult(False, "failed: claude not found")
    card, _ = store.load(card_id)
    review = None
    if card.kind == "review":
        try:
            review = Interests.load(paths.review_interests)   # the user's areas, to judge the fit
        except (OSError, ValueError, KeyError) as e:
            return RunResult(False, f"failed: {paths.review_interests.name}: {e}")
    start = clock().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    env = dict(os.environ)
    links_at_start = [*([card.source] if card.source else []), *card.links]
    env.update(KANBAN_REFRESH="1", KANBAN_REFRESH_START=start, KANBAN_REFRESH_CARD=card_id,
               KANBAN_REFRESH_LINKS=json.dumps(links_at_start), KANBAN_BOARD_HOME=str(paths.board_home),
               KANBAN_CLAUDE_HOME=str(paths.claude_home),
               PATH=f"{REPO}:/opt/homebrew/bin:{env.get('PATH', '/usr/bin:/bin')}")
    # Claude may read files in its working directory without asking; an empty folder keeps
    # the run to the allowlist (the card's own directory would expose a whole checkout).
    workdir = paths.cache_dir / "refresh-cwd"
    workdir.mkdir(parents=True, exist_ok=True)
    cwd = str(workdir)
    argv = build_command(card_id, claude, card_file=str(paths.cards_dir / f"{card_id}.md"), memory=card.memory,
                         review=review)
    try:
        done = run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=TIMEOUT, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return RunResult(False, f"failed: timeout after {TIMEOUT} s")
    try:
        out = json.loads(done.stdout)
    except (ValueError, TypeError):
        return RunResult(False, f"failed: exit {done.returncode}: {_tail(done.stderr or done.stdout)}")
    cost = float(out.get("total_cost_usd") or 0.0)
    result_text = str(out.get("result") or "")
    denials = out.get("permission_denials") or []
    if denials:
        first = denials[0]
        tool_input = first.get("tool_input") or {}
        what = tool_input.get("command") or tool_input.get("file_path") or json.dumps(tool_input)[:120]
        # Name the refused call first: it is what explains a failed run.
        result_text = f"refused: {first.get('tool_name')} {what} ({len(denials)} refused calls) | {result_text}"
    if not store.exists(card_id):
        return RunResult(False, "failed: the card was removed during the refresh", cost)
    after, _ = store.load(card_id)
    if after.updated > start and after.updated_by not in (None, "refresher"):
        return RunResult(False, "stopped: card changed during the refresh", cost)
    if out.get("is_error"):
        return RunResult(False, f"failed: {out.get('subtype') or 'error'}: {_tail(result_text)}", cost)
    if not (after.summary_by == "refresher" and after.summary_updated and after.summary_updated >= start):
        return RunResult(False, f"failed: the run wrote no summary: {_tail(result_text)}", cost)
    return RunResult(True, _tail(result_text, 200) or "updated", cost)
