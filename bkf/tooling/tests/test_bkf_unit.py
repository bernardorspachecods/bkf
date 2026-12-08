from __future__ import annotations

import json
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


_FAKE_AGY = """#!/usr/bin/env python3
import json, os, pathlib, subprocess, sys

args = sys.argv[1:]
state = pathlib.Path(os.environ["FAKE_STATE"])
count = len(list(state.glob("agy-args-*.json"))) + 1
(state / f"agy-args-{count}.json").write_text(json.dumps(args), encoding="utf-8")
(state / f"agy-env-{count}.json").write_text(json.dumps({
    "BKF_DELEGATED": os.environ.get("BKF_DELEGATED"),
    "TMUX": os.environ.get("TMUX"),
    "TMUX_PANE": os.environ.get("TMUX_PANE"),
    "CWD": os.getcwd(),
}), encoding="utf-8")
if os.environ.get("FAKE_CREATE_FILE"):
    pathlib.Path(os.environ["FAKE_CREATE_FILE"]).write_text("created\\n", encoding="utf-8")
if os.environ.get("FAKE_CALL_PONTE_GATE"):
    res = subprocess.run([".plan-porteiro/ponte", "gate"], capture_output=True, text=True, check=False)
    (state / f"ponte-gate-{count}.json").write_text(json.dumps({
        "returncode": res.returncode,
        "stdout": res.stdout,
        "stderr": res.stderr,
    }), encoding="utf-8")
if os.environ.get("FAKE_BARRIER"):
    import time
    barrier = pathlib.Path(os.environ["FAKE_BARRIER"])
    barrier.mkdir(exist_ok=True)
    (barrier / pathlib.Path.cwd().parent.name).write_text("", encoding="utf-8")
    for _ in range(100):
        if len(list(barrier.iterdir())) >= int(os.environ["FAKE_BARRIER_COUNT"]):
            break
        time.sleep(0.1)
    else:
        sys.exit(9)
print(json.dumps({"event": "step", "data": "working"}))
print(json.dumps({"event": "result", "result": {"status": "ERROR", "response": "ignored"}}))
print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "agy done\\n"}}))
sys.exit(int(os.environ.get("FAKE_EXIT_CODE", "0")))
"""

