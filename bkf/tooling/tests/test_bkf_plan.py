from __future__ import annotations

import contextlib
import io
import json
import subprocess
import tempfile
import os
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

import bkf_plan


def limit(name: str) -> int:
    return bkf_plan.SECTION_LIMITS[name].characters


def hint(name: str) -> str:
    return bkf_plan.SECTION_LIMITS[name].hint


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
        self.launches: list[tuple[list[str], str]] = []
        self.launch_status = 0
        launcher = mock.patch("bkf_launch.main", self.fake_launch)
        launcher.start()
        self.addCleanup(launcher.stop)

    def fake_launch(self, arguments: list[str]) -> int:
        prompt = Path(arguments[arguments.index("--prompt-file") + 1]).read_text(encoding="utf-8")
        self.launches.append((list(arguments), prompt))
        return self.launch_status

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
        self.assertEqual(output.splitlines(), [
            str(plan.resolve()),
            "next: write plan.md and the briefs, ask the user to approve the start checkpoint and to choose "
            "the models, record them with bkf plan models --plan alpha, then bkf plan approve alpha",
        ])
        self.assertTrue((plan / "briefs").is_dir())
        self.assertTrue((plan / "units").is_dir())
        lines = (plan / "plan.md").read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], "# Plan: alpha")
        headings = ["Goal", "Done when", "Models", "In force", "Waves", "Gate lines", "Resume"]
        for heading in headings:
            with self.subTest(heading=heading):
                index = lines.index(f"## {heading}")
                placeholder = lines[index + 2]
                self.assertTrue(placeholder.startswith("_") and placeholder.endswith("_"))
        self.assertNotIn("## Decisions", lines)
        self.assertFalse((plan / "decisions.md").exists())

    def test_template_placeholders_say_what_each_section_keeps(self) -> None:
        self.run_plan("new", "alpha")
        lines = (self.pending_plan("alpha") / "plan.md").read_text(encoding="utf-8").splitlines()
        expected = {
            "Models": ("written with bkf plan models", "coordinator: <model> [<effort>]",
                       "then the models of the units", "refuses a unit of this plan while this section is empty",
                       f"at most {limit('Models')} characters"),
            "In force": ("one entry per key", "a rule and its reason", "file of the plan folder",
                         "drops it in the same call", f"at most {bkf_plan.RULE_LIMIT} characters",
                         f"the section {limit('In force')}"),
            "Waves": ("still to run", "run together", "a closed wave keeps one line, what it delivered",
                      f"at most {limit('Waves')} characters"),
            "Resume": ("where the run is", "the next step", "beyond plan.md", "replaced at each wave",
                       "never added to", f"at most {limit('Resume')} characters"),
        }
        for heading, phrases in expected.items():
            placeholder = lines[lines.index(f"## {heading}") + 2].lower()
            for phrase in phrases:
                with self.subTest(heading=heading, phrase=phrase):
                    self.assertIn(phrase.lower(), placeholder)

    def test_each_subcommand_help_says_what_it_changes(self) -> None:
        limits = ", ".join(f"{name} {section.characters}" for name, section in bkf_plan.SECTION_LIMITS.items())
        refused = ("refused, with nothing written, while a limited section of plan.md is over its limit in "
                   f"characters: {limits}")
        expected = {
            "new": ("pending root", "briefs/", "units/"),
            "approve": ("running root", "new session", "--stay", "--here"),
            "status": ("unit folders", "never runs git", "counted and not listed"),
            "decide": ("decisions.md", "In force", "replacing", "--drop is repeatable", "combines with --rule",
                       f"at most {bkf_plan.RULE_LIMIT} characters", f"A --rule call is {refused}"),
            "resume": ("Resume section", f"The call is {refused}"),
            "models": ("Models section", "coordinator: <model> [<effort>]", "the models of the units", "decisions.md",
                       f"The call is {refused}"),
        }
        for command, phrases in expected.items():
            status, output, _ = self.run_plan(command, "--help")
            self.assertEqual(status, 0)
            text = " ".join(output.split())
            for phrase in phrases:
                with self.subTest(command=command, phrase=phrase):
                    self.assertIn(phrase, text)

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
        status, output, error = self.run_plan("approve", "alpha", "--model", "m")
        self.assertEqual((status, error), (0, ""))
        target = self.running_plan("alpha")
        self.assertEqual(output, f"{target.resolve()}\n")
        self.assertFalse(self.pending_plan("alpha").exists())
        self.assertTrue((target / "plan.md").is_file())

    def test_approve_hands_the_plan_to_a_new_coordinator_that_closes_this_session(self) -> None:
        self.run_plan("new", "alpha")
        status, output, error = self.run_plan("approve", "alpha", "--model", "opus", "--effort", "high")
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(len(self.launches), 1)
        arguments, prompt = self.launches[0]
        self.assertEqual(arguments[:3], ["claude", "--dir", str(self.repo.resolve())])
        self.assertEqual(arguments[arguments.index("--model") + 1], "opus")
        self.assertEqual(arguments[arguments.index("--effort") + 1], "high")
        self.assertEqual(arguments[arguments.index("--title") + 1], "plan alpha")
        self.assertIn("--handoff", arguments)
        self.assertIn("plan alpha", prompt)
        self.assertIn("already approved", prompt)
        self.assertIn("bkf plan status alpha", prompt)

    def test_approve_with_stay_keeps_this_session_open(self) -> None:
        self.run_plan("new", "alpha")
        status, output, error = self.run_plan("approve", "alpha", "--model", "m", "--stay")
        self.assertEqual((status, error), (0, ""))
        arguments, _ = self.launches[0]
        self.assertNotIn("--handoff", arguments)
        self.assertNotIn("--effort", arguments)
        self.assertIn("stays open", output)

    def test_approve_here_moves_the_plan_and_opens_no_session(self) -> None:
        self.run_plan("new", "alpha")
        status, output, error = self.run_plan("approve", "alpha", "--here")
        self.assertEqual((status, error), (0, ""))
        self.assertTrue(self.running_plan("alpha").is_dir())
        self.assertFalse(self.pending_plan("alpha").exists())
        self.assertEqual(self.launches, [])
        self.assertIn("this session coordinates plan alpha", output)

    def test_approve_here_refuses_the_handoff_options(self) -> None:
        self.run_plan("new", "alpha")
        for extra in (("--model", "m"), ("--effort", "high"), ("--stay",)):
            with self.subTest(extra=extra):
                status, _, error = self.run_plan("approve", "alpha", "--here", *extra)
                self.assertEqual(status, 2)
                self.assertIn("--here", error)
        self.assertTrue(self.pending_plan("alpha").is_dir())
        self.assertEqual(self.launches, [])

    def test_approve_needs_a_model_or_a_coordinator_line(self) -> None:
        self.run_plan("new", "alpha")
        status, output, error = self.run_plan("approve", "alpha")
        self.assertEqual((status, output), (1, ""))
        self.assertEqual(error, "bkf plan: --model is required, or a coordinator line in the plan's Models section "
                                "(bkf plan models)\n")
        self.assertTrue(self.pending_plan("alpha").is_dir())
        self.assertEqual(self.launches, [])

    def test_a_failed_launch_keeps_the_plan_approved_and_a_rerun_only_opens_the_coordinator(self) -> None:
        self.run_plan("new", "alpha")
        self.launch_status = 1
        status, _, error = self.run_plan("approve", "alpha", "--model", "m")
        self.assertEqual(status, 1)
        self.assertIn("run bkf plan approve alpha again", error)
        self.assertTrue(self.running_plan("alpha").is_dir())
        self.launch_status = 0
        status, output, error = self.run_plan("approve", "alpha", "--model", "m")
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(output, f"{self.running_plan('alpha').resolve()}\n")
        self.assertEqual(len(self.launches), 2)

    def test_approve_from_a_linked_worktree_opens_the_coordinator_there(self) -> None:
        self.run_plan("new", "alpha")
        linked = self.plain / "linked"
        git(self.repo, "worktree", "add", "-q", "-b", "side", str(linked))
        status, _, error = self.run_plan("approve", "alpha", "--model", "m", cwd=linked)
        self.assertEqual((status, error), (0, ""))
        arguments, _ = self.launches[0]
        self.assertEqual(arguments[arguments.index("--dir") + 1], str(linked.resolve()))
        self.assertTrue(self.running_plan("alpha").is_dir())

    def test_approve_refusals(self) -> None:
        status, _, error = self.run_plan("approve", "missing", "--model", "m")
        self.assertEqual(status, 1)
        self.assertTrue(error.startswith("bkf plan: "))

        self.run_plan("new", "alpha")
        self.running_plan("alpha").mkdir(parents=True)
        status, _, error = self.run_plan("approve", "alpha", "--model", "m")
        self.assertEqual(status, 1)
        self.assertTrue(error.startswith("bkf plan: "))
        self.assertTrue(self.pending_plan("alpha").is_dir())

        self.run_plan("new", "beta")
        (self.unit(self.pending_plan("beta"), "u1") / "worktree-checkout").write_text("x", encoding="utf-8")
        status, _, error = self.run_plan("approve", "beta", "--model", "m")
        self.assertEqual(status, 1)
        self.assertTrue(error.startswith("bkf plan: "))
        self.assertTrue(self.pending_plan("beta").is_dir())

    def test_list_shows_both_roots_of_this_repository_only(self) -> None:
        self.assertEqual(self.run_plan("list"), (0, "", ""))
        self.run_plan("new", "beta")
        self.run_plan("new", "alpha")
        self.run_plan("approve", "alpha", "--model", "m")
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
        self.assertEqual(output.splitlines()[0], str(self.pending_plan('alpha').resolve()))
        status, output, _ = self.run_plan("list", cwd=linked)
        self.assertEqual(status, 0)
        self.assertIn(f"alpha  pending  0 unit(s)  {self.pending_plan('alpha').resolve()}", output)

    def test_outside_git_every_subcommand_refuses(self) -> None:
        for arguments in (("new", "alpha"), ("approve", "alpha", "--model", "m"), ("list",), ("status",)):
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
        self.run_plan("approve", "beta", "--model", "m")
        status, _, error = self.run_plan("status")
        self.assertEqual(status, 1)
        self.assertEqual(error, f"bkf plan: several plans for {REPO}: alpha, beta\n")

    def test_status_without_name_reports_the_only_plan(self) -> None:
        self.run_plan("new", "alpha")
        self.run_plan("approve", "alpha", "--model", "m")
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

        h = self.unit(plan, "h-live")
        (h / "base").write_text("", encoding="utf-8")
        (h / "worktree-checkout").write_text("x", encoding="utf-8")
        (h / "receipt").mkdir()
        (h / "receipt" / "receipt.json").write_text(json.dumps({"red": 0}), encoding="utf-8")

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
                "  h-live: no round, receipt pass, worktree live",
                "  done: 2 units (bkf plan status --json lists every unit)",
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
MIGRATED = "moved {n} decision(s) to decisions.md; plan.md now keeps only In force: set each one that still binds the run with bkf plan decide --rule <key>\n"


