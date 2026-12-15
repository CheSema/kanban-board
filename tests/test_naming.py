import unittest

from kanban.naming import AppliedNames, name_for, session_name
from tests.helpers import make_card, make_session, temp_paths

A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


class NamingTest(unittest.TestCase):
    def test_session_name_is_card_id_and_one_line_role(self):
        self.assertEqual(session_name("sec1-x", "investigate\n + fix  PR 1"), "sec1-x: investigate + fix PR 1")

    def test_empty_role_falls_back_to_card_title(self):
        card = make_card(id="c", title="Card title", sessions=[make_session(1, id=A, role="  ")])
        self.assertEqual(name_for([card], A), "c: Card title")

    def test_unlinked_session_has_no_name(self):
        self.assertIsNone(name_for([make_card(sessions=[make_session(1)])], A))

    def test_applied_names_round_trip_and_reject_non_uuid(self):
        names = AppliedNames(temp_paths(self))
        self.assertIsNone(names.get(A))
        names.set(A, "c: role")
        self.assertEqual(names.get(A), "c: role")
        with self.assertRaises(ValueError):
            names.get("../../etc/passwd")


if __name__ == "__main__":
    unittest.main()
