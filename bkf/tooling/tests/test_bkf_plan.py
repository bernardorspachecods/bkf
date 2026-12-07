from __future__ import annotations

import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import bkf_plan


GIT_IDENTITY = ["-c", "user.email=plan@example.invalid", "-c", "user.name=test", "-c", "commit.gpgsign=false"]
REPO = "demo-repo"


def git(path: Path, *arguments: str) -> None:
    subprocess.run(["git", "-C", str(path), *GIT_IDENTITY, *arguments], check=True, capture_output=True)


def make_repo(path: Path) -> None:
    path.mkdir(parents=True)
    git(path, "init", "-q")
    git(path, "commit", "-q", "--allow-empty", "-m", "init")


class PlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        base = Path(self.directory.name).resolve()
        self.pending = base / "pending"
        self.runs = base / "runs"
        self.repo = base / "checkouts" / REPO
        self.plain = base / "plain"
        self.plain.mkdir()
        make_repo(self.repo)
        self.environ = {"BKF_PLAN_PENDING_DIR": str(self.pending), "BKF_PLAN_RUNS_DIR": str(self.runs)}

    def tearDown(self) -> None:
        self.directory.cleanup()

    def run_plan(self, *arguments: str, cwd: Path | None = None) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                status = bkf_plan.main(list(arguments), environ=self.environ, cwd=cwd or self.repo)
            except SystemExit as exc:
                status = exc.code
        return status, stdout.getvalue(), stderr.getvalue()

    def pending_plan(self, name: str) -> Path:
        return self.pending / REPO / name

    def running_plan(self, name: str) -> Path:
        return self.runs / REPO / name

    def unit(self, plan: Path, name: str) -> Path:
        folder = plan / "units" / name
        folder.mkdir(parents=True, exist_ok=True)
        return folder


class NewApproveTests(PlanTests):
    def test_new_creates_folders_and_template(self) -> None:
        status, output, error = self.run_plan("new", "alpha")
        self.assertEqual((status, error), (0, ""))
        plan = self.pending_plan("alpha")
        self.assertEqual(output, f"{plan.resolve()}\n")
        self.assertTrue((plan / "briefs").is_dir())
        self.assertTrue((plan / "units").is_dir())
        lines = (plan / "plan.md").read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], "# Plan: alpha")
        headings = ["Goal", "Done when", "Decisions", "Waves", "Gate lines", "Resume"]
        for heading in headings:
            with self.subTest(heading=heading):
                index = lines.index(f"## {heading}")
                placeholder = lines[index + 2]
                self.assertTrue(placeholder.startswith("_") and placeholder.endswith("_"))

    def test_new_refuses_invalid_names(self) -> None:
        for name in ("Bad", "a_b", "_lead", "has space", "../escape", "dot.name"):
            with self.subTest(name=name):
                status, output, error = self.run_plan("new", name)
                self.assertEqual(status, 1)
                self.assertEqual(output, "")
                self.assertTrue(error.startswith("bkf plan: "))
                self.assertFalse(self.pending.exists())

    def test_new_refuses_a_name_under_either_root(self) -> None:
        self.assertEqual(self.run_plan("new", "alpha")[0], 0)
        status, _, error = self.run_plan("new", "alpha")
        self.assertEqual(status, 1)
        self.assertTrue(error.startswith("bkf plan: "))
        self.unit(self.running_plan("beta"), "u1")
        status, _, error = self.run_plan("new", "beta")
        self.assertEqual(status, 1)
        self.assertTrue(error.startswith("bkf plan: "))
        self.assertFalse(self.pending_plan("beta").exists())

    def test_approve_moves_plan_to_running(self) -> None:
        self.run_plan("new", "alpha")
        status, output, error = self.run_plan("approve", "alpha")
        self.assertEqual((status, error), (0, ""))
        target = self.running_plan("alpha")
        self.assertEqual(output, f"{target.resolve()}\n")
        self.assertFalse(self.pending_plan("alpha").exists())
        self.assertTrue((target / "plan.md").is_file())

    def test_approve_refusals(self) -> None:
        status, _, error = self.run_plan("approve", "missing")
        self.assertEqual(status, 1)
        self.assertTrue(error.startswith("bkf plan: "))

        self.run_plan("new", "alpha")
        self.running_plan("alpha").mkdir(parents=True)
        status, _, error = self.run_plan("approve", "alpha")
        self.assertEqual(status, 1)
        self.assertTrue(error.startswith("bkf plan: "))
        self.assertTrue(self.pending_plan("alpha").is_dir())

        self.run_plan("new", "beta")
        (self.unit(self.pending_plan("beta"), "u1") / "worktree-checkout").write_text("x", encoding="utf-8")
        status, _, error = self.run_plan("approve", "beta")
        self.assertEqual(status, 1)
        self.assertTrue(error.startswith("bkf plan: "))
        self.assertTrue(self.pending_plan("beta").is_dir())

    def test_list_shows_both_roots_of_this_repository_only(self) -> None:
        self.assertEqual(self.run_plan("list"), (0, "", ""))
        self.run_plan("new", "beta")
        self.run_plan("new", "alpha")
        self.run_plan("approve", "alpha")
        self.unit(self.running_plan("alpha"), "u1")
        self.unit(self.running_plan("alpha"), "u2")
        self.unit(self.pending_plan("beta"), "u1")
        other = self.pending / "other-repo" / "gamma"
        other.mkdir(parents=True)
        status, output, error = self.run_plan("list")
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(
            output,
            f"alpha  running  2 unit(s)  {self.running_plan('alpha').resolve()}\n"
            f"beta  pending  1 unit(s)  {self.pending_plan('beta').resolve()}\n",
        )

    def test_linked_worktree_resolves_to_main_repository(self) -> None:
        linked = self.repo.parent / "linked"
        git(self.repo, "worktree", "add", "-q", "-b", "feature", str(linked))
        status, output, _ = self.run_plan("new", "alpha", cwd=linked)
        self.assertEqual(status, 0)
        self.assertEqual(output, f"{self.pending_plan('alpha').resolve()}\n")
        status, output, _ = self.run_plan("list", cwd=linked)
        self.assertEqual(status, 0)
        self.assertIn(f"alpha  pending  0 unit(s)  {self.pending_plan('alpha').resolve()}", output)

    def test_outside_git_every_subcommand_refuses(self) -> None:
        for arguments in (("new", "alpha"), ("approve", "alpha"), ("list",), ("status",)):
            with self.subTest(arguments=arguments):
                status, output, error = self.run_plan(*arguments, cwd=self.plain)
                self.assertEqual(status, 1)
                self.assertEqual(output, "")
                self.assertEqual(error, "bkf plan: not inside a git repository\n")

    def test_usage_errors_exit_two(self) -> None:
        for arguments in ((), ("new",), ("nope",), ("status", "--bad")):
            with self.subTest(arguments=arguments):
                status, _, _ = self.run_plan(*arguments)
                self.assertEqual(status, 2)


