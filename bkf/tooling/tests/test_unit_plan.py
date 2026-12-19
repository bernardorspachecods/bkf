import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CLI = Path(__file__).resolve().parents[1] / "bkf_cli.py"

_FAKE_CODEX = '''#!/usr/bin/env python3
import json, os, pathlib, sys

args = sys.argv[1:]
output = pathlib.Path(args[args.index("-o") + 1])
sys.stdin.read()
output.write_text("done\\n", encoding="utf-8")
tmpdir = pathlib.Path(os.environ["TMPDIR"])
pathlib.Path(os.environ["BKF_TEST_TMPDIR_RECORD"]).write_text(
    str(tmpdir) + "\\n" + str(tmpdir.is_dir()), encoding="utf-8")
print(json.dumps({"type": "thread.started", "thread_id": "thread-1"}))
print('{"type":"turn.completed","usage":{"input_tokens":1}}')
'''



class PlanUnitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        for command in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
            subprocess.run(["git", "-C", str(self.repo)] + command, check=True)
        (self.repo / "seed.txt").write_text("seed\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-qm", "init"], check=True)
        self.out = root / "units"
        self.state = root / "state"
        self.state.mkdir()
        bin_dir = root / "bin"
        bin_dir.mkdir()
        codex = bin_dir / "codex"
        codex.write_text(_FAKE_CODEX, encoding="utf-8")
        codex.chmod(0o755)
        self.env = os.environ.copy()
        self.env.update({
            "PATH": str(bin_dir) + os.pathsep + self.env["PATH"],
            "BKF_TEST_TMPDIR_RECORD": str(root / "observed-tmpdir"),
        })
        self.brief = root / "unit.md"

    def write_brief(self, gate=None):
        text = "## Result\nChange seed.\n"
        if gate:
            text += "\n```gate\n{0}\n```\n".format(gate)
        self.brief.write_text(text, encoding="utf-8")

    def plan_unit(self, *args, cwd=None):
        return subprocess.run(
            [sys.executable, str(CLI), "unit"] + list(args),
            cwd=cwd or self.repo, env=self.env, capture_output=True, text=True
        )

    def git(self, *args, cwd=None):
        return subprocess.check_output(["git", *args], cwd=cwd or self.repo).decode("utf-8")

    def unit_command(self, command, *extra, cwd=None):
        return self.plan_unit(command, str(self.brief), "--dir", str(self.out), *extra, cwd=cwd)

    def worktree(self, *extra, unit=None):
        options = ("--unit", unit) if unit else ()
        result = self.unit_command("worktree", *options, *extra)
        tree = (self.out / (unit or "unit") / "worktree").resolve()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("worktree: {0}".format(tree), result.stdout.splitlines())
        return tree

    def begin(self, *extra):
        result = self.plan_unit("begin", str(self.brief), "--dir", str(self.out), *extra)
        self.assertEqual(result.returncode, 0, result.stderr)

    def check(self, *extra, unit=None):
        args = ["check", str(self.brief), "--dir", str(self.out)]
        if unit:
            args.extend(["--unit", unit])
        return self.plan_unit(*(args + list(extra)))

    def implement(self, text="changed\n"):
        (self.repo / "seed.txt").write_text(text, encoding="utf-8")

    def gate(self, *extra, unit=None):
        args = ["gate", str(self.brief), "--dir", str(self.out)]
        if unit:
            args.extend(["--unit", unit])
        return self.plan_unit(*(args + list(extra)))

    def counted_gate(self, check="grep -q changed seed.txt", log="gate-runs.log"):
        return 'echo run >> "{0}"; {1}'.format(self.state / log, check)

    def runs(self, log="gate-runs.log"):
        path = self.state / log
        return len(path.read_text(encoding="utf-8").splitlines()) if path.is_file() else 0

    def receipt(self):
        return self.out / "unit" / "receipt" / "receipt.json"

    def next_line(self, text):
        return "next: " + text.format(brief=self.brief.resolve())

    def test_a_failing_gate_sends_the_unit_back(self):
        self.write_brief(gate="grep -q never-there seed.txt")
        self.begin()
        self.implement()
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("VERDICT: back", result.stdout)
        self.assertEqual(result.stdout.splitlines()[-1], self.next_line(
            "fix what problems.md says, or send it back to the implementer, then check again"))
        problems = (self.out / "unit" / "rounds" / "1" / "problems.md").read_text()
        self.assertIn("The gate failed: 1 of 1", problems)

    def test_check_runs_the_gate_and_writes_the_diff(self):
        self.write_brief(gate="true")
        self.begin()
        self.implement()
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("VERDICT", result.stdout)
        self.assertEqual(result.stdout.splitlines()[-1], self.next_line(
            "review the patch under the review guide, then bkf unit verdict {brief} pass|back|escalate"))
        self.assertTrue((self.out / "unit" / "rounds" / "1" / "diff.patch").is_file())

    def test_begin_does_not_overwrite_a_unit_unless_restarted(self):
        self.write_brief()
        self.begin()
        again = self.plan_unit("begin", str(self.brief), "--dir", str(self.out))
        self.assertEqual(again.returncode, 3)
        self.assertIn("already begun", again.stderr)
        restarted = self.plan_unit("begin", str(self.brief), "--dir", str(self.out), "--restart")
        self.assertEqual(restarted.returncode, 0, restarted.stderr)

    def test_errors_exit_three(self):
        self.write_brief()
        no_begin = self.check()
        self.assertEqual(no_begin.returncode, 3)
        self.assertIn("run begin first", no_begin.stderr)
        self.assertNotIn("next:", no_begin.stdout)

    def test_green_receipt_makes_check_skip_the_gate(self):
        self.write_brief(gate=self.counted_gate())
        self.begin()
        self.implement()
        receipt = self.gate()
        self.assertEqual(
            (receipt.returncode, receipt.stdout.splitlines()),
            (0, ["receipt: pass (1 command(s))",
                 self.next_line("hand back; then bkf unit check {brief}")]),
            receipt.stderr,
        )
        self.assertEqual(self.runs(), 1)
        data = json.loads(self.receipt().read_text(encoding="utf-8"))
        self.assertEqual((data["commands"], data["red"]), ([self.counted_gate()], 0))
        self.assertRegex(data["tree"], r"^[0-9a-f]+$")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("gate: pass (receipt, 1 command(s))", result.stdout)
        self.assertNotIn("VERDICT", result.stdout)
        self.assertEqual(self.runs(), 1)

    def test_edit_after_gate_makes_check_run_the_gate_again(self):
        self.write_brief(gate=self.counted_gate())
        self.begin()
        self.implement()
        self.assertEqual(self.gate().returncode, 0)
        self.implement("changed again\n")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("gate: pass (1 command(s))", result.stdout)
        self.assertEqual(self.runs(), 2)

    def test_changed_gate_command_in_the_brief_makes_check_run_the_gate_again(self):
        self.write_brief(gate=self.counted_gate())
        self.begin()
        self.implement()
        self.assertEqual(self.gate().returncode, 0)
        self.write_brief(gate=self.counted_gate(log="other.log"))
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("gate: pass (1 command(s))", result.stdout)
        self.assertEqual((self.runs(), self.runs("other.log")), (1, 1))

    def test_red_receipt_never_makes_check_skip_the_gate(self):
        self.write_brief(gate=self.counted_gate(check="grep -q never-there seed.txt"))
        self.begin()
        self.implement()
        receipt = self.gate()
        self.assertEqual(
            (receipt.returncode, receipt.stdout.splitlines()),
            (1, ["receipt: FAIL (1 of 1)",
                 self.next_line("fix the code, not the gate, then run bkf unit gate {brief} again")]),
            receipt.stderr,
        )
        self.assertEqual(json.loads(self.receipt().read_text(encoding="utf-8"))["red"], 1)
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("VERDICT: back", result.stdout)
        self.assertEqual(self.runs(), 2)

    def test_tree_changed_during_the_gate_is_reported_as_such(self):
        self.write_brief(gate="echo made > during-gate.txt")
        self.begin()
        self.implement()
        receipt = self.gate()
        self.assertEqual(receipt.returncode, 1, receipt.stderr)
        self.assertIn("receipt: FAIL (The checkout changed while the gate ran", receipt.stdout)
        self.assertIn("stop editing the checkout", receipt.stdout)

    def test_failing_gate_in_check_deletes_an_old_receipt(self):
        self.write_brief(gate=self.counted_gate())
        self.begin()
        self.implement()
        self.assertEqual(self.gate().returncode, 0)
        self.implement("other\n")
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertFalse(self.receipt().exists())

    def test_gate_needs_begin_first(self):
        self.write_brief(gate="true")
        result = self.gate()
        self.assertEqual(result.returncode, 3)
        self.assertIn("run begin first", result.stderr)

    def test_unreadable_receipt_is_ignored_and_the_gate_runs(self):
        self.write_brief(gate=self.counted_gate())
        self.begin()
        self.implement()
        self.assertEqual(self.gate().returncode, 0)
        self.receipt().write_text("{not json", encoding="utf-8")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("gate: pass (1 command(s))", result.stdout)
        self.assertEqual(self.runs(), 2)

    def test_gate_without_gate_commands_writes_no_receipt(self):
        self.write_brief()
        self.begin()
        self.implement()
        result = self.gate()
        self.assertEqual(
            (result.returncode, result.stdout.splitlines()),
            (0, ["receipt: none (no gate commands)",
                 self.next_line("hand back; then bkf unit check {brief}")]),
            result.stderr,
        )
        self.assertFalse(self.receipt().exists())

    def test_worktree_base_includes_uncommitted_and_untracked_files(self):
        self.write_brief()
        self.implement("working seed\n")
        (self.repo / "untracked.txt").write_text("untracked\n")
        (self.repo / ".gitignore").write_text("ignored.txt\n")
        (self.repo / "ignored.txt").write_text("ignored\n")

        tree = self.worktree()
        self.assertEqual(self.git("branch", "--show-current", cwd=tree), "")
        self.assertEqual((tree / "seed.txt").read_text(), "working seed\n")
        self.assertEqual((tree / "untracked.txt").read_text(), "untracked\n")
        self.assertFalse((tree / "ignored.txt").exists())
        base = (tree.parent / "base").read_text().strip()
        self.assertEqual(self.git("rev-parse", "HEAD^{tree}", cwd=tree).strip(), base)
        self.assertEqual(self.git("show", base + ":seed.txt"), "working seed\n")

    def test_worktree_runs_the_committed_setup(self):
        self.write_brief()
        config = self.repo / "bkf.json"
        config.write_text(json.dumps({"worktree": {
            "copy": ["local.txt"],
            "prepare": ["test -f local.txt && echo prepared > prepared.txt"],
        }}))
        (self.repo / ".gitignore").write_text("local.txt\nprepared.txt\n")
        self.git("add", "bkf.json", ".gitignore")
        self.git("commit", "-qm", "declare setup")
        config.write_text('{}')
        (self.repo / "local.txt").write_text("local\n")

        tree = self.worktree()
        self.assertEqual((tree / "local.txt").read_text(), "local\n")
        self.assertEqual((tree / "prepared.txt").read_text(), "prepared\n")
        self.assertEqual((tree / "bkf.json").read_text(), '{}')

    def test_gate_and_check_use_the_worktree_from_outside_the_repo(self):
        self.write_brief(gate=self.counted_gate("grep -q unit-change seed.txt"))
        tree = self.worktree()
        self.implement("main change\n")
        (tree / "seed.txt").write_text("unit-change\n")
        gate = self.unit_command("gate", cwd=self.state)
        self.assertEqual(gate.returncode, 0, gate.stderr)
        checked = self.unit_command("check", cwd=self.state)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertIn("gate: pass (receipt, 1 command(s))", checked.stdout)
        self.assertEqual(self.runs(), 1)
        patch = (tree.parent / "rounds" / "1" / "diff.patch").read_text()
        self.assertIn("+unit-change", patch)
        self.assertNotIn("main change", patch)

    def test_discard_removes_a_dirty_worktree_and_keeps_evidence(self):
        self.write_brief()
        tree = self.worktree()
        (tree / "seed.txt").write_text("unit edit\n")
        checked = self.unit_command("check")
        self.assertEqual(checked.returncode, 0, checked.stderr)
        base = (tree.parent / "base").read_bytes()

        result = self.unit_command("discard", cwd=self.state)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["discarded: unit", "next: update the plan with bkf plan resume"])
        self.assertFalse(tree.exists())
        self.assertNotIn("worktree " + str(tree), self.git("worktree", "list", "--porcelain"))
        self.assertEqual((tree.parent / "base").read_bytes(), base)
        self.assertIn("+unit edit", (tree.parent / "rounds" / "1" / "diff.patch").read_text())

    def test_worktree_restart_replaces_the_worktree_and_evidence(self):
        self.write_brief()
        tree = self.worktree()
        (tree / "old edit.txt").write_text("discard me\n")
        old_evidence = tree.parent / "status.log"
        old_evidence.touch()
        refused = self.unit_command("worktree")
        self.assertEqual(refused.returncode, 3)
        self.assertTrue((tree / "old edit.txt").is_file())

        self.implement("fresh main state\n")
        self.assertEqual(self.worktree("--restart"), tree)
        self.assertFalse(old_evidence.exists())
        self.assertFalse((tree / "old edit.txt").exists())
        self.assertEqual((tree / "seed.txt").read_text(), "fresh main state\n")
        self.assertEqual(self.git("worktree", "list", "--porcelain").count("worktree " + str(tree) + "\n"), 1)

    def test_dir_defaults_to_the_units_folder_beside_briefs_for_a_relative_brief(self):
        brief = self.repo / "plan" / "briefs" / "unit.md"
        brief.parent.mkdir(parents=True)
        brief.write_text("## Result\nChange seed.\n", encoding="utf-8")
        result = self.plan_unit("begin", "plan/briefs/unit.md")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.repo / "plan" / "units" / "unit" / "base").is_file())

    def test_begin_and_worktree_name_the_next_step_with_the_resolved_brief_path(self):
        brief = self.repo / "plan" / "briefs" / "unit.md"
        brief.parent.mkdir(parents=True)
        brief.write_text("## Result\nChange seed.\n", encoding="utf-8")
        begun = self.plan_unit("begin", "plan/briefs/unit.md")
        self.assertEqual(begun.returncode, 0, begun.stderr)
        self.assertEqual(begun.stdout.splitlines()[-1], "next: implement the unit; a Claude implementer's last step "
                                                        "is bkf unit gate {0}".format(brief.resolve()))
        made = self.plan_unit("worktree", "plan/briefs/unit.md", "--unit", "wt")
        self.assertEqual(made.returncode, 0, made.stderr)
        tree = (self.repo / "plan" / "units" / "wt" / "worktree").resolve()
        self.assertEqual(made.stdout.splitlines(), [
            "worktree: {0}".format(tree),
            "next: launch the implementer in {0}; a Claude implementer's last step is bkf unit gate {1}".format(
                tree, brief.resolve()),
        ])

    def test_dir_is_required_outside_a_briefs_folder(self):
        self.write_brief()
        result = self.plan_unit("begin", str(self.brief))
        self.assertEqual(result.returncode, 3)
        self.assertIn("give --dir", result.stderr)

    def test_verdict_records_the_decision_note_and_status_line(self):
        self.write_brief(gate="true")
        self.begin()
        self.implement()
        self.assertEqual(self.check().returncode, 0)
        result = self.plan_unit("verdict", str(self.brief), "--dir", str(self.out), "pass", "--note", "looks right")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "unit unit · round 1 · verdict: pass",
            self.next_line("start the next unit; when every unit of a wave passed, bkf unit wave <its briefs>"),
        ])
        round_dir = self.out / "unit" / "rounds" / "1"
        self.assertEqual((round_dir / "verdict").read_text(encoding="utf-8"), "pass\n")
        self.assertEqual((round_dir / "problems.md").read_text(encoding="utf-8"), "looks right\n")
        status = (self.out / "unit" / "status.log").read_text(encoding="utf-8").splitlines()
        self.assertTrue(status[-1].endswith("\tround 1: verdict pass (coordinator)"), status)

    def test_verdict_needs_a_begun_unit_and_a_round(self):
        self.write_brief()
        result = self.plan_unit("verdict", str(self.brief), "--dir", str(self.out), "back")
        self.assertEqual(result.returncode, 3)
        self.assertIn("run begin first", result.stderr)
        self.begin()
        result = self.plan_unit("verdict", str(self.brief), "--dir", str(self.out), "back")
        self.assertEqual(result.returncode, 3)
        self.assertIn("run check first", result.stderr)
        self.assertFalse((self.out / "unit" / "rounds").exists())

    def test_verdict_refuses_over_an_existing_verdict_and_writes_nothing(self):
        self.write_brief(gate="grep -q never-there seed.txt")
        self.begin()
        self.implement()
        self.assertEqual(self.check().returncode, 1)
        status = self.out / "unit" / "status.log"
        round_dir = self.out / "unit" / "rounds" / "1"
        before = (status.read_text(encoding="utf-8"), (round_dir / "problems.md").read_text(encoding="utf-8"))
        result = self.plan_unit("verdict", str(self.brief), "--dir", str(self.out), "pass", "--note", "late")
        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertIn("already has a verdict", result.stderr)
        self.assertEqual((round_dir / "verdict").read_text(encoding="utf-8"), "back\n")
        after = (status.read_text(encoding="utf-8"), (round_dir / "problems.md").read_text(encoding="utf-8"))
        self.assertEqual(after, before)

    def test_verdict_takes_the_latest_round_by_number(self):
        self.write_brief()
        self.begin()
        for number in (1, 9, 10):
            (self.out / "unit" / "rounds" / str(number)).mkdir(parents=True)
        result = self.plan_unit("verdict", str(self.brief), "--dir", str(self.out), "escalate")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("round 10", result.stdout)
        self.assertEqual((self.out / "unit" / "rounds" / "10" / "verdict").read_text(encoding="utf-8"), "escalate\n")
        self.assertFalse((self.out / "unit" / "rounds" / "9" / "verdict").exists())

    def test_prog_names_the_parser_and_the_error_prefix(self):
        import contextlib
        import io
        import bkf_unit

        helped = io.StringIO()
        with contextlib.redirect_stdout(helped), self.assertRaises(SystemExit):
            bkf_unit.main(["verdict", "--help"], prog="x")
        self.assertIn("usage: x verdict", helped.getvalue())

        self.write_brief()
        failed = io.StringIO()
        with contextlib.redirect_stderr(failed):
            code = bkf_unit.main(["begin", str(self.brief)], prog="x")
        self.assertEqual(code, 3)
        self.assertTrue(failed.getvalue().startswith("x: give --dir"), failed.getvalue())

    def test_launch_subcommand_runs_codex_without_bkf_tooling_on_pythonpath(self):
        helped = self.plan_unit("--help")
        self.assertEqual(helped.returncode, 0, helped.stderr)
        self.assertIn("launch", helped.stdout)

        self.write_brief()
        self.begin()
        result = self.plan_unit("launch", "codex", str(self.brief), "--dir", str(self.out))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], self.next_line("bkf unit check {brief}"))
        launch_dir = self.out / "unit" / "launches" / "1"
        self.assertTrue((launch_dir / "brief.md").is_file())
        self.assertEqual((launch_dir / "exit").read_text(encoding="utf-8"), "0\n")
        self.assertTrue((launch_dir / "events.jsonl").is_file())
        self.assertTrue((launch_dir / "last-message.md").is_file())
        self.assertTrue((launch_dir / "diffstat.txt").is_file())
        observed, existed = (self.out.parent / "observed-tmpdir").read_text(encoding="utf-8").splitlines()
        observed_tmpdir = Path(observed)
        self.assertTrue(observed_tmpdir.name.startswith("bkf-unit-tmp-"))
        self.assertEqual(existed, "True")
        self.assertFalse(observed_tmpdir.exists())
        (self.out.parent / "observed-tmpdir").unlink()
        second = self.plan_unit("launch", "codex", str(self.brief), "--dir", str(self.out))
        self.assertEqual(second.returncode, 0, second.stderr)
        second_tmpdir = Path((self.out.parent / "observed-tmpdir").read_text(encoding="utf-8").splitlines()[0])
        self.assertNotEqual(observed_tmpdir, second_tmpdir)
        self.assertFalse(second_tmpdir.exists())


if __name__ == "__main__":
    unittest.main()
