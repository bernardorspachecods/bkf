from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import changed_tests
import check_plan

INPUTS = [
    "bkf/tooling/*.py",
    "bkf/tooling/commands.md",
    "bkf/tooling/pyproject.toml",
    "bkf/tooling/uv.lock",
    "bkf/tooling/requirements.txt",
    "bkfhand/system.md",
    "agent-skills/skills/*.md",
]


def declaration(inputs):
    step = {"run": "true", "inputs": inputs, "changed": True}
    return json.dumps({"check": {"version": 1, "steps": {changed_tests.STEP: step}}})


FILES = {
    "bkf.json": declaration(INPUTS),
    "bkf/tooling/core.py": "VALUE = 1\n",
    "bkf/tooling/middle.py": "import core\n",
    "bkf/tooling/other.py": "X = 2\n",
    "bkf/tooling/loner.py": "Y = 3\n",
    "bkf/tooling/commands.md": "# notes\n",
    "bkf/tooling/claude_harness.py": "PROMPT = 'bkfhand/system.md'\n",
    "bkf/tooling/unit_review.py": "GUIDES = 'roles'\n",
    "bkf/tooling/tests/test_cli.py": "DOC = 'commands.md'\n",
    "bkf/tooling/tests/test_claude_harness.py": "import claude_harness\n",
    "bkf/tooling/tests/test_roles.py": "import unit_review\n",
    "bkf/tooling/tests/test_named.py": "GUIDE = 'named.md'\n",
    "bkf/tooling/tests/test_changed_tests.py": "FIXTURE = 'only-a-fixture.md'\n",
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

    def test_changed_path_outside_the_inputs_is_ignored(self):
        self.assertEqual(self.select("AGENTS.md", "bkf/tooling/MAP.md", "bkf/updates/named.md"), [])

    def test_inputs_come_from_the_declaration(self):
        (self.root / "bkf.json").write_text(declaration(["bkf/tooling/*.py"]))
        self.assertEqual(self.select("bkf/tooling/commands.md"), [])

    def test_named_file_selects_the_tests_that_name_it_and_not_the_folder(self):
        (self.root / "bkf/tooling/tests/test_plain.py").write_text("FOLDER = 'tooling'\n")
        self.assertEqual(self.select("bkf/tooling/commands.md"), ["test_cli"])

    def test_named_file_reaches_the_importers_of_the_module_that_names_it(self):
        self.assertEqual(self.select("bkfhand/system.md"), ["test_claude_harness"])

    def test_file_nobody_names_selects_by_the_folder_that_holds_it(self):
        self.assertEqual(self.select("agent-skills/skills/agentic-work/roles/x.md"), ["test_roles"])

    def test_file_name_wins_over_folder_name(self):
        self.assertEqual(self.select("agent-skills/skills/agentic-work/roles/named.md"), ["test_named"])

    def test_file_no_module_names_runs_everything(self):
        self.assertIsNone(self.select("agent-skills/skills/unslop/nobody.md", "bkf/tooling/core.py"))

    def test_the_selector_and_its_test_name_no_file(self):
        self.assertIsNone(self.select("agent-skills/skills/unslop/only-a-fixture.md"))

    def test_dependency_files_run_everything(self):
        for name in ("pyproject.toml", "uv.lock", "requirements.txt"):
            with self.subTest(name=name):
                self.assertIsNone(self.select(f"bkf/tooling/{name}"))

    def test_changed_files_and_modules_add_up(self):
        self.assertEqual(self.select("bkf/tooling/commands.md", "bkf/tooling/middle.py"),
                         ["test_cli", "test_inner", "test_middle"])

    def test_python_file_in_a_subfolder_runs_everything(self):
        sub = self.root / "bkf/tooling/tests/sub/x.py"
        sub.parent.mkdir(parents=True)
        sub.write_text("")
        self.assertIsNone(self.select("bkf/tooling/tests/sub/x.py"))

    def test_no_changes_runs_everything(self):
        self.assertIsNone(changed_tests.select(self.root, None))


class InputMatchTest(unittest.TestCase):
    def test_inputs_match_the_paths_git_lists_for_them(self):
        paths = ["AGENTS.md", "bkf/tooling/a.py", "bkf/tooling/tests/test_a.py", "bkf/tooling/a.md",
                 "bkf/toolingx/a.py", "bkf/updates/0-2.md", "bkf/updates/deep/x.md", "bkfhand/system.md",
                 "agent-skills/skills/one/agents/openai.yaml", "agent-skills/skills/one/refs/deep.md",
                 "agent-skills/skills/one/run.py"]
        specs = [".", "*.md", "bkf", "bkf/updates", "bkf/updates/", "bkf/tooling/*.py", "bkfhand/system.md",
                 "agent-skills/*/agents", "agent-skills/skills/*.md", "agent-skills/skills/*/agents/openai.yaml",
                 "bkf/tooling/?.py", "bkf/updates/0-[0-9].md"]
        with tempfile.TemporaryDirectory() as directory:
            for rel in paths:
                path = Path(directory) / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("")
            subprocess.run(["git", "init", "-q", directory], check=True)
            subprocess.run(["git", "-C", directory, "add", "-A"], check=True)
            for spec in specs:
                with self.subTest(spec=spec):
                    listed = subprocess.run(["git", "-C", directory, "ls-files", "--", spec], check=True,
                                            capture_output=True, text=True).stdout.splitlines()
                    self.assertEqual(sorted(path for path in paths if changed_tests.matches_a_pathspec(path, (spec,))),
                                     sorted(listed))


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
    def run_suite(self, files, cores=None, changed=None, arguments=(), pythonpath=()):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        tests = root / changed_tests.TESTS
        tests.mkdir(parents=True)
        shutil.copy(changed_tests.__file__, tests)
        (root / "bkf.json").write_text(declaration(["bkf/tooling/*.py"]))
        for name, text in files.items():
            (tests / name).write_text(text)
        environ = {key: value for key, value in os.environ.items()
                   if key not in (changed_tests.CHANGED_ENV, "BKF_CORES", "PYTHONPATH")}
        environ["PYTHONPATH"] = os.pathsep.join([*pythonpath, str(Path(check_plan.__file__).parent)])
        if cores:
            environ["BKF_CORES"] = str(cores)
        if changed is not None:
            (root / "changed.txt").write_text("\n".join(changed))
            environ[changed_tests.CHANGED_ENV] = "changed.txt"
        return subprocess.run([sys.executable, str(tests / "changed_tests.py"), *arguments],
                              cwd=tests if arguments else root, env=environ, capture_output=True, text=True,
                              timeout=120, check=False)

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

    def test_file_arguments_run_only_their_classes_without_a_listing(self):
        done = self.run_suite({"test_ok.py": PASSING, "test_bad.py": FAILING}, arguments=["test_ok.py"])
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ran 3 tests (1 skipped) in 2 processes, 1 at once", done.stdout)

    def test_with_a_listing_only_the_given_files_that_it_reaches_run(self):
        files = {"test_ok.py": PASSING, "test_bad.py": FAILING, "test_other.py": FAILING}
        done = self.run_suite(files, arguments=["test_ok.py", "test_bad.py"],
                              changed=[changed_tests.TESTS + "/test_ok.py", changed_tests.TESTS + "/test_other.py"])
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ran 3 tests (1 skipped) in 2 processes", done.stdout)

    def test_with_a_listing_that_reaches_no_given_file_nothing_runs(self):
        done = self.run_suite({"test_ok.py": PASSING, "test_bad.py": FAILING}, arguments=["test_bad.py"],
                              changed=[changed_tests.TESTS + "/test_ok.py"])
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("nothing to run", done.stdout)
        self.assertNotIn("broken on purpose", done.stdout)

    def test_with_a_listing_that_selects_everything_every_given_file_runs(self):
        done = self.run_suite({"test_ok.py": PASSING, "test_bad.py": FAILING}, arguments=["test_bad.py"],
                              changed=["bkf/tooling/pyproject.toml"])
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_file_arguments_import_through_a_relative_python_path(self):
        files = {"test_near.py": "import unittest\nimport near\n\nclass Near(unittest.TestCase):\n"
                                 "    def test_near(self):\n        self.assertEqual(near.VALUE, 1)\n",
                 "../near.py": "VALUE = 1\n"}
        done = self.run_suite(files, arguments=["test_near.py"], pythonpath=[".."])
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_an_argument_that_is_not_a_test_file_is_refused_before_anything_runs(self):
        files = {"test_ok.py": PASSING, "helper.py": "", "../test_elsewhere.py": PASSING}
        for name in ("helper.py", "../test_elsewhere.py", "test_missing.py"):
            with self.subTest(name=name):
                done = self.run_suite(files, arguments=["test_ok.py", name])
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn(name, done.stderr)
                self.assertEqual(done.stdout, "")

    def test_classes_run_at_the_same_time_up_to_the_cores(self):
        done = self.run_suite({"test_meet.py": MEET}, cores=2)
        self.assertEqual(done.returncode, 0, done.stdout)

    def test_one_core_runs_one_class_at_a_time(self):
        done = self.run_suite({"test_alone.py": ALONE})
        self.assertEqual(done.returncode, 0, done.stdout)


if __name__ == "__main__":
    unittest.main()
