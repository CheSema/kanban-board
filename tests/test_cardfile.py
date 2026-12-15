import unittest

from kanban import cardfile
from kanban.model import CardError
from tests.helpers import make_card, make_session


class CardFileTest(unittest.TestCase):
    def test_round_trip_all_fields(self):
        card = make_card(
            stage="blocked",
            blocked_by="waits for #100003",
            resume_stage="pr",
            waiting_for="CI on #100003",
            waiting_since="2026-12-11",
            deferred_until="2026-12-20",
            deferred_reason="after the release",
            deadline="2027-01-14",
            memory="project_x.md",
            links=["https://github.com/example-org/app/pull/100003", "https://example.com/a\"b"],
            sessions=[make_session(1), make_session(2, current=False, role="old work")],
            body="Next step\n\n- [ ] one\n- [x] two\n",
        )
        self.assertEqual(cardfile.parse(cardfile.serialize(card), card.id), card)

    def test_cyrillic_round_trip(self):
        card = make_card(
            title="Настройка board",
            sessions=[make_session(1, title="Настройка board", role="бэкпорт 26.6")],
            body="Следующий шаг: проверить CI\n",
        )
        self.assertEqual(cardfile.parse(cardfile.serialize(card), card.id), card)

    def test_optional_none_fields_not_written(self):
        text = cardfile.serialize(make_card())
        self.assertNotIn("blocked_by", text)
        self.assertNotIn("deadline", text)
        self.assertNotIn("waiting_for", text)

    def test_missing_front_matter_raises(self):
        with self.assertRaises(CardError) as ctx:
            cardfile.parse("just text\n", "x")
        self.assertEqual(ctx.exception.card_id, "x")

    def test_bad_toml_raises(self):
        with self.assertRaises(CardError) as ctx:
            cardfile.parse('+++\ntitle = "unclosed\n+++\nbody\n', "x")
        self.assertIn("TOML", ctx.exception.message)

    def test_stage_of_other_row_rejected(self):
        text = cardfile.serialize(make_card(kind="fix", stage="code")).replace('kind = "fix"', 'kind = "review"')
        with self.assertRaises(CardError):
            cardfile.parse(text, "test-card")

    def test_blocked_requires_blocked_by_and_resume_stage(self):
        from kanban.model import validate
        with self.assertRaises(CardError):
            validate(make_card(stage="blocked", resume_stage="pr"))
        with self.assertRaises(CardError):
            validate(make_card(stage="blocked", blocked_by="x"))
        validate(make_card(stage="blocked", blocked_by="x", resume_stage="pr"))

    def test_bad_date_rejected(self):
        from kanban.model import validate
        with self.assertRaises(CardError):
            validate(make_card(deadline="2026-13-01"))

    def test_link_must_be_http_url(self):
        from kanban.model import validate
        for bad in ("javascript:alert(1)", "JaVaScRiPt:alert(1)", "data:text/html,x", "file:///etc/passwd", "no scheme"):
            with self.assertRaises(CardError, msg=bad):
                validate(make_card(links=[bad]))
        validate(make_card(links=["https://github.com/example-org/app/pull/1", "http://example.com/x"]))

    def test_priorities_p0_to_p4(self):
        from kanban.model import validate
        for p in ("P0", "P1", "P2", "P3", "P4"):
            validate(make_card(priority=p))
        with self.assertRaises(CardError):
            validate(make_card(priority="P5"))

    def test_summary_round_trip_cyrillic_multiline(self):
        card = make_card(source="https://github.com/example-org/app-private/issues/1003",
                         summary='Строка 1\nline 2: "quoted"', summary_updated="2026-12-14T12:00:00Z",
                         summary_by="refresher", updated_by="web")
        self.assertEqual(cardfile.parse(cardfile.serialize(card), card.id), card)

    def test_source_must_be_http_url(self):
        from kanban.model import validate
        with self.assertRaises(CardError):
            validate(make_card(source="javascript:x"))

    def test_summary_requires_summary_updated(self):
        from kanban.model import validate
        with self.assertRaises(CardError):
            validate(make_card(summary="text"))

    def test_unknown_updater_rejected(self):
        from kanban.model import validate
        with self.assertRaises(CardError):
            validate(make_card(updated_by="robot"))
        with self.assertRaises(CardError):
            validate(make_card(summary="t", summary_updated="2026-12-14T12:00:00Z", summary_by="robot"))

    def test_stage_new_in_both_rows(self):
        from kanban.model import validate
        validate(make_card(stage="new"))
        validate(make_card(kind="review", stage="new"))

    def test_duplicate_session_ids_rejected(self):
        from kanban.model import validate
        with self.assertRaises(CardError):
            validate(make_card(sessions=[make_session(1), make_session(1, role="other")]))


if __name__ == "__main__":
    unittest.main()
