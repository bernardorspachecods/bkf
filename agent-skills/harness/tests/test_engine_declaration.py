import unittest

from harness.engine.declaration import DECLARATION_NAMES, declaration_name


class DeclarationNameTests(unittest.TestCase):
    def test_the_names_are_bkf_json_then_the_old_name(self):
        self.assertEqual(DECLARATION_NAMES, ("bkf.json", ".plan-run.json"))

    def test_bkf_json_is_used_when_both_exist(self):
        self.assertEqual(declaration_name(lambda name: True), "bkf.json")

    def test_the_old_name_is_used_when_only_it_exists(self):
        self.assertEqual(declaration_name(lambda name: name == ".plan-run.json"), ".plan-run.json")

    def test_bkf_json_is_used_when_only_it_exists(self):
        self.assertEqual(declaration_name(lambda name: name == "bkf.json"), "bkf.json")

    def test_none_is_returned_when_neither_exists(self):
        self.assertIsNone(declaration_name(lambda name: False))


if __name__ == "__main__":
    unittest.main()
