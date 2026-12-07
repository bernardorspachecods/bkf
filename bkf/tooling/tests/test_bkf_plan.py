from __future__ import annotations

import contextlib
import io
import json
import subprocess
import tempfile
import os
import unittest
from pathlib import Path
from unittest import mock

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
                "plan_stale": False,
            },
        )


class StaleTests(PlanTests):
    WARNING = "warning: plan.md is older than the last unit change ({unit}); update it with bkf plan resume"

    def plan_file(self, when: int | None) -> None:
        plan = self.pending_plan("alpha")
        plan.mkdir(parents=True, exist_ok=True)
        path = plan / "plan.md"
        path.write_text("# Plan: alpha\n\n## Resume\n\nNext.\n", encoding="utf-8")
        if when is not None:
            os.utime(path, (when, when))

    def base_unit(self, name: str) -> Path:
        folder = self.unit(self.pending_plan("alpha"), name)
        (folder / "base").write_text("", encoding="utf-8")
        return folder

    def verdict(self, folder: Path, when: int) -> None:
        verdict = folder / "rounds" / "1" / "verdict"
        verdict.parent.mkdir(parents=True, exist_ok=True)
        verdict.write_text("approved\n", encoding="utf-8")
        os.utime(verdict, (when, when))

    def integration(self, folder: Path, when: int) -> None:
        pre = folder / "pre-integration"
        pre.write_text("", encoding="utf-8")
        os.utime(pre, (when, when))

    def assert_stale(self, unit: str | None) -> None:
        status, output, error = self.run_plan("status", "alpha")
        self.assertEqual((status, error), (0, ""))
        if unit is None:
            self.assertNotIn("warning:", output)
        else:
            self.assertEqual(output.splitlines()[-1], self.WARNING.format(unit=unit))
        status, output, error = self.run_plan("status", "alpha", "--json")
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(json.loads(output)["plan_stale"], unit is not None)

    def test_sequential_unit_verdict_warns(self) -> None:
        self.plan_file(1000)
        self.verdict(self.base_unit("u1"), 2000)
        self.assert_stale("u1")

    def test_integration_warns(self) -> None:
        self.plan_file(1000)
        self.integration(self.base_unit("u2"), 2000)
        self.assert_stale("u2")

    def test_newest_change_names_its_unit(self) -> None:
        self.plan_file(1000)
        self.verdict(self.base_unit("u1"), 2000)
        self.integration(self.base_unit("u2"), 3000)
        self.assert_stale("u2")

    def test_verdict_of_live_worktree_does_not_warn(self) -> None:
        self.plan_file(1000)
        folder = self.base_unit("u3")
        (folder / "worktree-checkout").write_text("x", encoding="utf-8")
        self.verdict(folder, 2000)
        self.assert_stale(None)

    def test_newer_plan_does_not_warn(self) -> None:
        self.plan_file(3000)
        self.verdict(self.base_unit("u1"), 2000)
        self.integration(self.base_unit("u2"), 2000)
        self.assert_stale(None)

    def test_no_plan_md_does_not_warn(self) -> None:
        self.verdict(self.base_unit("u1"), 2000)
        self.assertFalse((self.pending_plan("alpha") / "plan.md").exists())
        self.assert_stale(None)


if __name__ == "__main__":
    unittest.main()


TEMPLATE_HEAD = "# Plan: alpha\n\n## Goal\n\n_What the plan achieves._\n\n"


