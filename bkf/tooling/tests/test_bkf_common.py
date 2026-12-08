import unittest

from bkf_common import DECLARATION_NAME


class DeclarationNameTests(unittest.TestCase):
    def test_the_declaration_name_is_bkf_json(self):
        self.assertEqual(DECLARATION_NAME, "bkf.json")


if __name__ == "__main__":
    unittest.main()