class StatusTests(PlanTests):
    def test_status_without_a_plan_refuses(self) -> None:
        status, output, error = self.run_plan("status")
        self.assertEqual((status, output), (1, ""))
        self.assertEqual(error, f"bkf plan: no plan for {REPO}\n")

    def test_status_with_several_plans_refuses(self) -> None:
        self.run_plan("new", "beta")
        self.run_plan("new", "alpha")
        self.run_plan("approve", "beta")
        status, _, error = self.run_plan("status")
        self.assertEqual(status, 1)
        self.assertEqual(error, f"bkf plan: several plans for {REPO}: alpha, beta\n")

    def test_status_without_name_reports_the_only_plan(self) -> None:
        self.run_plan("new", "alpha")
        self.run_plan("approve", "alpha")
        status, output, error = self.run_plan("status")
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(output.splitlines()[0], f"plan alpha (running) {self.running_plan('alpha').resolve()}")

    def test_named_status_prefers_running_then_pending(self) -> None:
        self.pending_plan("alpha").mkdir(parents=True)
        self.running_plan("alpha").mkdir(parents=True)
        status, output, _ = self.run_plan("status", "alpha")
        self.assertEqual(status, 0)
        self.assertTrue(output.startswith(f"plan alpha (running) {self.running_plan('alpha').resolve()}\n"))
        status, output, _ = self.run_plan("status", "beta")
        self.assertEqual(status, 1)
        self.assertEqual(output, "")

    def test_plan_without_plan_md_or_briefs_reports_what_exists(self) -> None:
        plan = self.pending_plan("old")
        self.unit(plan, "u1")
        (self.unit(plan, "u1") / "base").write_text("", encoding="utf-8")
        status, output, error = self.run_plan("status", "old")
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(output, f"plan old (pending) {plan.resolve()}\n  u1: no round, no receipt\nno plan.md\n")
        status, output, _ = self.run_plan("status", "old", "--json")
        self.assertEqual(status, 0)
        report = json.loads(output)
        self.assertIsNone(report["resume"])

    def test_resume_section_is_printed_and_reported(self) -> None:
        plan = self.pending_plan("alpha")
        plan.mkdir(parents=True)
        (plan / "plan.md").write_text(
            "# Plan: alpha\n\n## Resume\n\nNext: run unit b.\nThen review it.\n\n## Waves\n\nLater.\n",
            encoding="utf-8",
        )
        _, output, _ = self.run_plan("status", "alpha")
        self.assertEqual(output, f"plan alpha (pending) {plan.resolve()}\n\nResume:\nNext: run unit b.\nThen review it.\n")
        _, output, _ = self.run_plan("status", "alpha", "--json")
        self.assertEqual(json.loads(output)["resume"], "Next: run unit b.\nThen review it.")

    def test_plan_without_resume_section_prints_no_resume(self) -> None:
        plan = self.pending_plan("alpha")
        plan.mkdir(parents=True)
        (plan / "plan.md").write_text("# Plan: alpha\n\n## Goal\n\nSomething.\n", encoding="utf-8")
        _, output, _ = self.run_plan("status", "alpha")
        self.assertEqual(output, f"plan alpha (pending) {plan.resolve()}\n")
        _, output, _ = self.run_plan("status", "alpha", "--json")
        self.assertIsNone(json.loads(output)["resume"])

    def test_unit_fields_in_plain_output(self) -> None:
        plan = self.pending_plan("alpha")
        self.unit(plan, "a-not-begun")

        b = self.unit(plan, "b-plain")
        (b / "base").write_text("", encoding="utf-8")
        (b / "receipt").mkdir()
        (b / "receipt" / "receipt.json").write_text(json.dumps({"tree": "t", "commands": [], "red": 0}))

        c = self.unit(plan, "c-review")
        (c / "base").write_text("", encoding="utf-8")
        (c / "rounds" / "1").mkdir(parents=True)
        (c / "rounds" / "1" / "verdict").write_text("approved\n", encoding="utf-8")
        (c / "receipt").mkdir()
        (c / "receipt" / "receipt.json").write_text(json.dumps({"tree": "t", "commands": [], "red": 2}))

        d = self.unit(plan, "d-rounds")
        (d / "base").write_text("", encoding="utf-8")
        for number, verdict in (("1", "changes"), ("9", None), ("10", "approved\n")):
            (d / "rounds" / number).mkdir(parents=True)
            if verdict is not None:
                (d / "rounds" / number / "verdict").write_text(verdict, encoding="utf-8")
        (d / "rounds" / "notes").mkdir()

        e = self.unit(plan, "e-open")
        (e / "base").write_text("", encoding="utf-8")
        (e / "rounds" / "2").mkdir(parents=True)
        (e / "receipt").mkdir()
        (e / "receipt" / "receipt.json").write_text("{not json", encoding="utf-8")

        f = self.unit(plan, "f-live")
        (f / "base").write_text("", encoding="utf-8")
        (f / "worktree-checkout").write_text("x", encoding="utf-8")
        (f / "pre-integration").write_text("", encoding="utf-8")
        (f / "conflicts.txt").write_text("a.py\n", encoding="utf-8")
        (f / "receipt").mkdir()
        (f / "receipt" / "receipt.json").write_text(json.dumps({"red": 0}), encoding="utf-8")

        g = self.unit(plan, "g-integrated")
        (g / "base").write_text("", encoding="utf-8")
        (g / "pre-integration").write_text("", encoding="utf-8")
        (g / "conflicts.txt").write_text("", encoding="utf-8")

        _, output, error = self.run_plan("status", "alpha")
        self.assertEqual(error, "")
        self.assertEqual(
            output.splitlines()[1:],
            [
                "  a-not-begun: not begun",
                "  b-plain: no round, receipt pass",
                "  c-review: round 1, verdict approved, receipt fail",
                "  d-rounds: round 10, verdict approved, no receipt",
                "  e-open: round 2, review not recorded, no receipt",
                "  f-live: no round, receipt pass, worktree live, integrated with conflicts",
                "  g-integrated: no round, no receipt, integrated",
                "no plan.md",
            ],
        )

    def test_json_reports_every_unit_field(self) -> None:
        plan = self.pending_plan("alpha")
        self.unit(plan, "a-not-begun")
        f = self.unit(plan, "f-live")
        (f / "base").write_text("", encoding="utf-8")
        (f / "worktree-checkout").write_text("x", encoding="utf-8")
        (f / "pre-integration").write_text("", encoding="utf-8")
        (f / "conflicts.txt").write_text("a.py\n", encoding="utf-8")
        (f / "receipt").mkdir()
        (f / "receipt" / "receipt.json").write_text(json.dumps({"red": 3}), encoding="utf-8")
        (f / "rounds" / "1").mkdir(parents=True)
        (f / "rounds" / "1" / "verdict").write_text("  changes \n", encoding="utf-8")

        status, output, error = self.run_plan("status", "alpha", "--json")
        self.assertEqual((status, error), (0, ""))
        report = json.loads(output)
        self.assertEqual(
            report,
            {
                "name": "alpha",
                "state": "pending",
                "path": str(plan.resolve()),
                "units": [
                    {
                        "name": "a-not-begun",
                        "begun": False,
                        "worktree": False,
                        "receipt": None,
                        "round": 0,
                        "verdict": None,
                        "integrated": False,
                        "conflicts": False,
                    },
                    {
                        "name": "f-live",
                        "begun": True,
                        "worktree": True,
                        "receipt": "fail",
                        "round": 1,
                        "verdict": "changes",
                        "integrated": True,
                        "conflicts": True,
                    },
                ],
                "resume": None,
            },
        )


if __name__ == "__main__":
    unittest.main()