_FAKE_CODEX = """#!/usr/bin/env python3
import json, os, pathlib, sys

args = sys.argv[1:]
state = pathlib.Path(os.environ["FAKE_STATE"])
count = len(list(state.glob("codex-args-*.json"))) + 1
(state / f"codex-args-{count}.json").write_text(json.dumps(args), encoding="utf-8")
(state / f"codex-stdin-{count}.md").write_text(sys.stdin.read(), encoding="utf-8")
out_path = pathlib.Path(args[args.index("-o") + 1])
out_path.write_text("codex done\\n", encoding="utf-8")
print(json.dumps({"type": "thread.started", "thread_id": "t-1"}))
sys.exit(int(os.environ.get("FAKE_EXIT_CODE", "0")))
"""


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
        self.state = root / "state"
        self.state.mkdir()
        self.bin_dir = root / "bin"
        self.bin_dir.mkdir()
        self.env = os.environ.copy()
        self.env["FAKE_STATE"] = str(self.state)

    def install_fake(self, name: str, script: str) -> None:
        path = self.bin_dir / name
        path.write_text(script, encoding="utf-8")
        path.chmod(0o755)
        self.env["PATH"] = str(self.bin_dir) + os.pathsep + os.environ["PATH"]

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

    def test_help_names_bkf_unit_and_lists_verdict_and_launch(self) -> None:
        result = subprocess.run(
            [sys.executable, str(CLI), "unit", "--help"], cwd=self.repo, capture_output=True, text=True,
            env=self.env, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("usage: bkf unit", result.stdout)
        self.assertIn("verdict", result.stdout)
        self.assertIn("launch", result.stdout)

    def test_error_line_starts_with_bkf_unit(self) -> None:
        self.write_brief("test -f seed.txt")
        result = self.run_bkf_unit("gate")
        self.assertEqual(result.returncode, 3)
        self.assertTrue(result.stderr.startswith("bkf unit: "), result.stderr)

    def test_launch_refuses_unbegun_unit_and_missing_agent(self) -> None:
        self.write_brief("test -f seed.txt")
        result = self.run_bkf_unit("launch", "agy")
        self.assertEqual(result.returncode, 3)
        self.assertIn("run begin first", result.stderr)

        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)
        only_git = self.bin_dir.parent / "only_git"
        only_git.mkdir()
        (only_git / "git").symlink_to(shutil.which("git"))
        self.env["PATH"] = str(only_git)
        result = self.run_bkf_unit("launch", "agy")
        self.assertEqual(result.returncode, 3)
        self.assertIn("agy not found", result.stderr)

    def test_launch_agy_in_place_and_worktree_with_dash_prompt(self) -> None:
        self.install_fake("agy", _FAKE_AGY)
        self.brief.write_text("- leading dash brief\n", encoding="utf-8")
        self.env["TMUX"] = "/tmp/tmux-1000/default,1,0"
        self.env["TMUX_PANE"] = "%1"
        self.env["FAKE_CREATE_FILE"] = "new_file.txt"

        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)
        result = self.run_bkf_unit("launch", "agy")
        self.assertEqual(result.returncode, 0, result.stderr)

        launch_dir = self.out / "unit" / "launches" / "1"
        self.assertIn(f"launch: {launch_dir.resolve()}", result.stdout)
        self.assertIn("exit: 0", result.stdout)
        self.assertEqual((launch_dir / "exit").read_text(encoding="utf-8"), "0\n")
        self.assertEqual((launch_dir / "last-message.md").read_text(encoding="utf-8"), "agy done\n")
        self.assertTrue((launch_dir / "events.jsonl").is_file())
        self.assertIn("new_file.txt", (launch_dir / "diffstat.txt").read_text(encoding="utf-8"))

        args = json.loads((self.state / "agy-args-1.json").read_text(encoding="utf-8"))
        self.assertIn("gemini-4-hydrogen-medium", args)
        self.assertIn("medium", args)
        print_arg = [a for a in args if a.startswith("--print=")][0]
        self.assertTrue(print_arg.startswith("--print=- leading dash brief"))

        env_seen = json.loads((self.state / "agy-env-1.json").read_text(encoding="utf-8"))
        self.assertEqual(env_seen["BKF_DELEGATED"], "1")
        self.assertIsNone(env_seen["TMUX"])
        self.assertIsNone(env_seen["TMUX_PANE"])
        self.assertEqual(Path(env_seen["CWD"]).resolve(), self.repo.resolve())

        shutil.rmtree(self.out)
        self.assertEqual(self.run_bkf_unit("worktree").returncode, 0)
        result = self.run_bkf_unit("launch", "agy")
        self.assertEqual(result.returncode, 0, result.stderr)
        env_wt = json.loads((self.state / "agy-env-2.json").read_text(encoding="utf-8"))
        self.assertEqual(Path(env_wt["CWD"]).resolve(), (self.out / "unit" / "worktree").resolve())

    def run_wave(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), "unit", *arguments, "--dir", str(self.out)],
            cwd=self.repo, capture_output=True, text=True, env=self.env, check=False,
        )

    def test_launch_runs_a_wave_in_parallel_and_ends_when_all_have(self) -> None:
        self.install_fake("agy", _FAKE_AGY)
        second = self.brief.with_name("other.md")
        for brief in (self.brief, second):
            brief.write_text("## Result\nDo work.\n", encoding="utf-8")
            self.assertEqual(self.run_wave("worktree", str(brief)).returncode, 0)
        self.env["FAKE_BARRIER"] = str(self.state / "barrier")
        self.env["FAKE_BARRIER_COUNT"] = "2"

        result = self.run_wave("launch", "agy", str(self.brief), str(second))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for unit in ("unit", "other"):
            launch_dir = (self.out / unit / "launches" / "1").resolve()
            self.assertIn(f"{unit}: exit 0, launch {launch_dir}", result.stdout)
            self.assertEqual((launch_dir / "exit").read_text(encoding="utf-8"), "0\n")

        del self.env["FAKE_BARRIER"]
        self.env["FAKE_EXIT_CODE"] = "7"
        result = self.run_wave("launch", "agy", str(self.brief), str(second))
        self.assertEqual(result.returncode, 1)
        self.assertIn("unit: exit 7", result.stdout)
        self.assertIn("other: exit 7", result.stdout)

    def test_wave_launch_refuses_unit_name_and_a_shared_checkout(self) -> None:
        second = self.brief.with_name("other.md")
        for brief in (self.brief, second):
            brief.write_text("## Result\nDo work.\n", encoding="utf-8")
            self.assertEqual(self.run_wave("begin", str(brief)).returncode, 0)
        result = self.run_wave("launch", "agy", str(self.brief), str(second), "--unit", "x")
        self.assertEqual(result.returncode, 3)
        self.assertIn("--unit names one unit", result.stderr)
        result = self.run_wave("launch", "agy", str(self.brief), str(second))
        self.assertEqual(result.returncode, 3)
        self.assertIn("need their own worktrees", result.stderr)

    def test_launch_codex_defaults_and_nonzero_exit(self) -> None:
        self.install_fake("codex", _FAKE_CODEX)
        self.brief.write_text("## Result\nDo work.\n", encoding="utf-8")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)

        self.env["FAKE_EXIT_CODE"] = "7"
        result = self.run_bkf_unit("launch", "codex")
        self.assertEqual(result.returncode, 7)

        launch_dir = self.out / "unit" / "launches" / "1"
        self.assertEqual((launch_dir / "exit").read_text(encoding="utf-8"), "7\n")
        self.assertEqual((launch_dir / "last-message.md").read_text(encoding="utf-8"), "codex done\n")
        args = json.loads((self.state / "codex-args-1.json").read_text(encoding="utf-8"))
        self.assertEqual(args[args.index("-m") + 1], "gpt-6-luna")
        self.assertIn('model_reasoning_effort="high"', args)
        stdin_text = (self.state / "codex-stdin-1.md").read_text(encoding="utf-8")
        self.assertEqual(stdin_text, (launch_dir / "brief.md").read_text(encoding="utf-8"))

    def test_launch_gate_receipt_and_retry_ignores_problems_gate_block(self) -> None:
        self.install_fake("agy", _FAKE_AGY)
        self.write_brief("test -f created.txt")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)

        self.env["FAKE_CREATE_FILE"] = "created.txt"
        self.env["FAKE_CALL_PONTE_GATE"] = "1"
        result = self.run_bkf_unit("launch", "agy")
        self.assertEqual(result.returncode, 0, result.stderr)

        launch1 = self.out / "unit" / "launches" / "1"
        self.assertIn("## Gate receipt", (launch1 / "brief.md").read_text(encoding="utf-8"))
        ponte_res = json.loads((self.state / "ponte-gate-1.json").read_text(encoding="utf-8"))
        self.assertEqual(ponte_res["returncode"], 0, ponte_res)
        self.assertTrue((self.out / "unit" / "receipt" / "receipt.json").is_file())

        check_res = self.run_bkf_unit("check", "--gate-only")
        self.assertEqual(check_res.returncode, 0, check_res.stderr)
        self.assertIn("pass (receipt,", check_res.stdout)

        verdict_res = subprocess.run(
            [
                sys.executable,
                str(CLI),
                "unit",
                "verdict",
                str(self.brief),
                "--dir",
                str(self.out),
                "back",
                "--note",
                "fix it\n```gate\nfalse\n```",
            ],
            cwd=self.repo,
            capture_output=True,
            text=True,
            env=self.env,
            check=False,
        )
        self.assertEqual(verdict_res.returncode, 0, verdict_res.stderr)
        result2 = self.run_bkf_unit("launch", "agy")
        self.assertEqual(result2.returncode, 0, result2.stderr)

        launch2 = self.out / "unit" / "launches" / "2"
        brief2 = (launch2 / "brief.md").read_text(encoding="utf-8")
        self.assertIn("## Previous review problems", brief2)
        self.assertIn("fix it", brief2)
        ponte_res2 = json.loads((self.state / "ponte-gate-2.json").read_text(encoding="utf-8"))
        self.assertEqual(ponte_res2["returncode"], 0, ponte_res2)

    def test_launch_bridge_detection_bkf_json_and_plan_run_fallback(self) -> None:
        self.install_fake("agy", _FAKE_AGY)
        self.brief.write_text("## Result\nCheck bridge.\n", encoding="utf-8")

        for filename in ("bkf.json", ".plan-run.json"):
            with self.subTest(filename=filename):
                shutil.rmtree(self.out, ignore_errors=True)
                for candidate in ("bkf.json", ".plan-run.json"):
                    p = self.repo / candidate
                    if p.exists():
                        p.unlink()
                (self.repo / filename).write_text(
                    json.dumps({"bridge": {"pnpmScripts": ["test"]}}),
                    encoding="utf-8",
                )
                git(self.repo, "add", "-A")
                git(self.repo, "commit", "-q", "-m", f"add {filename}")

                self.assertEqual(self.run_bkf_unit("begin").returncode, 0)
                result = self.run_bkf_unit("launch", "agy")
                self.assertEqual(result.returncode, 0, result.stderr)
                brief_out = (self.out / "unit" / "launches" / "1" / "brief.md").read_text(encoding="utf-8")
                self.assertIn("## Command bridge", brief_out)

    def test_launch_refuses_claude_on_host(self) -> None:
        import unit_launch
        from harness.engine.run import RunError

        self.write_brief("test -f seed.txt")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)
        with self.assertRaises(RunError) as error:
            unit_launch._launch("claude", self.brief, self.out / "unit", str(self.repo), None, None, None)
        self.assertEqual(str(error.exception), "claude runs only in a cell")


if __name__ == "__main__":
    unittest.main()
