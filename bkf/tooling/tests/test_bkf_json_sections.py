import unittest

from bkf_common import SECTIONS, off_reason, section


class SectionsTests(unittest.TestCase):
    def test_the_sections_are_the_eight_named_ones(self):
        self.assertEqual(
            SECTIONS, ("worktree", "bridge", "check", "comments", "security", "visual", "release", "open")
        )

    def test_an_absent_section_is_none(self):
        self.assertIsNone(section({}, "check"))
        self.assertIsNone(off_reason({}, "check"))

    def test_a_present_section_is_its_value(self):
        content = {"check": {"version": 1, "steps": {"a": {}}}}
        self.assertEqual(section(content, "check"), {"version": 1, "steps": {"a": {}}})
        self.assertIsNone(off_reason(content, "check"))

    def test_an_off_section_is_none_with_its_reason(self):
        content = {"visual": {"off": "no screens"}}
        self.assertIsNone(section(content, "visual"))
        self.assertEqual(off_reason(content, "visual"), "no screens")

    def test_off_with_an_empty_reason_raises(self):
        for value in ({"off": ""}, {"off": "   "}):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "visual"):
                    section({"visual": value}, "visual")

    def test_off_with_a_non_string_reason_raises(self):
        for value in ({"off": None}, {"off": True}, {"off": ["x"]}):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "release"):
                    off_reason({"release": value}, "release")

    def test_off_with_other_keys_raises(self):
        with self.assertRaisesRegex(ValueError, "comments"):
            section({"comments": {"off": "no", "paths": []}}, "comments")

    def test_security_cannot_be_off(self):
        with self.assertRaisesRegex(ValueError, 'security cannot be off; declare {"version": 1}'):
            section({"security": {"off": "no env files"}}, "security")
        with self.assertRaisesRegex(ValueError, "security cannot be off"):
            off_reason({"security": {"off": "no env files"}}, "security")

    def test_an_unknown_section_name_raises(self):
        with self.assertRaisesRegex(ValueError, "nope"):
            section({}, "nope")


if __name__ == "__main__":
    unittest.main()