class DecideResumeTests(PlanTests):
    def write_plan(self, name: str, text: str) -> Path:
        plan = self.pending_plan(name)
        plan.mkdir(parents=True, exist_ok=True)
        (plan / "plan.md").write_text(text, encoding="utf-8")
        return plan / "plan.md"

    def decide(self, text: str, *extra: str) -> tuple[int, str, str]:
        with mock.patch.object(bkf_plan, "today", return_value="2026-05-01"):
            return self.run_plan("decide", text, *extra)

    def test_decide_logs_to_decisions_file_and_keeps_plan_md(self) -> None:
        path = self.write_plan("alpha", TEMPLATE_HEAD + "## In force\n\n- **a**: x\n\n## Waves\n\nLater.\n")
        status, output, error = self.decide("third")
        self.assertEqual((status, error), (0, ""))
        log = self.pending_plan("alpha") / "decisions.md"
        self.assertEqual(output, f"{log.resolve()}\n")
        self.assertEqual(log.read_text(encoding="utf-8"), "# Decisions: alpha\n\n- 2026-05-01: third\n")
        self.assertEqual(path.read_text(encoding="utf-8"), TEMPLATE_HEAD + "## In force\n\n- **a**: x\n\n## Waves\n\nLater.\n")

    def test_decide_appends_lines_in_order_without_blank_lines(self) -> None:
        self.write_plan("alpha", "# Plan: alpha\n")
        self.decide("one")
        self.decide("two")
        log = self.pending_plan("alpha") / "decisions.md"
        self.assertEqual(log.read_text(encoding="utf-8"), "# Decisions: alpha\n\n- 2026-05-01: one\n- 2026-05-01: two\n")

    def test_decide_adds_missing_newline_before_new_line(self) -> None:
        self.write_plan("alpha", "# Plan: alpha\n")
        log = self.pending_plan("alpha") / "decisions.md"
        log.write_text("# Decisions: alpha\n\n- old", encoding="utf-8")
        self.assertEqual(self.decide("new")[0], 0)
        self.assertEqual(log.read_text(encoding="utf-8"), "# Decisions: alpha\n\n- old\n- 2026-05-01: new\n")

    def test_decide_on_fresh_plan_leaves_template_untouched(self) -> None:
        self.assertEqual(self.run_plan("new", "alpha")[0], 0)
        path = self.pending_plan("alpha") / "plan.md"
        before = path.read_bytes()
        self.assertEqual(self.decide("use plain files")[0], 0)
        self.assertEqual(path.read_bytes(), before)
        log = self.pending_plan("alpha") / "decisions.md"
        self.assertEqual(log.read_text(encoding="utf-8"), "# Decisions: alpha\n\n- 2026-05-01: use plain files\n")

    def test_decide_moves_decisions_section_to_log_in_order(self) -> None:
        path = self.write_plan("alpha", TEMPLATE_HEAD + "## Decisions\n\n- 2026-04-30: first\n- 2026-04-30: second\n\n## Waves\n\nLater.\n")
        status, output, error = self.decide("third")
        self.assertEqual((status, error), (0, ""))
        log = self.pending_plan("alpha") / "decisions.md"
        self.assertEqual(output, f"{log.resolve()}\n{path.resolve()}\n" + MIGRATED.format(n=2))
        self.assertEqual(
            log.read_text(encoding="utf-8"),
            "# Decisions: alpha\n\n- 2026-04-30: first\n- 2026-04-30: second\n- 2026-05-01: third\n",
        )
        self.assertEqual(path.read_text(encoding="utf-8"), TEMPLATE_HEAD + "## Waves\n\nLater.\n")

    def test_migration_skips_placeholder_and_blank_lines(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n\n## Decisions\n\n_Choices made with the user, and why._\n\n- a\n\n- b\n\n## Waves\n")
        status, output, error = self.decide("c")
        self.assertEqual((status, error), (0, ""))
        log = self.pending_plan("alpha") / "decisions.md"
        self.assertEqual(output, f"{log.resolve()}\n{path.resolve()}\n" + MIGRATED.format(n=2))
        self.assertEqual(log.read_text(encoding="utf-8"), "# Decisions: alpha\n\n- a\n- b\n- 2026-05-01: c\n")

    def test_migration_of_placeholder_only_section_reports_zero(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n\n## Decisions\n\n_Choices made with the user, and why._\n\n## Waves\n")
        status, output, error = self.decide("c")
        self.assertEqual((status, error), (0, ""))
        log = self.pending_plan("alpha") / "decisions.md"
        self.assertEqual(output, f"{log.resolve()}\n{path.resolve()}\n" + MIGRATED.format(n=0))
        self.assertEqual(log.read_text(encoding="utf-8"), "# Decisions: alpha\n\n- 2026-05-01: c\n")

    def test_second_decide_moves_nothing(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n\n## Decisions\n\n- first\n\n## Waves\n")
        self.assertEqual(self.decide("second")[0], 0)
        migrated = path.read_bytes()
        status, output, error = self.decide("third")
        self.assertEqual((status, error), (0, ""))
        log = self.pending_plan("alpha") / "decisions.md"
        self.assertEqual(output, f"{log.resolve()}\n")
        self.assertEqual(path.read_bytes(), migrated)
        self.assertEqual(
            log.read_text(encoding="utf-8"),
            "# Decisions: alpha\n\n- first\n- 2026-05-01: second\n- 2026-05-01: third\n",
        )

    def test_migration_followed_by_rule(self) -> None:
        path = self.write_plan("alpha", TEMPLATE_HEAD + "## Decisions\n\n- 2026-04-30: first\n\n## Waves\n\nLater.\n")
        status, output, error = self.decide("pick A", "--rule", "pick")
        self.assertEqual((status, error), (0, ""))
        log = self.pending_plan("alpha") / "decisions.md"
        self.assertEqual(output, f"{log.resolve()}\n{path.resolve()}\n" + MIGRATED.format(n=1))
        self.assertEqual(
            log.read_text(encoding="utf-8"),
            "# Decisions: alpha\n\n- 2026-04-30: first\n- 2026-05-01 [pick]: pick A\n",
        )
        self.assertEqual(
            path.read_text(encoding="utf-8"),
            TEMPLATE_HEAD + "## In force\n\n- **pick**: pick A\n\n## Waves\n\nLater.\n",
        )

    def test_rule_replaces_existing_key_in_place(self) -> None:
        path = self.write_plan("alpha", TEMPLATE_HEAD + "## In force\n\n- **a**: old\n- **b**: keep\n\n## Waves\n\nLater.\n")
        status, output, error = self.decide("new", "--rule", "a")
        self.assertEqual((status, error), (0, ""))
        log = self.pending_plan("alpha") / "decisions.md"
        self.assertEqual(output, f"{log.resolve()}\n{path.resolve()}\n")
        self.assertEqual(log.read_text(encoding="utf-8"), "# Decisions: alpha\n\n- 2026-05-01 [a]: new\n")
        self.assertEqual(
            path.read_text(encoding="utf-8"),
            TEMPLATE_HEAD + "## In force\n\n- **a**: new\n- **b**: keep\n\n## Waves\n\nLater.\n",
        )

    def test_rule_appends_new_key_after_existing_entries(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n\n## In force\n\n- **a**: x\n- **b**: y\n\n## Waves\n")
        self.assertEqual(self.decide("z", "--rule", "c")[0], 0)
        self.assertEqual(
            path.read_text(encoding="utf-8"),
            "# Plan: alpha\n\n## In force\n\n- **a**: x\n- **b**: y\n- **c**: z\n\n## Waves\n",
        )

    def test_rule_creates_section_before_waves(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n\n## Goal\n\nG.\n\n## Waves\n\nW.\n")
        self.assertEqual(self.decide("x", "--rule", "a")[0], 0)
        self.assertEqual(
            path.read_text(encoding="utf-8"),
            "# Plan: alpha\n\n## Goal\n\nG.\n\n## In force\n\n- **a**: x\n\n## Waves\n\nW.\n",
        )

    def test_rule_creates_section_before_resume_without_waves(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n\n## Resume\n\nNext step.\n")
        self.assertEqual(self.decide("x", "--rule", "a")[0], 0)
        self.assertEqual(
            path.read_text(encoding="utf-8"),
            "# Plan: alpha\n\n## In force\n\n- **a**: x\n\n## Resume\n\nNext step.\n",
        )

    def test_rule_creates_section_at_end_without_waves_or_resume(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n\n## Goal\n\nSomething.\n")
        self.assertEqual(self.decide("x", "--rule", "a")[0], 0)
        self.assertEqual(
            path.read_text(encoding="utf-8"),
            "# Plan: alpha\n\n## Goal\n\nSomething.\n\n## In force\n\n- **a**: x\n",
        )

    def test_rule_on_fresh_plan_replaces_placeholder(self) -> None:
        self.assertEqual(self.run_plan("new", "alpha")[0], 0)
        path = self.pending_plan("alpha") / "plan.md"
        self.assertEqual(self.decide("use plain files", "--rule", "files")[0], 0)
        text = path.read_text(encoding="utf-8")
        self.assertIn("## In force\n\n- **files**: use plain files\n\n## Waves\n", text)
        self.assertNotIn("_Decisions, accepted limits", text)

    def test_drop_of_only_entry_leaves_empty_section(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n\n## In force\n\n- **a**: x\n\n## Waves\n\nW.\n")
        status, output, error = self.decide("gone", "--drop", "a")
        self.assertEqual((status, error), (0, ""))
        log = self.pending_plan("alpha") / "decisions.md"
        self.assertEqual(output, f"{log.resolve()}\n{path.resolve()}\n")
        self.assertEqual(log.read_text(encoding="utf-8"), "# Decisions: alpha\n\n- 2026-05-01 [a] dropped: gone\n")
        self.assertEqual(path.read_text(encoding="utf-8"), "# Plan: alpha\n\n## In force\n\n## Waves\n\nW.\n")

    def test_drop_of_middle_entry_keeps_others(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n\n## In force\n\n- **a**: 1\n- **b**: 2\n- **c**: 3\n\n## Waves\n")
        self.assertEqual(self.decide("moved on", "--drop", "b")[0], 0)
        self.assertEqual(
            path.read_text(encoding="utf-8"),
            "# Plan: alpha\n\n## In force\n\n- **a**: 1\n- **c**: 3\n\n## Waves\n",
        )

    def test_drop_of_missing_key_refuses_and_writes_nothing(self) -> None:
        text = "# Plan: alpha\n\n## Decisions\n\n- old\n\n## In force\n\n- **a**: x\n\n## Waves\n"
        path = self.write_plan("alpha", text)
        status, output, error = self.decide("x", "--drop", "zz")
        self.assertEqual((status, output), (1, ""))
        self.assertEqual(error, "bkf plan: no rule zz in force\n")
        self.assertEqual(path.read_text(encoding="utf-8"), text)
        self.assertFalse((self.pending_plan("alpha") / "decisions.md").exists())

    def plan_files(self) -> tuple[bytes, bytes]:
        plan = self.pending_plan("alpha")
        return (plan / "plan.md").read_bytes(), (plan / "decisions.md").read_bytes()

    def write_log(self) -> None:
        (self.pending_plan("alpha") / "decisions.md").write_text("# Decisions: alpha\n\n- old\n", encoding="utf-8")

    def last_log_line(self) -> str:
        return (self.pending_plan("alpha") / "decisions.md").read_text(encoding="utf-8").splitlines()[-1]

    def plan_with_rules(self, rules: dict[str, str]) -> Path:
        entries = "".join(f"- **{key}**: {text}\n" for key, text in rules.items())
        path = self.write_plan("alpha", f"# Plan: alpha\n\n## In force\n\n{entries}\n## Waves\n")
        self.write_log()
        return path

    def section_size(self, rules: dict[str, str]) -> int:
        return len("\n" + "".join(f"- **{key}**: {text}\n" for key, text in rules.items()) + "\n")

    def filler_to(self, section_size: int, rules: dict[str, str]) -> str:
        return "f" * (section_size - self.section_size({**rules, "filler": ""}))

    def over_limit_rules(self) -> dict[str, str]:
        rules = {"zeta": "z" * 30, "alpha-rule": "a" * 50}
        return {**rules, "mid": "m" * limit("In force")}

    def test_rule_and_drops_in_one_call_replace_the_superseded_rules(self) -> None:
        path = self.plan_with_rules({"a": "1", "b": "2", "c": "3"})
        status, output, error = self.decide("merged", "--rule", "d", "--drop", "a", "--drop", "c")
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(path.read_text(encoding="utf-8"),
                         "# Plan: alpha\n\n## In force\n\n- **b**: 2\n- **d**: merged\n\n## Waves\n")
        self.assertEqual(self.last_log_line(), "- 2026-05-01 [d] replaces [a], [c]: merged")

    def test_several_drops_without_a_rule(self) -> None:
        path = self.plan_with_rules({"a": "1", "b": "2", "c": "3"})
        self.assertEqual(self.decide("over", "--drop", "c", "--drop", "a", "--drop", "c")[0], 0)
        self.assertEqual(path.read_text(encoding="utf-8"),
                         "# Plan: alpha\n\n## In force\n\n- **b**: 2\n\n## Waves\n")
        self.assertEqual(self.last_log_line(), "- 2026-05-01 [c], [a] dropped: over")

    def test_refused_drops_write_nothing(self) -> None:
        self.plan_with_rules({"a": "1", "b": "2"})
        before = self.plan_files()
        cases = {
            ("--drop", "a", "--drop", "zz"): "no rule zz in force",
            ("--rule", "c", "--drop", "a", "--drop", "zz"): "no rule zz in force",
            ("--drop", "a", "--drop", "Bad"): "invalid key Bad: use lowercase letters, digits and hyphens",
            ("--rule", "a", "--drop", "a"): "--drop a names the rule being set: setting a key again already "
                                            "replaces it, so leave that --drop out",
        }
        for extra, message in cases.items():
            with self.subTest(extra=extra):
                self.assertEqual(self.decide("x", *extra), (1, "", f"bkf plan: {message}\n"))
                self.assertEqual(self.plan_files(), before)

    def test_rule_text_over_its_limit_is_refused_and_writes_nothing(self) -> None:
        self.plan_with_rules({"a": "1"})
        before = self.plan_files()
        text = "r" * (bkf_plan.RULE_LIMIT + 1)
        status, output, error = self.decide(text, "--rule", "b")
        self.assertEqual((status, output), (1, ""))
        self.assertEqual(error, f"bkf plan: rule is {len(text)} characters, over {bkf_plan.RULE_LIMIT}: keep the "
                                "rule and its reason, and put the detail in a file of the plan folder that the "
                                "rule names\n")
        self.assertEqual(self.plan_files(), before)

    def test_rule_limit_does_not_bind_a_rule_at_it_nor_a_plain_decision_or_drop(self) -> None:
        self.plan_with_rules({"a": "1"})
        long_text = "r" * (bkf_plan.RULE_LIMIT + 1)
        self.assertEqual(self.decide("r" * bkf_plan.RULE_LIMIT, "--rule", "b")[0], 0)
        self.assertEqual(self.decide(long_text)[0], 0)
        self.assertEqual(self.decide(long_text, "--drop", "a")[0], 0)

    def test_rule_may_fill_in_force_to_its_limit_and_no_further(self) -> None:
        for excess, status in ((1, 1), (0, 0)):
            with self.subTest(excess=excess):
                rules = {"a": "1"}
                filled = limit("In force") - self.section_size({"new": "y"}) + len("\n\n") + excess
                rules["filler"] = self.filler_to(filled, {"a": "1"})
                self.assertEqual(self.section_size({**rules, "new": "y"}), limit("In force") + excess)
                self.plan_with_rules(rules)
                self.assertEqual(self.decide("y", "--rule", "new")[0], status)

    def test_rule_that_grows_in_force_past_its_limit_lists_every_rule_and_writes_nothing(self) -> None:
        rules = self.over_limit_rules()
        self.plan_with_rules(rules)
        before = self.plan_files()
        status, output, error = self.decide("y", "--rule", "new")
        self.assertEqual((status, output), (1, ""))
        stored = {**rules, "new": "y"}
        sizes = [f"  {key}: {len(f'- **{key}**: {text}')}" for key, text in stored.items()]
        self.assertEqual(error.splitlines(), [
            f"bkf plan: In force would be {self.section_size(stored)} characters, over {limit('In force')}: "
            f"{hint('In force')}",
            *sizes,
        ])
        self.assertEqual(self.plan_files(), before)

    def test_over_limit_in_force_refuses_a_rule_even_when_it_shrinks_the_section(self) -> None:
        self.plan_with_rules(self.over_limit_rules())
        before = self.plan_files()
        for rule_text in ("a" * 51, "a" * 50, "short"):
            with self.subTest(rule_text=rule_text):
                self.assertEqual(self.decide(rule_text, "--rule", "alpha-rule")[0], 1)
                self.assertEqual(self.plan_files(), before)

    def test_over_limit_in_force_takes_a_rule_only_with_drops_that_bring_it_under(self) -> None:
        path = self.plan_with_rules(self.over_limit_rules())
        before = self.plan_files()
        self.assertEqual(self.decide("n", "--rule", "new", "--drop", "alpha-rule")[0], 1)
        self.assertEqual(self.plan_files(), before)
        self.assertEqual(self.decide("n", "--rule", "new", "--drop", "mid")[0], 0)
        self.assertIn("- **new**: n\n", path.read_text(encoding="utf-8"))

    def over_limit_body(self, name: str, excess: int = 1) -> str:
        entry = "- **kept**: k\n"
        head = "\n" + (entry if name == "In force" else "")
        return head + "x" * (limit(name) + excess - len(head) - len("\n\n")) + "\n\n"

    def plan_with_bodies(self, bodies: dict[str, str]) -> Path:
        sections = "".join(f"## {name}\n{body}" for name, body in bodies.items())
        path = self.write_plan("alpha", f"# Plan: alpha\n\n{sections}## Gate lines\n")
        self.write_log()
        return path

    def adding_writes(self) -> dict[str, Callable[[], tuple[int, str, str]]]:
        return {"rule": lambda: self.decide("y", "--rule", "new"),
                "rule with a drop": lambda: self.decide("y", "--rule", "new", "--drop", "kept"),
                "resume": lambda: self.run_plan("resume", "Next.")}

    def test_every_adding_write_is_refused_while_waves_is_over_its_limit(self) -> None:
        self.plan_with_bodies({"In force": "\n- **kept**: k\n\n", "Waves": self.over_limit_body("Waves"),
                               "Resume": "\nOld.\n\n"})
        before = self.plan_files()
        for write_name, write in self.adding_writes().items():
            with self.subTest(write=write_name):
                self.assertEqual(write(), (1, "", f"bkf plan: Waves would be {limit('Waves') + 1} characters, "
                                                  f"over {limit('Waves')}: {hint('Waves')}\n"))
                self.assertEqual(self.plan_files(), before)

    def test_writes_that_only_remove_pass_with_every_limited_section_over(self) -> None:
        bodies = {name: self.over_limit_body(name) for name in bkf_plan.SECTION_LIMITS}
        path = self.plan_with_bodies({**bodies, "Decisions": "\n- legacy\n\n"})
        self.assertEqual(self.decide("migrates")[0], 0)
        self.assertNotIn("## Decisions", path.read_text(encoding="utf-8"))
        self.assertIn("- legacy\n- 2026-05-01: migrates\n",
                      (path.parent / "decisions.md").read_text(encoding="utf-8"))
        self.assertEqual(self.decide("plain")[0], 0)
        self.assertEqual(self.decide("gone", "--drop", "kept")[0], 0)
        self.assertNotIn("**kept**", path.read_text(encoding="utf-8"))

    def test_refusal_names_every_section_over_its_limit_in_plan_order_with_keys_where_there_are_keys(self) -> None:
        order = ["Waves", "In force", "Resume"]
        path = self.plan_with_bodies({name: self.over_limit_body(name) for name in order})
        before = self.plan_files()
        status, output, error = self.decide("y", "--rule", "kept")
        self.assertEqual((status, output), (1, ""))
        in_force = path.read_text(encoding="utf-8").split("## In force\n")[1].split("## ")[0]
        stored = in_force.replace("- **kept**: k\n", "- **kept**: y\n")
        filler = stored.strip().splitlines()[1]
        self.assertTrue(filler.startswith("x"))
        self.assertEqual(error.splitlines(), [
            f"bkf plan: Waves would be {limit('Waves') + 1} characters, over {limit('Waves')}: {hint('Waves')}",
            f"In force would be {limit('In force') + 1} characters, over {limit('In force')}: {hint('In force')}",
            f"  kept: {len('- **kept**: y')}",
            f"Resume would be {limit('Resume') + 1} characters, over {limit('Resume')}: {hint('Resume')}",
        ])
        self.assertEqual(self.plan_files(), before)

    def test_a_section_exactly_at_its_limit_passes_and_one_over_does_not(self) -> None:
        for name in bkf_plan.SECTION_LIMITS:
            for excess, status in ((1, 1), (0, 0)):
                with self.subTest(name=name, excess=excess):
                    self.plan_with_bodies({name: self.over_limit_body(name, excess)})
                    write = "rule" if name == "Resume" else "resume"
                    self.assertEqual(self.adding_writes()[write]()[0], status)

    def test_a_new_entry_in_the_table_limits_its_section(self) -> None:
        self.plan_with_bodies({"Goal": "\nA long goal.\n\n"})
        before = self.plan_files()
        with mock.patch.dict(bkf_plan.SECTION_LIMITS, {"Goal": bkf_plan.SectionLimit(5, "say less")}):
            status, _, error = self.run_plan("resume", "Next.")
        self.assertEqual((status, error), (1, "bkf plan: Goal would be 15 characters, over 5: say less\n"))
        self.assertEqual(self.plan_files(), before)

    def test_resume_may_fill_its_section_to_the_limit_and_no_further(self) -> None:
        self.run_plan("new", "alpha")
        self.write_log()
        longest = "r" * (limit("Resume") - len("\n\n"))
        before = self.plan_files()
        status, output, error = self.run_plan("resume", longest + "r")
        self.assertEqual((status, output), (1, ""))
        self.assertEqual(error, f"bkf plan: Resume would be {limit('Resume') + 1} characters, over "
                                f"{limit('Resume')}: {hint('Resume')}\n")
        self.assertEqual(self.plan_files(), before)
        self.assertEqual(self.run_plan("resume", longest)[0], 0)

    def test_resume_refuses_a_heading_that_would_carry_text_past_its_limit(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n\n## Resume\n\nOld.\n")
        status, output, error = self.run_plan("resume", "Next.\n## Diary\n" + "d" * limit("Resume"))
        self.assertEqual((status, output), (1, ""))
        self.assertEqual(error, "bkf plan: resume has the line '## Diary', which would start a new section of "
                                "plan.md: write it without the ##\n")
        self.assertEqual(path.read_text(encoding="utf-8"), "# Plan: alpha\n\n## Resume\n\nOld.\n")

    def plan_of_size(self, size: int) -> Path:
        frame = "# Plan: alpha\n\n## Goal\n\n{}\n\n## Done when\n\nshort\n\n## Resume\n\nNext.\n"
        return self.write_plan("alpha", frame.format("g" * (size - len(frame.format("")))))

    def note_for(self, path: Path) -> str:
        text = path.read_text(encoding="utf-8")
        bodies = {}
        for chunk in text.split("\n## ")[1:]:
            name, body = chunk.split("\n", 1)
            bodies[name] = len(body) + (0 if text.endswith(chunk) else 1)
        listing = ", ".join(f"{name} {size}" for name, size in sorted(bodies.items(), key=lambda item: -item[1]))
        return (f"note: plan.md is {len(text)} characters, over {bkf_plan.PLAN_NOTE_THRESHOLD}; its sections, "
                f"largest first: {listing}; a closed wave keeps one line in Waves, and rules that no longer bind "
                "are dropped with bkf plan decide --drop")

    def test_resume_notes_a_plan_over_the_threshold(self) -> None:
        path = self.plan_of_size(bkf_plan.PLAN_NOTE_THRESHOLD + 1)
        status, output, error = self.run_plan("resume", "Next.")
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(len(path.read_text(encoding="utf-8")), bkf_plan.PLAN_NOTE_THRESHOLD + 1)
        self.assertEqual(output.splitlines(), [str(path.resolve()), self.note_for(path)])

    def test_decide_that_writes_plan_md_notes_a_plan_over_the_threshold(self) -> None:
        path = self.plan_of_size(bkf_plan.PLAN_NOTE_THRESHOLD + 1)
        log = self.pending_plan("alpha") / "decisions.md"
        for extra in (("--rule", "a"), ("--drop", "a")):
            with self.subTest(extra=extra):
                status, output, error = self.decide("x", *extra)
                self.assertEqual((status, error), (0, ""))
                self.assertEqual(output.splitlines(),
                                 [str(log.resolve()), str(path.resolve()), self.note_for(path)])
        self.assertEqual(self.decide("plain"), (0, f"{log.resolve()}\n", ""))

    def test_a_plan_at_the_threshold_gets_no_note(self) -> None:
        path = self.plan_of_size(bkf_plan.PLAN_NOTE_THRESHOLD)
        self.assertEqual(self.run_plan("resume", "Next."), (0, f"{path.resolve()}\n", ""))
        self.assertEqual(len(path.read_text(encoding="utf-8")), bkf_plan.PLAN_NOTE_THRESHOLD)

    def test_invalid_key_refuses_and_writes_nothing(self) -> None:
        text = "# Plan: alpha\n\n## Decisions\n\n- old\n"
        path = self.write_plan("alpha", text)
        for option in ("--rule", "--drop"):
            for key in ("Bad", "a_b", "has space", "dot.name"):
                with self.subTest(option=option, key=key):
                    status, output, error = self.decide("x", option, key)
                    self.assertEqual((status, output), (1, ""))
                    self.assertEqual(error, f"bkf plan: invalid key {key}: use lowercase letters, digits and hyphens\n")
                    self.assertEqual(path.read_text(encoding="utf-8"), text)
                    self.assertFalse((self.pending_plan("alpha") / "decisions.md").exists())

    def test_decisions_file_and_plan_md_keep_their_modes(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n\n## In force\n\n- **a**: x\n")
        log = self.pending_plan("alpha") / "decisions.md"
        log.write_text("# Decisions: alpha\n\n", encoding="utf-8")
        os.chmod(log, 0o640)
        os.chmod(path, 0o600)
        self.assertEqual(self.decide("y", "--rule", "a")[0], 0)
        self.assertEqual(log.stat().st_mode & 0o777, 0o640)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_decide_refuses_empty_and_multi_line(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n")
        for text in ("", "   ", "a\nb"):
            with self.subTest(text=text):
                status, output, error = self.decide(text)
                self.assertEqual((status, output), (1, ""))
                self.assertTrue(error.startswith("bkf plan: "))
        self.assertEqual(path.read_text(encoding="utf-8"), "# Plan: alpha\n")
        self.assertFalse((self.pending_plan("alpha") / "decisions.md").exists())

    def test_decide_accepts_and_strips_trailing_newline(self) -> None:
        self.write_plan("alpha", "# Plan: alpha\n")
        self.assertEqual(self.decide("a\n")[0], 0)
        log = (self.pending_plan("alpha") / "decisions.md").read_text(encoding="utf-8")
        self.assertIn("- 2026-05-01: a\n", log)
        self.assertNotIn("- 2026-05-01: a\n\n-", log)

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
        self.assertEqual(path.read_bytes(), b"# Plan: alpha\n\n## Resume\n\nend")
        log = self.pending_plan("alpha") / "decisions.md"
        self.assertEqual(log.read_bytes(), b"# Decisions: alpha\n\n- old\n- 2026-05-01: new\n")

    def test_file_mode_is_kept(self) -> None:
        path = self.write_plan("alpha", "# Plan: alpha\n")
        os.chmod(path, 0o640)
        self.assertEqual(self.run_plan("resume", "y")[0], 0)
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)

    def test_plan_flag_chooses_one_of_several(self) -> None:
        self.write_plan("alpha", "# Plan: alpha\n")
        self.write_plan("beta", "# Plan: beta\n")
        self.run_plan("approve", "beta", "--model", "m")
        log = self.running_plan("beta") / "decisions.md"
        status, output, error = self.decide("for beta", "--plan", "beta")
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(output, f"{log.resolve()}\n")
        self.assertIn("- 2026-05-01: for beta", log.read_text(encoding="utf-8"))
        self.assertFalse((self.pending_plan("alpha") / "decisions.md").exists())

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


PLAN_WITH_IN_FORCE = "# Plan: alpha\n\n## Goal\n\nG.\n\n## In force\n\n- **a**: x\n\n## Waves\n\nW.\n"


class ModelsTests(PlanTests):
    def write_plan(self, text: str) -> Path:
        plan = self.pending_plan("alpha")
        plan.mkdir(parents=True, exist_ok=True)
        (plan / "plan.md").write_text(text, encoding="utf-8")
        return plan / "plan.md"

    def models(self, text: str) -> tuple[int, str, str]:
        with mock.patch.object(bkf_plan, "today", return_value="2026-05-01"):
            return self.run_plan("models", text, "--plan", "alpha")

    def assert_refused(self, text: str, message: str) -> None:
        path = self.write_plan(PLAN_WITH_IN_FORCE)
        log = self.pending_plan("alpha") / "decisions.md"
        log.write_text("# Decisions: alpha\n\n- old\n", encoding="utf-8")
        before = (path.read_bytes(), log.read_bytes())
        status, output, error = self.models(text)
        self.assertEqual((status, output), (1, ""))
        self.assertTrue(error.startswith("bkf plan: "))
        self.assertIn(message, error)
        self.assertEqual((path.read_bytes(), log.read_bytes()), before)

    def test_models_writes_section_before_in_force_and_replaces_it_on_a_second_call(self) -> None:
        path = self.write_plan(PLAN_WITH_IN_FORCE)
        status, _, error = self.models("coordinator: opus high\nsonnet")
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(
            path.read_text(encoding="utf-8"),
            "# Plan: alpha\n\n## Goal\n\nG.\n\n## Models\n\ncoordinator: opus high\nsonnet\n\n"
            "## In force\n\n- **a**: x\n\n## Waves\n\nW.\n",
        )
        self.assertEqual(self.models("coordinator: haiku")[0], 0)
        self.assertEqual(
            path.read_text(encoding="utf-8"),
            "# Plan: alpha\n\n## Goal\n\nG.\n\n## Models\n\ncoordinator: haiku\n\n"
            "## In force\n\n- **a**: x\n\n## Waves\n\nW.\n",
        )

    def test_models_on_fresh_plan_replaces_the_template_placeholder(self) -> None:
        self.assertEqual(self.run_plan("new", "alpha")[0], 0)
        path = self.pending_plan("alpha") / "plan.md"
        self.assertEqual(self.run_plan("models", "coordinator: opus", "--plan", "alpha")[0], 0)
        lines = path.read_text(encoding="utf-8").splitlines()
        models = lines[lines.index("## Models") + 1:lines.index("## In force")]
        self.assertEqual([line for line in models if line], ["coordinator: opus"])

    def test_models_logs_one_line_joined_with_slashes(self) -> None:
        path = self.write_plan(PLAN_WITH_IN_FORCE)
        status, output, error = self.models("coordinator: opus high\nsonnet\n\nhaiku")
        self.assertEqual((status, error), (0, ""))
        log = self.pending_plan("alpha") / "decisions.md"
        self.assertEqual(output, f"{log.resolve()}\n{path.resolve()}\n")
        self.assertEqual(
            log.read_text(encoding="utf-8"),
            "# Decisions: alpha\n\n- 2026-05-01 [models]: coordinator: opus high / sonnet / haiku\n",
        )

    def test_models_refuses_empty_text(self) -> None:
        self.assert_refused(" \n ", "models is empty")

    def test_models_refuses_a_first_line_that_is_not_a_coordinator_line(self) -> None:
        for text in ("sonnet\ncoordinator: opus", "coordinator:", "coordinator: opus high extra", "_placeholder_"):
            with self.subTest(text=text):
                self.assert_refused(text, "the first line of models must be coordinator: <model> [<effort>]")

    def test_models_refuses_a_line_that_starts_a_section(self) -> None:
        self.assert_refused("coordinator: opus\n## Extra", "which would start a new section of plan.md")

    def test_models_refuses_a_body_over_its_limit(self) -> None:
        self.assert_refused("coordinator: opus\n" + "x" * limit("Models"), "Models would be")

    def test_coordinator_of_reads_model_with_and_without_effort(self) -> None:
        with_effort = "# Plan\n\n## Models\n\ncoordinator: opus high\nsonnet\n\n## In force\n"
        without_effort = "# Plan\n\n## Models\n\ncoordinator: sonnet\n\n## In force\n"
        self.assertEqual(bkf_plan.coordinator_of(with_effort), ("opus", "high"))
        self.assertEqual(bkf_plan.coordinator_of(without_effort), ("sonnet", None))

    def test_coordinator_of_is_none_for_a_placeholder_only_section(self) -> None:
        plan_text = "# Plan\n\n## Models\n\n_The models the user chose._\n\n## In force\n"
        self.assertIsNone(bkf_plan.coordinator_of(plan_text))

    def test_coordinator_of_is_none_without_a_models_section(self) -> None:
        self.assertIsNone(bkf_plan.coordinator_of("# Plan\n\n## In force\n\n- **a**: x\n"))

    def test_plan_has_models_tells_a_filled_section_from_a_missing_file_or_placeholder(self) -> None:
        plan_md = self.pending_plan("alpha") / "plan.md"
        self.assertFalse(bkf_plan.plan_has_models(plan_md))
        self.write_plan("# Plan\n\n## Models\n\n_The models the user chose._\n\n## In force\n")
        self.assertFalse(bkf_plan.plan_has_models(plan_md))
        self.write_plan("# Plan\n\n## Models\n\ncoordinator: opus\n\n## In force\n")
        self.assertTrue(bkf_plan.plan_has_models(plan_md))

    def test_approve_without_model_hands_off_with_the_coordinator_model_and_effort(self) -> None:
        self.run_plan("new", "alpha")
        self.assertEqual(self.run_plan("models", "coordinator: opus high", "--plan", "alpha")[0], 0)
        status, _, error = self.run_plan("approve", "alpha")
        self.assertEqual((status, error), (0, ""))
        arguments, _ = self.launches[0]
        self.assertEqual(arguments[arguments.index("--model") + 1], "opus")
        self.assertEqual(arguments[arguments.index("--effort") + 1], "high")

    def test_approving_a_running_plan_again_reopens_with_the_coordinator_model(self) -> None:
        self.run_plan("new", "alpha")
        self.run_plan("models", "coordinator: opus high", "--plan", "alpha")
        self.run_plan("approve", "alpha", "--here")
        status, _, error = self.run_plan("approve", "alpha")
        self.assertEqual((status, error), (0, ""))
        arguments, _ = self.launches[0]
        self.assertEqual(arguments[arguments.index("--model") + 1], "opus")

    def test_explicit_model_wins_over_the_coordinator_line(self) -> None:
        self.run_plan("new", "alpha")
        self.run_plan("models", "coordinator: opus high", "--plan", "alpha")
        status, _, error = self.run_plan("approve", "alpha", "--model", "sonnet")
        self.assertEqual((status, error), (0, ""))
        arguments, _ = self.launches[0]
        self.assertEqual(arguments[arguments.index("--model") + 1], "sonnet")
        self.assertNotIn("--effort", arguments)


class ResumeHandoffHintTests(PlanTests):
    SESSION = "sid-plan"

    def setUp(self) -> None:
        super().setUp()
        self.home = Path(self.directory.name).resolve() / "home"
        self.environ = {**self.environ, "HOME": str(self.home), "CLAUDE_CODE_SESSION_ID": self.SESSION}
        self.run_plan("new", "alpha")

    def transcript(self, tokens: int) -> None:
        project = self.home / ".claude" / "projects" / "-repo"
        project.mkdir(parents=True, exist_ok=True)
        (project / f"{self.SESSION}.jsonl").write_text(
            json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": tokens}}}) + "\n",
            encoding="utf-8")

    def resume(self) -> tuple[int, str, str]:
        return self.run_plan("resume", "Next: wave 2.", "--plan", "alpha")

    def hint(self, tokens: int) -> str:
        return (f"next: bkf plan handoff alpha (this session holds {tokens} tokens of context; "
                "a fresh coordinator starts from plan.md and Resume)\n")

    def test_resume_names_handoff_over_the_threshold(self) -> None:
        tokens = bkf_plan.HANDOFF_CONTEXT_TOKENS + 1
        self.transcript(tokens)
        status, output, error = self.resume()
        self.assertEqual((status, error), (0, ""))
        self.assertTrue(output.endswith(self.hint(tokens)))

    def test_resume_is_silent_at_or_under_the_threshold(self) -> None:
        for tokens in (bkf_plan.HANDOFF_CONTEXT_TOKENS, 1000):
            with self.subTest(tokens=tokens):
                self.transcript(tokens)
                status, output, _ = self.resume()
                self.assertEqual(status, 0)
                self.assertNotIn("next:", output)

    def test_resume_is_silent_without_session_id_or_transcript(self) -> None:
        self.transcript(bkf_plan.HANDOFF_CONTEXT_TOKENS + 1)
        del self.environ["CLAUDE_CODE_SESSION_ID"]
        self.assertNotIn("next:", self.resume()[1])
        self.environ["CLAUDE_CODE_SESSION_ID"] = "unknown-session"
        self.assertNotIn("next:", self.resume()[1])


class HandoffTests(PlanTests):
    def setUp(self) -> None:
        super().setUp()
        self.run_plan("new", "alpha")
        self.run_plan("models", "coordinator: opus high", "--plan", "alpha")

    def approve_here(self) -> Path:
        self.assertEqual(self.run_plan("approve", "alpha", "--here")[0], 0)
        return self.running_plan("alpha")

    def test_handoff_launches_the_models_coordinator_with_handoff(self) -> None:
        self.approve_here()
        status, output, error = self.run_plan("handoff", "alpha")
        self.assertEqual((status, output, error), (0, "", ""))
        arguments, prompt = self.launches[0]
        self.assertEqual(arguments[arguments.index("--model") + 1], "opus")
        self.assertEqual(arguments[arguments.index("--effort") + 1], "high")
        self.assertIn("--handoff", arguments)
        self.assertIn("bkf plan status alpha", prompt)

    def test_handoff_refuses_a_pending_plan_and_writes_nothing(self) -> None:
        status, _, error = self.run_plan("handoff", "alpha")
        self.assertEqual(status, 1)
        self.assertIn("plan alpha is not running: bkf plan approve hands a pending plan off", error)
        self.assertEqual(self.launches, [])

    def test_handoff_refuses_a_stale_plan_and_writes_nothing(self) -> None:
        running = self.approve_here()
        plan_md = running / "plan.md"
        os.utime(plan_md, (1000, 1000))
        unit = self.unit(running, "u1")
        pre = unit / "pre-integration"
        pre.write_text("", encoding="utf-8")
        os.utime(pre, (2000, 2000))
        status, _, error = self.run_plan("handoff", "alpha")
        self.assertEqual(status, 1)
        self.assertIn("plan.md is older than the last change of unit u1: write Resume with bkf plan resume first",
                      error)
        self.assertEqual(self.launches, [])
        self.assertEqual(os.stat(plan_md).st_mtime, 1000)

    def test_handoff_refuses_a_plan_without_coordinator_line_and_writes_nothing(self) -> None:
        running = self.approve_here()
        plan_md = running / "plan.md"
        plan_md.write_text("# Plan: alpha\n\n## Models\n\n_The models the user chose._\n\n## In force\n",
                           encoding="utf-8")
        before = plan_md.read_bytes()
        status, _, error = self.run_plan("handoff", "alpha")
        self.assertEqual(status, 1)
        self.assertIn("plan alpha has no coordinator line in Models: ask the user and record it with bkf plan models",
                      error)
        self.assertEqual(self.launches, [])
        self.assertEqual(plan_md.read_bytes(), before)

    def test_failed_launch_prints_the_handoff_retry(self) -> None:
        self.approve_here()
        self.launch_status = 3
        status, _, error = self.run_plan("handoff", "alpha")
        self.assertEqual(status, 3)
        self.assertEqual(
            error, "bkf plan: the coordinator of plan alpha did not open; "
                   "run bkf plan handoff alpha again to open it\n")


NOW = 1_800_000_000.0


class ProgressTests(PlanTests):
    def setUp(self) -> None:
        super().setUp()
        clock = mock.patch("bkf_plan._now", return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def planned(self, plan: Path, name: str) -> Path:
        (plan / "briefs").mkdir(parents=True, exist_ok=True)
        (plan / "briefs" / f"{name}.md").write_text("## Result\n", encoding="utf-8")
        return plan / "units" / name

    def begun(self, plan: Path, name: str, minutes_ago: int | None = None) -> Path:
        folder = self.unit(plan, name)
        base = folder / "base"
        base.write_text("", encoding="utf-8")
        if minutes_ago is not None:
            os.utime(base, (NOW - minutes_ago * 60 - 30, NOW - minutes_ago * 60 - 30))
        return folder

    def verdict(self, folder: Path, text: str) -> None:
        (folder / "rounds" / "1").mkdir(parents=True, exist_ok=True)
        (folder / "rounds" / "1" / "verdict").write_text(text + "\n", encoding="utf-8")

    def coordinate(self, plan: Path, checkout: Path | None = None) -> None:
        plan.mkdir(parents=True, exist_ok=True)
        (plan / "coordinator").write_text(f"{checkout or self.repo.resolve()}\n", encoding="utf-8")

    def busy_plan(self) -> Path:
        plan = self.running_plan("alpha")
        self.coordinate(plan)
        self.planned(plan, "a-integrated")
        (self.begun(plan, "a-integrated") / "pre-integration").write_text("", encoding="utf-8")
        self.planned(plan, "b-sequential")
        self.verdict(self.begun(plan, "b-sequential"), "pass")
        self.planned(plan, "c-waiting")
        waiting = self.begun(plan, "c-waiting")
        (waiting / "worktree-checkout").write_text("/somewhere\n", encoding="utf-8")
        self.verdict(waiting, "pass")
        self.planned(plan, "d-running")
        self.begun(plan, "d-running", 12)
        self.planned(plan, "e-back")
        self.verdict(self.begun(plan, "e-back", 65), "back")
        self.planned(plan, "f-not-started")
        self.planned(plan, "wave-1")
        wave = self.begun(plan, "wave-1", 5)
        (wave / "units.txt").write_text("c-waiting\n", encoding="utf-8")
        return plan

    def test_full_form_counts_done_and_lists_what_runs_with_its_duration(self) -> None:
        self.busy_plan()
        status, output, error = self.run_plan("progress")
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(output, "alpha: 33% (2 of 6 units)\n"
                                 "running: d-running 12 min, e-back 1 h 05 min\n")

    def test_every_unit_done_prints_one_line(self) -> None:
        plan = self.running_plan("alpha")
        self.coordinate(plan)
        for name in ("u1", "u2"):
            self.planned(plan, name)
            self.verdict(self.begun(plan, name), "pass")
        self.assertEqual(self.run_plan("progress"), (0, "alpha: 100% (2 of 2 units)\n", ""))

    def test_a_unit_begun_in_the_checkout_and_one_in_a_worktree_differ_after_pass(self) -> None:
        plan = self.running_plan("alpha")
        self.coordinate(plan)
        self.planned(plan, "in-checkout")
        self.verdict(self.begun(plan, "in-checkout"), "pass")
        self.planned(plan, "in-worktree")
        folder = self.begun(plan, "in-worktree")
        (folder / "worktree-checkout").write_text("/x\n", encoding="utf-8")
        self.verdict(folder, "pass")
        self.assertEqual(self.run_plan("progress"), (0, "alpha: 50% (1 of 2 units)\n", ""))

    def test_wave_units_are_not_planned_units(self) -> None:
        plan = self.busy_plan()
        (plan / "units" / "wave-1" / "units.txt").unlink()
        status, output, _ = self.run_plan("progress")
        self.assertIn("(2 of 7 units)", output)

    def test_wave_rule_is_shared_with_bkf_unit(self) -> None:
        import bkf_unit
        import unit_wave
        folder = self.unit(self.running_plan("alpha"), "wave-1")
        (folder / "units.txt").write_text("a\n", encoding="utf-8")
        self.assertTrue(unit_wave.is_wave_unit(folder))
        self.assertTrue(bkf_unit._reusable_wave(folder, ["a"]))
        self.assertFalse(unit_wave.is_wave_unit(folder.parent))

    def test_line_is_the_plan_name_and_its_units_done_of_planned(self) -> None:
        self.busy_plan()
        status, output, error = self.run_plan("progress", "--line")
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(output, "alpha 2/6\n")

    def test_line_names_no_unit_and_no_time_while_units_run(self) -> None:
        plan = self.running_plan("alpha")
        self.coordinate(plan)
        self.planned(plan, "u1")
        self.assertEqual(self.run_plan("progress", "--line"), (0, "alpha 0/1\n", ""))
        self.begun(plan, "u1", 3)
        self.assertEqual(self.run_plan("progress", "--line"), (0, "alpha 0/1\n", ""))

    def test_line_is_at_most_sixty_characters_and_keeps_the_count(self) -> None:
        plan = self.running_plan("a-plan-name-that-goes-on-and-on-well-past-the-sixty-characters")
        self.coordinate(plan)
        self.planned(plan, "u1")
        _, output, _ = self.run_plan("progress", "--line")
        self.assertEqual(len(output.rstrip("\n")), 60)
        self.assertEqual(output, "a-plan-name-that-goes-on-and-on-well-past-the-sixty-cha… 0/1\n")

    def test_checkout_match_takes_the_newest_of_this_checkouts_plans(self) -> None:
        old = self.running_plan("old")
        new = self.pending_plan("new")
        elsewhere = self.running_plan("elsewhere")
        self.coordinate(old)
        self.coordinate(new)
        self.coordinate(elsewhere, self.plain)
        for plan, when in ((old, 1000), (new, 2000), (elsewhere, 3000)):
            (plan / "plan.md").write_text("# Plan\n", encoding="utf-8")
            os.utime(plan / "plan.md", (when, when))
        self.assertEqual(self.run_plan("progress")[1], "new: 0% (0 of 0 units)\n")
        self.verdict(self.begun(old, "u"), "pass")
        os.utime(old / "units" / "u" / "rounds" / "1" / "verdict", (4000, 4000))
        self.assertEqual(self.run_plan("progress")[1], "old: 0% (0 of 0 units)\n")

    def test_a_name_overrides_the_checkout_match(self) -> None:
        self.coordinate(self.running_plan("mine"))
        self.coordinate(self.running_plan("theirs"), self.plain)
        self.assertEqual(self.run_plan("progress", "theirs")[1], "theirs: 0% (0 of 0 units)\n")

    def test_full_form_without_a_coordinated_plan_fails(self) -> None:
        plan = self.running_plan("alpha")
        plan.mkdir(parents=True)
        status, output, error = self.run_plan("progress")
        self.assertEqual((status, output), (1, ""))
        self.assertEqual(error, f"bkf plan: no plan is coordinated from {self.repo.resolve()}; name one\n")

    def test_line_prints_nothing_and_succeeds_outside_a_plan(self) -> None:
        self.assertEqual(self.run_plan("progress", "--line"), (0, "", ""))
        self.assertEqual(self.run_plan("progress", "--line", cwd=self.plain), (0, "", ""))
        self.assertEqual(self.run_plan("progress", "nope", "--line"), (0, "", ""))

    def test_line_prints_nothing_and_succeeds_on_a_broken_folder(self) -> None:
        plan = self.busy_plan()
        briefs = plan / "briefs"
        briefs.chmod(0)
        try:
            self.assertEqual(self.run_plan("progress", "--line"), (0, "", ""))
            status, output, error = self.run_plan("progress")
            self.assertEqual((status, output), (1, ""))
        finally:
            briefs.chmod(0o755)
        self.assertEqual(self.run_plan("progress", "--line")[0], 0)

    def test_line_prints_nothing_and_succeeds_when_a_unit_cannot_be_read(self) -> None:
        self.busy_plan()
        with mock.patch("bkf_plan.unit_report", side_effect=ValueError("broken")):
            self.assertEqual(self.run_plan("progress", "--line"), (0, "", ""))

    def test_line_does_not_run_git_or_any_subprocess(self) -> None:
        self.busy_plan()
        with mock.patch("subprocess.run", side_effect=AssertionError("subprocess")), \
                mock.patch("subprocess.Popen", side_effect=AssertionError("subprocess")):
            status, output, _ = self.run_plan("progress", "--line")
        self.assertEqual(output, "alpha 2/6\n")

    def test_new_and_approve_write_the_coordinator_checkout(self) -> None:
        self.run_plan("new", "alpha")
        self.assertEqual((self.pending_plan("alpha") / "coordinator").read_text(), f"{self.repo.resolve()}\n")
        linked = self.plain / "linked"
        git(self.repo, "worktree", "add", "-q", "-b", "side", str(linked))
        self.run_plan("approve", "alpha", "--model", "m", cwd=linked)
        self.assertEqual((self.running_plan("alpha") / "coordinator").read_text(), f"{linked.resolve()}\n")

    def test_help_says_it_is_the_users_view_and_status_help_says_done_units_are_counted(self) -> None:
        _, output, _ = self.run_plan("progress", "--help")
        self.assertIn("user's view", " ".join(output.split()))
        _, output, _ = self.run_plan("status", "--help")
        self.assertIn("Report a plan: the state of each unit not done, read from the unit folders, the number of "
                      "done units, which are counted and not listed, and the Resume section of plan.md. It never "
                      "runs git or a gate.", " ".join(output.split()))

    def test_status_lists_the_units_not_done_and_counts_the_done_ones(self) -> None:
        plan = self.busy_plan()
        (plan / "plan.md").write_text("# Plan: alpha\n\n## Resume\n\nNext.\n", encoding="utf-8")
        os.utime(plan / "plan.md", (NOW, NOW))
        _, output, _ = self.run_plan("status", "alpha")
        self.assertEqual(output, f"""plan alpha (running) {plan.resolve()}
  c-waiting: round 1, verdict pass, no receipt, worktree live
  d-running: no round, no receipt
  e-back: round 1, verdict back, no receipt
  wave-1: no round, no receipt
  done: 2 units (bkf plan status --json lists every unit)

Resume:
Next.
""")

    def test_status_counts_a_done_wave_unit_and_json_lists_every_unit(self) -> None:
        plan = self.busy_plan()
        self.verdict(plan / "units" / "wave-1", "pass")
        _, output, _ = self.run_plan("status", "alpha")
        self.assertNotIn("wave-1:", output)
        self.assertIn("  done: 3 units (bkf plan status --json lists every unit)\n", output)
        _, output, _ = self.run_plan("status", "alpha", "--json")
        self.assertEqual([unit["name"] for unit in json.loads(output)["units"]],
                         ["a-integrated", "b-sequential", "c-waiting", "d-running", "e-back", "wave-1"])

    def test_status_with_nothing_done_prints_no_count(self) -> None:
        plan = self.running_plan("alpha")
        self.begun(plan, "u1")
        _, output, _ = self.run_plan("status", "alpha")
        self.assertEqual(output, f"plan alpha (running) {plan.resolve()}\n  u1: no round, no receipt\nno plan.md\n")


class CheckoutLayoutTests(PlanTests):
    def test_layout_without_git_matches_what_git_reports(self) -> None:
        import bkf_store
        linked = self.plain / "linked"
        git(self.repo, "worktree", "add", "-q", "-b", "side", str(linked))
        (self.repo / "sub" / "deeper").mkdir(parents=True)
        for path in (self.repo, self.repo / "sub" / "deeper", linked):
            with self.subTest(path=path):
                self.assertEqual(bkf_store.checkout_layout(path),
                                 (bkf_store.checkout_root(path), bkf_store.git_repo(path)))
        self.assertIsNone(bkf_store.checkout_layout(self.plain))
