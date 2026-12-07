from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


TOOLING = Path(__file__).resolve().parents[1]
CLI = TOOLING / "bkf_cli.py"
PLAN_UNIT = TOOLING.parents[1] / "agent-skills" / "skills" / "agentic-work" / "scripts" / "plan-unit.sh"
GIT_IDENTITY = ["-c", "user.email=unit@example.invalid", "-c", "user.name=test", "-c", "commit.gpgsign=false"]


def git(path: Path, *arguments: str) -> None:
    subprocess.run(["git", "-C", str(path), *GIT_IDENTITY, *arguments], check=True, capture_output=True)


class BkfUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name).resolve()
        self.repo = root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        (self.repo / "seed.txt").write_text("seed\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "init")
        self.brief = root / "unit.md"
        self.out = root / "units"
        self.env = os.environ.copy()

    def write_brief(self, gate: str) -> None:
        self.brief.write_text("## Result\nChange seed.\n\n```gate\n{0}\n```\n".format(gate), encoding="utf-8")

    def run_bkf_unit(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), "unit", *arguments, str(self.brief), "--dir", str(self.out)],
            cwd=self.repo, capture_output=True, text=True, env=self.env, check=False,
        )

    def run_plan_unit(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(PLAN_UNIT), *arguments, str(self.brief), "--dir", str(self.out)],
            cwd=self.repo, capture_output=True, text=True, env=self.env, check=False,
        )

    def begin_and_gate(self, runner) -> list[tuple[int, list[str]]]:
        shutil.rmtree(self.out, ignore_errors=True)
        steps = []
        for command in ("begin", "gate"):
            result = runner(command)
            unit = self.out / "unit"
            names = sorted(str(path.relative_to(unit)) for path in unit.rglob("*") if path.is_file())
            steps.append((result.returncode, names))
        return steps

    def test_begin_and_gate_match_plan_unit(self) -> None:
        for gate in ("test -f seed.txt", "test -f missing.txt"):
            with self.subTest(gate=gate):
                self.write_brief(gate)
                expected = self.begin_and_gate(self.run_plan_unit)
                actual = self.begin_and_gate(lambda command: self.run_bkf_unit(command))
                self.assertEqual(actual, expected)

    def test_help_names_bkf_unit_and_lists_verdict(self) -> None:
        result = subprocess.run(
            [sys.executable, str(CLI), "unit", "--help"], cwd=self.repo, capture_output=True, text=True,
            env=self.env, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("usage: bkf unit", result.stdout)
        self.assertIn("verdict", result.stdout)

    def test_error_line_starts_with_bkf_unit(self) -> None:
        self.write_brief("test -f seed.txt")
        result = self.run_bkf_unit("gate")
        self.assertEqual(result.returncode, 3)
        self.assertTrue(result.stderr.startswith("bkf unit: "), result.stderr)


if __name__ == "__main__":
    unittest.main()
