from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bkf_test_files
import check_plan

CLI = Path(__file__).resolve().parents[1] / "bkf_cli.py"
AUTH = "app/(auth)/x.test.ts"
SPACED = "app/a folder/it's $HOME.test.ts"


class GlobTest(unittest.TestCase):
    def test_globs_cross_folders_only_with_two_stars(self) -> None:
        cases = (
            ("a/**/*.ts", "a/x.ts", True),
            ("a/**/*.ts", "a/b/c/x.ts", True),
            ("a/**/*.ts", "ab/x.ts", False),
            ("a/**/*.ts", "b/a/x.ts", False),
            ("**/*.py", "x.py", True),
            ("**/test_*.py", "a/b/test_x.py", True),
            ("**/test_*.py", "a/not_test_x.py", False),
            ("a/**", "a/b/c.ts", True),
            ("a/*.ts", "a/b/x.ts", False),
            ("a/?.ts", "a/x.ts", True),
            ("a/?.ts", "a/xy.ts", False),
            ("a?x.ts", "a/x.ts", False),
            ("a/x.ts", "a/xyts", False),
            ("app/[id]/(g)/*.ts", "app/[id]/(g)/x.ts", True),
            ("app/[id]/*.ts", "app/i/x.ts", False),
        )
        for glob, path, expected in cases:
            with self.subTest(glob=glob, path=path):
                self.assertEqual(check_plan.matches(glob, path), expected)


class CommandTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.outside = Path(directory.name).resolve()
        self.repo = self.outside / "repo"
        self.ran = self.outside / "ran"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        for name in ("app/a.test.ts", AUTH, SPACED, "db/q.db.py", "db/r.db.py", "notes.txt", "db/sub/s.db.py"):
            self.write(name)
        self.kinds = {
            "unit": {"files": ["app/**/*.test.ts"], "dir": "app", "run": self.record("unit")},
            "db": {"files": ["db/**/*.db.py", "app/**/*.ts"], "run": self.record("db")},
        }
        self.declare()
        self.enter(self.repo)
        environ = patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("BKF_UNIT_SANDBOX", None)

    def write(self, name: str, text: str = "") -> None:
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def record(self, kind: str) -> str:
        return f"printf '%s\\n' {kind} \"$PWD\" {{files}} -- >> {shlex.quote(str(self.ran))}"

    def declare(self, max_files: int = 4, **section: object) -> None:
        content = {"version": 2, "budgets": {"fast": 10, "full": 20},
                   "tests": {"max_files": max_files, "kinds": self.kinds},
                   "steps": {name: {"kind": name, "inputs": ["."]} for name in self.kinds}, **section}
        self.write("bkf.json", json.dumps({"check": content}))

    def enter(self, folder: Path) -> None:
        previous = Path.cwd()
        os.chdir(folder)
        self.addCleanup(os.chdir, previous)

    def run_test(self, *files: str) -> tuple[int, str, str]:
        output, error = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            status = bkf_test_files.main(list(files))
        return status, output.getvalue(), error.getvalue()

    def runs(self) -> list[tuple[str, str, list[str]]]:
        if not self.ran.exists():
            return []
        found = []
        for block in self.ran.read_text(encoding="utf-8").split("--\n")[:-1]:
            kind, folder, *files = block.splitlines()
            found.append((kind, folder, files))
        return found

    def test_inside_a_unit_sandbox_it_refuses_and_runs_nothing(self) -> None:
        os.environ["BKF_UNIT_SANDBOX"] = "1"
        with patch.object(bkf_test_files.merge_git, "toplevel", side_effect=AssertionError("read the repository")):
            status, _, error = self.run_test("app/a.test.ts")
        self.assertEqual((status, self.runs()), (2, []))
        self.assertIn("`.plan-porteiro/ponte bkf test FILE...`", error)

    def test_each_kind_runs_once_in_its_folder_with_its_files(self) -> None:
        status, output, error = self.run_test("db/q.db.py", "app/a.test.ts", str(self.repo / AUTH), SPACED)

        self.assertEqual((status, error), (0, ""))
        self.assertEqual(self.runs(), [
            ("unit", str(self.repo / "app"), ["a.test.ts", "(auth)/x.test.ts", "a folder/it's $HOME.test.ts"]),
            ("db", str(self.repo), ["db/q.db.py"]),
        ])
        self.assertEqual([line.split(": ")[1] for line in output.splitlines()], ["unit", "db"])

    def test_relative_files_are_read_from_the_current_folder(self) -> None:
        self.enter(self.repo / "db" / "sub")

        status, _, _ = self.run_test("s.db.py", "../q.db.py", "../../app/a.test.ts")

        self.assertEqual(status, 0)
        self.assertEqual([files for _, _, files in self.runs()], [["a.test.ts"], ["db/sub/s.db.py", "db/q.db.py"]])

    def test_a_file_outside_its_kind_folder_is_reached_from_that_folder(self) -> None:
        self.kinds = {"unit": {"files": ["db/**"], "dir": "app", "run": self.record("unit")}}
        self.declare()

        self.run_test("db/q.db.py")

        self.assertEqual(self.runs(), [("unit", str(self.repo / "app"), ["../db/q.db.py"])])

    def test_a_failing_kind_exits_one_and_the_next_still_runs(self) -> None:
        self.kinds["unit"]["run"] += "; false"
        self.declare()

        status, _, _ = self.run_test("app/a.test.ts", "db/q.db.py")

        self.assertEqual(status, 1)
        self.assertEqual([kind for kind, _, _ in self.runs()], ["unit", "db"])

    def assert_refused(self, files: tuple[str, ...], *parts: str) -> None:
        status, output, error = self.run_test(*files)

        self.assertEqual((status, output), (2, ""), error)
        self.assertEqual(self.runs(), [])
        for part in parts:
            self.assertIn(part, error)

    def test_a_folder_is_refused(self) -> None:
        self.assert_refused(("app/a.test.ts", "db"),
                            "bkf test takes test files, not folders: bkf check STEP runs a whole kind")

    def test_a_file_of_no_kind_is_refused_with_the_kinds(self) -> None:
        self.assert_refused(("app/a.test.ts", "notes.txt"), "notes.txt matches no kind",
                            "unit (app/**/*.test.ts)", "db (db/**/*.db.py, app/**/*.ts)")

    def test_a_file_outside_the_repository_is_refused(self) -> None:
        elsewhere = self.outside / "elsewhere.db.py"
        elsewhere.write_text("", encoding="utf-8")

        self.assert_refused(("app/a.test.ts", str(elsewhere)), "outside the repository")

    def test_a_missing_file_is_refused(self) -> None:
        self.assert_refused(("app/a.test.ts", "app/gone.test.ts"), "there is no file app/gone.test.ts")

    def test_more_files_than_the_limit_are_refused(self) -> None:
        self.declare(max_files=2)

        self.assert_refused(("app/a.test.ts", "db/q.db.py", "db/r.db.py"), "max_files (2)", "bkf check")
        self.assertEqual(self.run_test("app/a.test.ts", "db/q.db.py")[0], 0)

    def test_a_kind_folder_that_does_not_exist_stops_every_kind(self) -> None:
        self.kinds["db"]["dir"] = "gone"
        self.declare()

        self.assert_refused(("app/a.test.ts", "db/q.db.py"), "kinds.db.dir names gone")

    def test_a_repository_without_version_two_is_told_what_to_declare(self) -> None:
        version_1 = {"version": 1, "steps": {"all": {"run": "true", "inputs": ["."]}}}
        for name, content in (("version 1", {"check": version_1}), ("off", {"check": {"off": "no tests"}}),
                              ("no section", {})):
            with self.subTest(name):
                self.write("bkf.json", json.dumps(content))
                self.assert_refused(("app/a.test.ts",), "declare tests in a version 2 check section of bkf.json")

    def test_an_invalid_declaration_is_refused_with_its_error(self) -> None:
        self.declare(budgets={"fast": 10})

        self.assert_refused(("app/a.test.ts",), "bkf test: bkf.json: check.budgets.full must be")

    def test_outside_a_repository_is_refused(self) -> None:
        self.enter(self.outside)
        with patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": str(self.outside.parent)}):
            self.assert_refused(("repo/app/a.test.ts",), "inside a git repository")

    def test_the_bkf_command_prints_each_command_before_its_output(self) -> None:
        self.kinds = {"unit": {"files": ["app/**"], "run": "printf 'got %s\\n' {files}"}}
        self.declare()

        result = subprocess.run(
            [sys.executable, str(CLI), "test", AUTH], cwd=self.repo, capture_output=True, text=True, check=False,
            env={**os.environ, "PYTHONPATH": str(CLI.parent)},
        )

        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(result.stdout.splitlines(),
                         [f"bkf test: unit: printf 'got %s\\n' '{AUTH}'", f"got {AUTH}"])


if __name__ == "__main__":
    unittest.main()
