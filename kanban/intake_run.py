"""The intake's agent run: a locked-down headless Claude that lists Slack and Linear tasks.

It has only read tools of two MCP servers (no shell, no files, no board commands) and replies
with JSON; the reply is validated here before anything becomes a card.
"""
import json
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from kanban.intake import AgentResult, clean_title, norm_url
from kanban.background import default_find_claude
from kanban.paths import Paths

REPO = Path(__file__).resolve().parent.parent
MCP_CONFIG = REPO / "install" / "intake-mcp.json"
PROMPT_FILE = Path(__file__).resolve().parent / "intake_prompt.md"
IDENTITY_FILE = "intake-identity.json"   # in the board directory, not in this repository
SINCE_DAYS = 2
MAX_ITEMS = 20
TIMEOUT = 600
INTAKE_TOOLS = (
    "mcp__plugin_linear_linear__list_issues",
    "mcp__plugin_linear_linear__get_issue",
    "mcp__plugin_linear_linear__whoami",
    "mcp__plugin_slack_slack__slack_search_public_and_private",
    "mcp__plugin_slack_slack__slack_read_thread",
)
_URL_OK = re.compile(r"^https://([a-z0-9-]+\.slack\.com|linear\.app)/\S+$")
_SLACK_USER_OK = re.compile(r"^[UW][A-Z0-9]{6,20}$")
_NAME_OK = re.compile(r"^[^\W\d_][\w .'-]{0,39}$")


def load_identity(paths: Paths):
    """(slack_user, name) the prompt searches for; ValueError when the local file is missing or wrong."""
    path = paths.board_home / IDENTITY_FILE
    hint = f'write {path} as {{"slack_user": "<your Slack member ID>", "name": "<your first name>"}}'
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        slack_user, name = data["slack_user"], data["name"]
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError(f"no intake identity: {hint}") from None
    if not (isinstance(slack_user, str) and _SLACK_USER_OK.match(slack_user)
            and isinstance(name, str) and _NAME_OK.match(name)):
        raise ValueError(f"invalid intake identity: {hint}")
    return slack_user, name


def build_prompt(since: str, slack_user: str, name: str) -> str:
    text = PROMPT_FILE.read_text(encoding="utf-8")
    for key, value in (("{since}", since), ("{slack_user}", slack_user), ("{name}", name)):
        text = text.replace(key, value)
    return text


def build_command(claude: str, prompt: str, mcp_config: Path = MCP_CONFIG) -> list:
    return [claude, "-p", prompt, "--model", "sonnet", "--no-session-persistence", "--output-format", "json",
            "--max-budget-usd", "0.50", "--permission-mode", "dontAsk", "--setting-sources", "",
            "--strict-mcp-config", "--mcp-config", str(mcp_config), "--allowedTools", *INTAKE_TOOLS]


def parse_items(text: str):
    """(items, detail) from the agent's reply; raises ValueError when there is no JSON object.

    The detail names what did not become an item: invalid or surplus items and unreadable sources."""
    try:
        data = json.loads(text[text.index("{"):text.rindex("}") + 1])
        raw_items = data["items"]
        if not isinstance(raw_items, list):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        raise ValueError("no JSON items in the reply") from None
    items, dropped = [], 0
    for raw in raw_items:
        if not (isinstance(raw, dict) and isinstance(raw.get("url"), str) and _URL_OK.match(raw["url"])
                and isinstance(raw.get("title"), str) and raw["title"].strip()):
            dropped += 1
            continue
        items.append({"url": norm_url(raw["url"]), "title": clean_title(raw["title"]),
                      "why": str(raw.get("why") or "")[:200]})
    dropped += max(0, len(items) - MAX_ITEMS)
    parts = [f"{dropped} items dropped (invalid, or over {MAX_ITEMS})"] if dropped else []
    unreadable = data.get("unreadable")
    if isinstance(unreadable, list) and unreadable:
        parts.append("unreadable: " + "; ".join(clean_title(str(u))[:100] for u in unreadable[:5]))
    return items[:MAX_ITEMS], "; ".join(parts)


def run_intake_agent(paths: Paths, run: Callable = subprocess.run,
                     clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                     find_claude: Callable[[], Optional[str]] = default_find_claude) -> AgentResult:
    claude = find_claude()
    if not claude:
        return AgentResult(False, [], "claude not found")
    try:
        slack_user, name = load_identity(paths)
    except ValueError as e:
        return AgentResult(False, [], str(e))
    since = (clock() - timedelta(days=SINCE_DAYS)).date().isoformat()
    workdir = paths.cache_dir / "intake-cwd"   # empty: nothing local to read
    workdir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update(KANBAN_REFRESH="1")   # the board hook ignores this run
    try:
        done = run(build_command(claude, build_prompt(since, slack_user, name)), cwd=str(workdir), env=env, capture_output=True,
                   text=True, timeout=TIMEOUT, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return AgentResult(False, [], f"timeout after {TIMEOUT} s")
    try:
        out = json.loads(done.stdout)
    except (ValueError, TypeError):
        return AgentResult(False, [], f"exit {done.returncode}: {(done.stderr or done.stdout or '')[-300:]}")
    cost = float(out.get("total_cost_usd") or 0.0)
    if out.get("is_error"):
        return AgentResult(False, [], f"{out.get('subtype') or 'error'}: {str(out.get('result') or '')[-300:]}", cost)
    try:
        items, detail = parse_items(str(out.get("result") or ""))
    except ValueError as e:
        return AgentResult(False, [], f"{e}: {str(out.get('result') or '')[:200]}", cost)
    return AgentResult(True, items, detail, cost)
