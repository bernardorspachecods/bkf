from __future__ import annotations

import os
import shutil
import subprocess
import sys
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


PASSING = """import unittest

class Base(unittest.TestCase):
    pass

class First(Base):
    def test_one(self):
        print("noise of a passing class")

    @unittest.skip("not here")
    def test_two(self):
        pass

class Second(Base):
    def test_one(self):
        pass
"""

FAILING = """import unittest

class Fails(unittest.TestCase):
    def test_broken(self):
        self.fail("broken on purpose")
"""

MEET = """import time, unittest
from pathlib import Path

def arrive(test, mine, other):
    Path(mine).touch()
    deadline = time.monotonic() + 60
    while not Path(other).exists():
        test.assertLess(time.monotonic(), deadline, "the other class never ran at the same time")
        time.sleep(0.01)

class Left(unittest.TestCase):
    def test_meets(self):
        arrive(self, "left", "right")

class Right(unittest.TestCase):
    def test_meets(self):
        arrive(self, "right", "left")
"""

ALONE = """import time, unittest
from pathlib import Path

def alone(test):
    marker = Path(f"running-{type(test).__name__}")
    marker.touch()
    time.sleep(0.5)
    others = sorted(path.name for path in Path().glob("running-*"))
    marker.unlink()
    test.assertEqual(others, [marker.name])

class One(unittest.TestCase):
    def test_alone(self):
        alone(self)

class Two(unittest.TestCase):
    def test_alone(self):
        alone(self)
"""


class RunTest(unittest.TestCase):
    def run_suite(self, files, cores=None, changed=None):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        tests = root / changed_tests.TESTS
        tests.mkdir(parents=True)
        shutil.copy(changed_tests.__file__, tests)
        for name, text in files.items():
            (tests / name).write_text(text)
        environ = {key: value for key, value in os.environ.items()
                   if key not in (changed_tests.CHANGED_ENV, "BKF_CORES", "PYTHONPATH")}
        if cores:
            environ["BKF_CORES"] = str(cores)
        if changed is not None:
            (root / "changed.txt").write_text("\n".join(changed))
            environ[changed_tests.CHANGED_ENV] = "changed.txt"
        return subprocess.run([sys.executable, str(tests / "changed_tests.py")], cwd=root, env=environ,
                              capture_output=True, text=True, timeout=120, check=False)

    def test_every_class_with_tests_runs_and_passing_output_is_not_printed(self):
        done = self.run_suite({"test_ok.py": PASSING}, cores=2)
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn("ran 3 tests (1 skipped) in 2 processes", done.stdout)
        self.assertNotIn("noise of a passing class", done.stdout)

    def test_a_failing_class_is_printed_and_the_run_is_red(self):
        done = self.run_suite({"test_ok.py": PASSING, "test_bad.py": FAILING}, cores=2)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("broken on purpose", done.stdout)
        self.assertIn("failed: test_bad.Fails", done.stdout)
        self.assertIn("ran 4 tests (1 skipped) in 3 processes", done.stdout)

    def test_a_module_that_does_not_import_is_red_with_its_error(self):
        done = self.run_suite({"test_ok.py": PASSING, "test_bad.py": "import no_such_module\n"})
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("No module named 'no_such_module'", done.stdout)
        self.assertIn("failed: test_bad", done.stdout)

    def test_a_selection_runs_only_its_modules(self):
        done = self.run_suite({"test_ok.py": PASSING, "test_bad.py": FAILING},
                              changed=[changed_tests.TESTS + "/test_ok.py"])
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn("ran 3 tests (1 skipped) in 2 processes", done.stdout)

    def test_classes_run_at_the_same_time_up_to_the_cores(self):
        done = self.run_suite({"test_meet.py": MEET}, cores=2)
        self.assertEqual(done.returncode, 0, done.stdout)

    def test_one_core_runs_one_class_at_a_time(self):
        done = self.run_suite({"test_alone.py": ALONE})
        self.assertEqual(done.returncode, 0, done.stdout)


if __name__ == "__main__":
    unittest.main()
