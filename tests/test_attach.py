import unittest
from datetime import datetime, timezone

from kanban import attach
from kanban.background import Listed, Tabs
from kanban.store import Store
from tests.helpers import make_card, temp_paths

SID = "12ab34cd-1111-4111-8111-111111111111"
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
TAB_ENV = {"ITERM_SESSION_ID": "w0t4p0:TAB-1"}


class FakeBackground:
    def __init__(self, listing=None):
        self.listed = Listed(session_id=SID, background=True, short="12ab34cd", state="idle")
        self.known = {} if listing is None else listing
        self.calls = []

    def find_claude(self):
        return "/x/claude"

    def listing(self):
        return self.known

    def start(self, cwd, name, prompt=None):
        self.calls.append(("start", cwd, name) + ((prompt,) if prompt else ()))
        return self.listed

    def wake(self, cwd, session_id):
        self.calls.append(("wake", cwd, session_id))
        return self.listed

    def stop(self, session_id):
        self.calls.append(("stop", session_id))
        return True


class AttachTest(unittest.TestCase):
    def setUp(self):
        self.paths = temp_paths(self)
        self.store = Store(self.paths)
        self.store.save(make_card(id="c1", title="Fix retries", dir="/w/app"), None)
        self.later, self.ran = [], []

    def run_attach(self, background, env=TAB_ENV, **kw):
        attach.attach(self.paths, env, background, "/cwd", lambda tab, sid: self.later.append((tab, sid)),
                      execute=lambda path, argv: self.ran.append((path, argv)), now=NOW, **kw)

    def test_card_starts_a_session_links_it_and_attaches(self):
        b = FakeBackground()
        self.run_attach(b, card_id="c1")
        self.assertEqual(b.calls, [("start", "/w/app", "c1: Fix retries")])   # in the card's directory, by its name
        link, = self.store.load("c1")[0].sessions
        self.assertEqual((link.id, link.role, link.current), (SID, "Fix retries", True))
        self.assertEqual(Tabs(self.paths).get(SID), "TAB-1")                  # the session's tab is on record
        self.assertEqual(self.later, [("TAB-1", SID)])                        # the helper fills the tab's members
        self.assertEqual(self.ran, [("/x/claude", ["/x/claude", "attach", "12ab34cd"])])

    def test_review_card_starts_with_the_review_prompt(self):
        pr = "https://github.com/example-org/app/pull/7"
        self.store.save(make_card(id="rev-7", kind="review", stage="to-review", title="Add retries", source=pr), None)
        b = FakeBackground()
        self.run_attach(b, card_id="rev-7")
        (what, _, name, prompt), = b.calls
        self.assertEqual((what, name), ("start", "rev-7: Add retries"))
        self.assertTrue(prompt.startswith(f"Help me review {pr}."))
        self.assertEqual(self.store.load("rev-7")[0].sessions[0].id, SID)
        self.run_attach(b, card_id="rev-7", empty=True)                 # "Empty session": it waits for the user
        self.assertEqual(b.calls[1], ("start", "/work/app", "rev-7: Add retries"))

    def test_a_broken_review_prompt_starts_nothing(self):
        (self.paths.board_home / "review-prompt.md").write_text("no place for the link", encoding="utf-8")
        self.store.save(make_card(id="rev-7", kind="review", stage="to-review",
                                  source="https://github.com/example-org/app/pull/7"), None)
        b = FakeBackground()
        with self.assertRaises(ValueError):
            self.run_attach(b, card_id="rev-7")
        self.assertEqual((b.calls, self.ran, self.store.load("rev-7")[0].sessions), ([], [], []))

    def test_session_in_the_background_is_attached_as_it_is(self):
        b = FakeBackground(listing={SID: Listed(session_id=SID, background=True, short="12ab34cd", state="working")})
        self.run_attach(b, session_id=SID)
        self.assertEqual(b.calls, [])
        self.assertEqual(self.ran[0][1], ["/x/claude", "attach", "12ab34cd"])

    def test_stopped_background_session_is_attached_as_it_is(self):
        # Measured: `claude attach` starts a stopped background session again. No `--resume`, which could make a copy.
        b = FakeBackground(listing={SID: Listed(session_id=SID, background=True, short="12ab34cd", state="stopped")})
        self.run_attach(b, session_id=SID)
        self.assertEqual(b.calls, [])
        self.assertEqual(self.ran[0][1], ["/x/claude", "attach", "12ab34cd"])

    def test_link_is_tried_again_when_the_card_changed_meanwhile(self):
        from unittest import mock
        from kanban import actions
        from kanban.store import ConflictError
        real, tries = actions.mutate, []

        def flaky(*a, **k):
            tries.append(1)
            if len(tries) == 1:
                raise ConflictError("the card changed")
            return real(*a, **k)
        with mock.patch.object(actions, "mutate", flaky):
            self.run_attach(FakeBackground(), card_id="c1")
        self.assertEqual(len(tries), 2)
        self.assertEqual(self.store.load("c1")[0].sessions[0].id, SID)

    def test_session_that_the_card_cannot_link_is_stopped_and_named(self):
        from unittest import mock
        from kanban import actions
        from kanban.store import ConflictError
        b = FakeBackground()
        with mock.patch.object(actions, "mutate", side_effect=ConflictError("the card changed")), \
                self.assertRaises(ValueError) as ctx:
            self.run_attach(b, card_id="c1")
        # Without its link it would run on with no card, and the next click would start a second one.
        self.assertEqual(b.calls[-1], ("stop", SID))
        self.assertIn("12ab34cd", str(ctx.exception))
        self.assertEqual((self.ran, self.later, self.store.load("c1")[0].sessions), ([], [], []))

    def test_session_that_does_not_run_is_woken_in_the_current_directory(self):
        b = FakeBackground()
        self.run_attach(b, session_id=SID)
        self.assertEqual(b.calls, [("wake", "/cwd", SID)])
        self.assertEqual(self.ran[0][1], ["/x/claude", "attach", "12ab34cd"])

    def test_session_open_in_a_plain_tab_is_refused(self):
        b = FakeBackground(listing={SID: Listed(session_id=SID, background=False, short="", state="idle")})
        with self.assertRaises(ValueError) as ctx:
            self.run_attach(b, session_id=SID)
        self.assertIn("another tab", str(ctx.exception))
        self.assertEqual((b.calls, self.ran, self.later), ([], [], []))

    def test_outside_iterm_it_attaches_without_a_tab_record(self):
        b = FakeBackground()
        self.run_attach(b, env={}, session_id=SID)
        self.assertEqual(Tabs(self.paths).get(SID), "")
        self.assertEqual(self.later, [])
        self.assertEqual(len(self.ran), 1)

    def test_unknown_card_starts_nothing(self):
        b = FakeBackground()
        with self.assertRaises(Exception):
            self.run_attach(b, card_id="nope")
        self.assertEqual((b.calls, self.ran), ([], []))

    def test_nothing_to_attach_to_is_an_error(self):
        with self.assertRaises(ValueError):
            self.run_attach(FakeBackground())


if __name__ == "__main__":
    unittest.main()
