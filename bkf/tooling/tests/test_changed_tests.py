from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

import changed_tests

FILES = {
    "bkf/tooling/core.py": "VALUE = 1\n",
    "bkf/tooling/middle.py": "import core\n",
    "bkf/tooling/other.py": "X = 2\n",
    "bkf/tooling/loner.py": "Y = 3\n",
    "bkf/tooling/commands.md": "# notes\n",
    "bkf/tooling/tests/helper.py": "import core\n",
    "bkf/tooling/tests/test_core.py": "import core\n",
    "bkf/tooling/tests/test_middle.py": "import middle\n",
    "bkf/tooling/tests/test_helper.py": "import helper\n",
    "bkf/tooling/tests/test_other.py": "import other\n",
    "bkf/tooling/tests/test_inner.py": "def test():\n    import middle\n",
    "bkf/tooling/tests/test_plain.py": "import unittest\n",
}


class SelectTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        for rel, text in FILES.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def tearDown(self):
        self.directory.cleanup()

    def select(self, *changed):
        return changed_tests.select(self.root, list(changed))

    def test_whole_suite_without_a_listing(self):
        self.assertIsNone(changed_tests.changed_list(self.root, {}))

    def test_listing_is_read_and_blank_lines_skipped(self):
        listing = self.root / "changed.txt"
        listing.write_text("bkf/tooling/core.py\n\nAGENTS.md\n")
        paths = changed_tests.changed_list(self.root, {"BKF_CHANGED": "changed.txt"})
        self.assertEqual(paths, ["bkf/tooling/core.py", "AGENTS.md"])

    def test_module_reaches_direct_and_transitive_importers(self):
        self.assertEqual(self.select("bkf/tooling/core.py"),
                         ["test_core", "test_helper", "test_inner", "test_middle"])

    def test_transitive_importer_only(self):
        self.assertEqual(self.select("bkf/tooling/middle.py"), ["test_inner", "test_middle"])

    def test_changed_test_selects_itself(self):
        self.assertEqual(self.select("bkf/tooling/tests/test_other.py"), ["test_other"])

    def test_changed_helper_selects_its_importers(self):
        self.assertEqual(self.select("bkf/tooling/tests/helper.py"), ["test_helper"])

    def test_module_nobody_imports_selects_nothing(self):
        self.assertEqual(self.select("bkf/tooling/loner.py"), [])

    def test_changed_path_outside_tooling_is_ignored(self):
        self.assertEqual(self.select("AGENTS.md"), [])

    def test_non_python_file_under_tooling_runs_everything(self):
        self.assertIsNone(self.select("bkf/tooling/commands.md", "bkf/tooling/core.py"))

    def test_python_file_in_a_subfolder_runs_everything(self):
        sub = self.root / "bkf/tooling/tests/sub/x.py"
        sub.parent.mkdir(parents=True)
        sub.write_text("")
        self.assertIsNone(self.select("bkf/tooling/tests/sub/x.py"))

    def test_no_changes_runs_everything(self):
        self.assertIsNone(changed_tests.select(self.root, None))


if __name__ == "__main__":
    unittest.main()