class DecideResumeTests(PlanTests):
    def write_plan(self, name: str, text: str) -> Path:
        plan = self.pending_plan(name)
        plan.mkdir(parents=True, exist_ok=True)
        (plan / "plan.md").write_text(text, encoding="utf-8")
        return plan / "plan.md"

    def decide(self, text: str, *extra: str) -> tuple[int, str, str]:
        with mock.patch.object(bkf_plan, "today", return_value="2026-05-01"):
            return self.run_plan("decide", text, *extra)

    def test_decide_appends_after_existing_entries(self) -> None:
        path = self.write_plan("alpha", TEMPLATE_HEAD + "## Decisions\n\n- 2026-04-30: first\n- 2026-04-30: second\n\n## Waves\n\nLater.\n")
        status, output, error = self.decide("third")
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(output, f"{path.resolve()}\n")
        self.assertEqual(
            path.read_text(encoding="utf-8"),
            TEMPLATE_HEAD + "## Decisions\n\n- 2026-04-30: first\n- 2026-04-30: second\n- 2026-05-01: third\n\n## Waves\n\nLater.\n",
        )

    def test_decide_replaces_placeholder_on_fresh_plan(self) -> None:
        self.assertEqual(self.run_plan("new", "alpha")[0], 0)
        path = self.pending_plan("alpha") / "plan.md"
        self.assertEqual(self.decide("use plain files")[0], 0)
        text = path.read_text(encoding="utf-8")
        self.assertIn("## Decisions\n\n- 2026-05-01: use plain files\n\n## Waves\n", text)
        self.assertNotIn("_Choices made with the user, and why._", text)

    def test_decide_creates_section_before_resume(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n\n## Resume\n\nNext step.\n")
        self.assertEqual(self.decide("pick A")[0], 0)
        self.assertEqual(
            path.read_text(encoding="utf-8"),
            "# Plan: alpha\n\n## Decisions\n\n- 2026-05-01: pick A\n\n## Resume\n\nNext step.\n",
        )

    def test_decide_creates_section_at_end_when_no_resume(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n\n## Goal\n\nSomething.")
        self.assertEqual(self.decide("pick A")[0], 0)
        self.assertEqual(
            path.read_text(encoding="utf-8"),
            "# Plan: alpha\n\n## Goal\n\nSomething.\n\n## Decisions\n\n- 2026-05-01: pick A\n",
        )

    def test_decide_refuses_empty_and_multi_line(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n")
        for text in ("", "   ", "a\nb"):
            with self.subTest(text=text):
                status, output, error = self.decide(text)
                self.assertEqual((status, output), (1, ""))
                self.assertTrue(error.startswith("bkf plan: "))
        self.assertEqual(path.read_text(encoding="utf-8"), "# Plan: alpha\n")

    def test_decide_accepts_and_strips_trailing_newline(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n")
        self.assertEqual(self.decide("a\n")[0], 0)
        self.assertIn("- 2026-05-01: a\n", path.read_text(encoding="utf-8"))
        self.assertNotIn("- 2026-05-01: a\n\n-", path.read_text(encoding="utf-8"))

    def test_resume_replaces_multi_line_body_and_stops_at_next_heading(self) -> None:
        path = self.write_plan(
            "alpha",
            "# Plan: alpha\n\n## Resume\n\nOld one.\nOld two.\n\n## Waves\n\nKeep.\n",
        )
        status, output, error = self.run_plan("resume", "New one.\nNew two.\n\nNew three.", "--plan", "alpha")
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(output, f"{path.resolve()}\n")
        self.assertEqual(
            path.read_text(encoding="utf-8"),
            "# Plan: alpha\n\n## Resume\n\nNew one.\nNew two.\n\nNew three.\n\n## Waves\n\nKeep.\n",
        )

    def test_resume_creates_section_at_end(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n\n## Goal\n\nSomething.\n")
        self.assertEqual(self.run_plan("resume", "Next: unit b.")[0], 0)
        self.assertEqual(
            path.read_text(encoding="utf-8"),
            "# Plan: alpha\n\n## Goal\n\nSomething.\n\n## Resume\n\nNext: unit b.\n",
        )

    def test_resume_refuses_empty_and_drops_placeholder_lines(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n\n## Resume\n\nOld.\n")
        self.assertEqual(self.run_plan("resume", " \n ")[0], 1)
        self.assertEqual(path.read_text(encoding="utf-8"), "# Plan: alpha\n\n## Resume\n\nOld.\n")
        self.assertEqual(self.run_plan("resume", "_placeholder_\nReal.")[0], 0)
        self.assertEqual(path.read_text(encoding="utf-8"), "# Plan: alpha\n\n## Resume\n\nReal.\n")

    def test_last_section_without_trailing_newline_keeps_outside_bytes(self) -> None:
        head = "# Plan: alpha\r\n\r\n## Goal\r\n\r\nKept  spacing.\r\n\r\n"
        path = self.write_plan("alpha", head + "## Resume\n\nold")
        self.assertEqual(self.run_plan("resume", "new")[0], 0)
        self.assertEqual(path.read_bytes(), (head + "## Resume\n\nnew\n").encode("utf-8"))

    def test_middle_section_without_trailing_newline_keeps_outside_bytes(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n\n## Decisions\n\n- old\n## Resume\n\nend")
        self.assertEqual(self.decide("new")[0], 0)
        self.assertEqual(
            path.read_bytes(),
            b"# Plan: alpha\n\n## Decisions\n\n- old\n- 2026-05-01: new\n\n## Resume\n\nend",
        )

    def test_file_mode_is_kept(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n")
        os.chmod(path, 0o640)
        self.assertEqual(self.decide("x")[0], 0)
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)
        self.assertEqual(self.run_plan("resume", "y")[0], 0)
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)

    def test_plan_flag_chooses_one_of_several(self) -> None:
        self.write_plan("alpha", "# Plan: alpha\n")
        beta = self.write_plan("beta", "# Plan: beta\n")
        self.run_plan("approve", "beta")
        beta = self.running_plan("beta") / "plan.md"
        status, output, error = self.decide("for beta", "--plan", "beta")
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(output, f"{beta.resolve()}\n")
        self.assertIn("- 2026-05-01: for beta", beta.read_text(encoding="utf-8"))
        self.assertNotIn("for beta", self.pending_plan("alpha").joinpath("plan.md").read_text(encoding="utf-8"))

    def test_several_plans_without_flag_refuse(self) -> None:
        self.write_plan("alpha", "# Plan: alpha\n")
        self.write_plan("beta", "# Plan: beta\n")
        status, output, error = self.decide("x")
        self.assertEqual((status, output), (1, ""))
        self.assertEqual(error, f"bkf plan: several plans for {REPO}: alpha, beta\n")
        status, _, error = self.run_plan("resume", "x")
        self.assertEqual(status, 1)
        self.assertEqual(error, f"bkf plan: several plans for {REPO}: alpha, beta\n")

    def test_plan_without_plan_md_refuses(self) -> None:
        self.pending_plan("alpha").mkdir(parents=True)
        status, output, error = self.decide("x", "--plan", "alpha")
        self.assertEqual((status, output), (1, ""))
        self.assertEqual(error, "bkf plan: plan alpha has no plan.md\n")
        status, _, error = self.run_plan("resume", "x", "--plan", "alpha")
        self.assertEqual(status, 1)
        self.assertEqual(error, "bkf plan: plan alpha has no plan.md\n")
