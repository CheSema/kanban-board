#!/opt/homebrew/bin/python3
"""Set up iTerm2's "Claude Code" workgroup for the board: add Card, Source, PR, Files, CI and Board; remove Diff and Code Review.

Each new member is a copy of the existing browser member (the one whose URL is a variable such as
\\(user.browserURL)), with its own name and URL variable; the board hook sets these variables when
a session that a card links starts. Run it once, from Terminal.app, with iTerm2 closed: iTerm2
writes its settings when it quits, so a change made while it runs would be lost.

  install/iterm_workgroup.py                       change iTerm2's settings (refuses while iTerm2 runs)
  install/iterm_workgroup.py --live                change them while iTerm2 runs
  install/iterm_workgroup.py --file in --out out   only transform a JSON file (for tests and a dry run)
"""
import argparse
import copy
import json
import plistlib
import subprocess
import sys
import time
import uuid
from pathlib import Path

DOMAIN = "com.googlecode.iterm2"
GROUP = "builtin.claudeCode"
BOARD_URL = "http://127.0.0.1:4747/"
# (member name, URL). The board hook sets the variables; "Board" is a fixed page.
MEMBERS = (("Card", "\\(user.cardURL)"), ("Source", "\\(user.sourceURL)"), ("PR", "\\(user.prURL)"),
           ("Files", "\\(user.filesURL)"), ("CI", "\\(user.ciURL)"), ("Board", BOARD_URL))
# Built-in members that do not work for sessions started in the main checkout; "Files" shows the PR's diff.
REMOVE = ("builtin.claudeCode.diff", "builtin.claudeCode.review")


def with_members(groups: list) -> tuple:
    """(the workgroups with the board's members in the Claude Code group, names added, names removed).
    The board's members come right after the chat, in the order of MEMBERS; other members stay."""
    groups = copy.deepcopy(groups)
    group = next((g for g in groups if g.get("uniqueIdentifier") == GROUP), None)
    if group is None:
        raise ValueError('no "Claude Code" workgroup in the iTerm2 settings')
    sessions = group["sessions"]
    browser = next((s for s in sessions if s.get("profileGUID") and "\\(user." in (s.get("urlString") or "")), None)
    if browser is None:
        raise ValueError("no browser member to copy: add one browser member to the workgroup in iTerm2 first")
    names = [name for name, _ in MEMBERS]
    by_name = {s.get("displayName"): s for s in sessions}
    added, removed, mine = [], [], []
    for name, url in MEMBERS:
        member = by_name.get(name)
        if member is None:
            member = copy.deepcopy(browser)
            member.update(displayName=name, urlString=url, uniqueIdentifier=str(uuid.uuid4()).upper())
            added.append(name)
        mine.append(member)
    root = [s for s in sessions if (s.get("kind") or {}).get("kind") == "root"]
    rest = []
    for s in sessions:
        if s in root or s.get("displayName") in names:
            continue
        if s.get("uniqueIdentifier") in REMOVE:
            removed.append(s.get("displayName"))
            continue
        rest.append(s)
    group["sessions"] = root + mine + rest
    return groups, added, removed


def iterm_running() -> bool:
    # `ps`, not `pgrep -x iTerm2`: pgrep does not find the iTerm2 process on macOS here.
    out = subprocess.run(["ps", "-axo", "comm="], check=True, capture_output=True, text=True).stdout
    return any(line.strip().endswith("/iTerm2") for line in out.splitlines())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--file", help="read the workgroups from this JSON file, not from iTerm2")
    ap.add_argument("--out", help="with --file: write the result here")
    ap.add_argument("--live", action="store_true",
                    help="change the settings while iTerm2 runs (new tabs use them at once; iTerm2 may write "
                         "its own copy back when it quits: then run this again)")
    args = ap.parse_args()
    try:
        if args.file:
            groups, added, removed = with_members(json.loads(Path(args.file).read_text(encoding="utf-8")))
            if args.out:
                Path(args.out).write_text(json.dumps(groups), encoding="utf-8")
        else:
            if iterm_running() and not args.live:
                raise ValueError("iTerm2 is running: quit it and run this from Terminal.app, or pass --live")
            prefs = plistlib.loads(subprocess.run(["defaults", "export", DOMAIN, "-"], check=True,
                                                  capture_output=True).stdout)
            old = prefs["Workgroups"]
            groups, added, removed = with_members(json.loads(old))
            if json.loads(old) != groups:
                backup = Path.home() / f".orch/brain/board/cache/iterm-workgroups-{time.strftime('%Y-%m-%dT%H%M%S')}.json"
                backup.write_bytes(old)
                data = json.dumps(groups, ensure_ascii=False).encode("utf-8")
                subprocess.run(["defaults", "write", DOMAIN, "Workgroups", "-data", data.hex()], check=True)
                print(f"old workgroups saved to {backup}")
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as e:
        print(f"iterm_workgroup: {e}", file=sys.stderr)
        return 1
    if added:
        print(f"added: {', '.join(added)}")
    if removed:
        print(f"removed: {', '.join(removed)}")
    if not added and not removed:
        print("nothing to change: the members are as they should be")
    return 0


if __name__ == "__main__":
    sys.exit(main())
