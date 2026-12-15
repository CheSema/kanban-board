"""Drives the real curses loop in a pseudo-terminal: the parts TuiState tests cannot reach."""
import fcntl
import os
import pty
import select
import struct
import sys
import termios
import time
import unittest
from pathlib import Path

from kanban.store import Store
from tests.helpers import make_card, temp_paths

REPO = Path(__file__).resolve().parent.parent


class TuiPtyTest(unittest.TestCase):
    def start(self, paths):
        pid, fd = pty.fork()
        if pid == 0:
            os.environ.update(KANBAN_BOARD_HOME=str(paths.board_home), KANBAN_CLAUDE_HOME=str(paths.claude_home),
                              TERM="xterm-256color", ESCDELAY="25")
            os.chdir(REPO)
            os.execv(sys.executable, [sys.executable, "board", "tui"])
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 140, 0, 0))
        self.addCleanup(os.close, fd)
        return pid, fd

    def read(self, fd, secs):
        out, end = b"", time.time() + secs
        while time.time() < end:
            if select.select([fd], [], [], 0.05)[0]:
                try:
                    out += os.read(fd, 65536)
                except OSError:
                    break
        return out.decode("utf-8", "replace")

    def test_prompt_waits_for_input_then_moves(self):
        paths = temp_paths(self)
        Store(paths).save(make_card(id="t", title="Card T"), None)
        pid, fd = self.start(paths)
        self.read(fd, 1.0)
        os.write(fd, b"m")
        self.assertIn("Move to", self.read(fd, 1.2))          # longer than the 500 ms poll timeout
        os.write(fd, b"code\r")
        self.read(fd, 1.0)
        os.write(fd, b"q")
        self.read(fd, 1.0)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)
        self.assertEqual(Store(paths).load("t")[0].stage, "code")

    def test_filter_and_unlinked_panel(self):
        paths = temp_paths(self)
        Store(paths).save(make_card(id="t", title="Card T"), None)
        pid, fd = self.start(paths)
        self.read(fd, 1.0)
        os.write(fd, b"/")
        self.read(fd, 0.5)
        os.write(fd, b"k:review mine\r")
        self.assertIn("k:review", self.read(fd, 1.0))
        os.write(fd, b"u")
        self.assertIn("Unlinked", self.read(fd, 1.0))
        os.write(fd, b"q")
        self.read(fd, 1.0)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)

    def test_enter_on_card_without_session_asks(self):
        paths = temp_paths(self)
        Store(paths).save(make_card(id="t", title="Card T"), None)
        pid, fd = self.start(paths)
        self.read(fd, 1.0)
        os.write(fd, b"\r")
        self.assertIn("No session", self.read(fd, 1.0))
        os.write(fd, b"\r")                                  # empty answer cancels
        self.read(fd, 0.5)
        os.write(fd, b"q")
        self.read(fd, 1.0)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)
        self.assertEqual(Store(paths).load("t")[0].sessions, [])

    def test_show_view_draws_summary(self):
        paths = temp_paths(self)
        Store(paths).save(make_card(id="t", title="Card T", source="https://github.com/example-org/app/issues/5",
                                    summary="Waiting for CI on #1\nNext: merge", summary_updated="2026-12-14T10:00:00Z",
                                    summary_by="refresher"), None)
        pid, fd = self.start(paths)
        self.read(fd, 1.0)
        os.write(fd, b"s")
        screen = self.read(fd, 1.0)
        self.assertIn("Waiting", screen)
        self.assertIn("merge", screen)
        os.write(fd, b"q")
        self.read(fd, 1.0)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)


if __name__ == "__main__":
    unittest.main()
