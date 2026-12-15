#!/bin/bash
# Installs the board: data folders, the launchd agent (web board at login), and the /task command.
# The Claude hooks are printed at the end: merge them into ~/.claude/settings.json yourself.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
BOARD_HOME="$HOME/.orch/brain/board"
LABEL="com.orch.kanban"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
TASK_CMD="$HOME/.claude/commands/task.md"

mkdir -p "$BOARD_HOME/cards" "$BOARD_HOME/live" "$BOARD_HOME/cache" "$HOME/Library/LaunchAgents" "$HOME/.claude/commands"

if [ -e "$TASK_CMD" ] && ! cmp -s "$REPO/install/task.md" "$TASK_CMD"; then
    echo "install: $TASK_CMD exists and differs from install/task.md; not overwriting it" >&2
    exit 1
fi
cp "$REPO/install/task.md" "$TASK_CMD"

# The plist names the board command and the log as {BOARD} and {LOG}.
sed -e "s|{BOARD}|$REPO/board|g" -e "s|{LOG}|$BOARD_HOME/server.log|g" "$REPO/install/$LABEL.plist" > "$PLIST"
if launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1; then
    launchctl bootout "gui/$(id -u)/$LABEL"
    # bootout returns before the job is gone; bootstrap fails with "Input/output error" until then.
    for _ in $(seq 50); do
        launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || break
        sleep 0.1
    done
fi
launchctl bootstrap "gui/$(id -u)" "$PLIST"

echo "Board: http://127.0.0.1:4747 (log: $BOARD_HOME/server.log)"
echo
echo "Next: run $REPO/install/merge_settings.py to add the Claude hooks to ~/.claude/settings.json."
