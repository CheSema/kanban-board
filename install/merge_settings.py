#!/opt/homebrew/bin/python3
"""Merges the board's Claude Code hooks (install/hooks.json) into a settings.json.

Keeps every existing hook, adds the board hook once per event, sets cleanupPeriodDays,
and writes a timestamped backup first. Running it twice changes nothing.
Usage: merge_settings.py [path to settings.json, default ~/.claude/settings.json]
"""
import json
import os
import shutil
import tempfile
import sys
from datetime import datetime
from pathlib import Path

SNIPPET = Path(__file__).resolve().parent / "hooks.json"
BOARD = Path(__file__).resolve().parent.parent / "board"   # the board command of this checkout


def merge(settings: dict, snippet: dict) -> dict:
    out = dict(settings)
    out["cleanupPeriodDays"] = snippet["cleanupPeriodDays"]
    hooks = {k: list(v) for k, v in out.get("hooks", {}).items()}
    for event, matchers in snippet["hooks"].items():
        present = {h.get("command") for m in hooks.get(event, []) for h in m.get("hooks", [])}
        for m in matchers:
            if any(h["command"] not in present for h in m["hooks"]):
                hooks.setdefault(event, []).append(m)
    out["hooks"] = hooks
    return out


def main() -> int:
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "~/.claude/settings.json").expanduser()
    settings = json.loads(path.read_text(encoding="utf-8"))
    # hooks.json names the board command as {BOARD}: the hooks call the board of this checkout.
    merged = merge(settings, json.loads(SNIPPET.read_text(encoding="utf-8").replace("{BOARD}", str(BOARD))))
    if merged == settings:
        print(f"{path}: already up to date")
        return 0
    mode = path.stat().st_mode & 0o777
    backup = path.with_name(f"{path.name}.bak-{datetime.now().strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(path, backup)  # copy2 keeps the mode: the backup is as private as the original
    # settings.json can hold secrets: write through a private temp file, then give it the original mode.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(merged, indent=2, ensure_ascii=False) + "\n")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
    print(f"{path}: merged the board hooks (backup: {backup.name})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
