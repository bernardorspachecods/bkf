from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from unit_cell import cell_config
from unit_cell_template import template_tag


TOOLING = Path(__file__).resolve().parents[1]
FAKE_SBX = TOOLING / "tests" / "fake_sbx.py"
CLI = TOOLING / "bkf_cli.py"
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

_FAKE_STALLED_AGY = """#!/usr/bin/env python3
import json, os, pathlib, subprocess, sys, time

state = pathlib.Path(os.environ["FAKE_STATE"])
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
(state / "child.pid").write_text(str(child.pid), encoding="utf-8")
print(json.dumps({"event": "step", "data": "working"}), flush=True)
time.sleep(600)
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

    def test_default_guides_path_resolves_to_roles(self) -> None:
        import unit_review

        previous = os.environ.pop("PLAN_GUIDES", None)
        try:
            expected = (TOOLING.parents[1] / "agent-skills" / "skills" / "agentic-work" / "roles").resolve()
            self.assertEqual(Path(unit_review.guides_path()).resolve(), expected)
            self.assertTrue((Path(unit_review.guides_path()) / "agentic-work-review.md").is_file())
        finally:
            if previous is not None:
                os.environ["PLAN_GUIDES"] = previous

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
        self.assertEqual(result.stdout.splitlines()[-1], "next: " + " ; ".join(
            f"bkf unit check {brief.resolve()} --gate-only" for brief in (self.brief, second)))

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

    def test_silent_agent_is_stopped_with_its_children(self) -> None:
        self.install_fake("agy", _FAKE_STALLED_AGY)
        self.brief.write_text("## Result\nDo work.\n", encoding="utf-8")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)

        self.env["BKF_AGENT_STALL_TIMEOUT"] = "2"
        started = time.monotonic()
        result = self.run_bkf_unit("launch", "agy")
        self.assertLess(time.monotonic() - started, 60, result.stderr)
        self.assertEqual(result.returncode, 124, result.stderr)

        launch_dir = self.out / "unit" / "launches" / "1"
        self.assertEqual((launch_dir / "exit").read_text(encoding="utf-8"), "124\n")
        status = (self.out / "unit" / "status.log").read_text(encoding="utf-8").splitlines()
        self.assertTrue(status[-1].endswith("exit=124 stalled"), status)

        child_pid = int((self.state / "child.pid").read_text(encoding="utf-8"))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and self._pid_alive(child_pid):
            time.sleep(0.1)
        self.assertFalse(self._pid_alive(child_pid))

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def test_wait_for_agent_keeps_an_agent_that_keeps_writing(self) -> None:
        import unit_launch

        watched = self.state / "events.jsonl"
        script = (
            "import pathlib, time\n"
            f"path = pathlib.Path({str(watched)!r})\n"
            "for index in range(8):\n"
            "    with path.open('a', encoding='utf-8') as output:\n"
            "        output.write('x' * (index + 1) + '\\n')\n"
            "    time.sleep(0.5)\n"
        )
        with mock.patch.dict(os.environ, {"BKF_AGENT_STALL_TIMEOUT": "2"}):
            process = subprocess.Popen([sys.executable, "-c", script], start_new_session=True)
            self.assertEqual(unit_launch.wait_for_agent(process, [watched]), (0, False))

    def test_wait_for_agent_keeps_a_silent_agent_while_the_bridge_is_busy(self) -> None:
        import unit_launch

        with mock.patch.dict(os.environ, {"BKF_AGENT_STALL_TIMEOUT": "2"}):
            process = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(3)"], start_new_session=True
            )
            code, stalled = unit_launch.wait_for_agent(
                process, [self.state / "missing.log"], busy=lambda: True
            )
        self.assertEqual((code, stalled), (0, False))

    def test_wait_for_agent_without_timeout_waits_with_no_watcher(self) -> None:
        import unit_launch

        with mock.patch.dict(os.environ, {"BKF_AGENT_STALL_TIMEOUT": "0"}):
            process = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(3)"], start_new_session=True
            )
            self.assertEqual(unit_launch.wait_for_agent(process, []), (0, False))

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

    def test_launch_bridge_detection_requires_bkf_json(self) -> None:
        self.install_fake("agy", _FAKE_AGY)
        self.brief.write_text("## Result\nCheck bridge.\n", encoding="utf-8")

        for filename, expected_bridge in (("bkf.json", True), (".plan-run.json", False)):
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
                if expected_bridge:
                    self.assertIn("## Command bridge", brief_out)
                else:
                    self.assertNotIn("## Command bridge", brief_out)

    def test_launch_refuses_claude_on_host(self) -> None:
        import unit_launch
        from unit_errors import RunError

        self.write_brief("test -f seed.txt")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)
        with self.assertRaises(RunError) as error:
            unit_launch._launch("claude", self.brief, self.out / "unit", str(self.repo), None, None, None)
        self.assertEqual(str(error.exception), f"claude runs only in a cell, and {self.repo} declares no cell in bkf.json")


_FAKE_CELL_AGENT = """#!/usr/bin/env python3
import json, os, pathlib, sys, time

name = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
state = pathlib.Path(os.environ["FAKE_STATE"])
count = len(list(state.glob(f"{name}-args-*.json"))) + 1
(state / f"{name}-args-{count}.json").write_text(json.dumps(args), encoding="utf-8")
(state / f"{name}-stdin-{count}.md").write_text(sys.stdin.read(), encoding="utf-8")
(state / f"{name}-cwd-{count}.txt").write_text(os.getcwd(), encoding="utf-8")
(state / f"{name}-delegated-{count}.txt").write_text(os.environ.get("BKF_DELEGATED", ""), encoding="utf-8")
if os.environ.get("FAKE_CREATE_FILE"):
    pathlib.Path(os.environ["FAKE_CREATE_FILE"]).write_text("created\\n", encoding="utf-8")
if name == "codex":
    out_path = pathlib.Path(args[args.index("-o") + 1])
    out_path.write_text("codex done\\n", encoding="utf-8")
    print(json.dumps({"type": "thread.started", "thread_id": "t-1"}), flush=True)
else:
    print(json.dumps({"type": "result", "result": "claude done"}), flush=True)
if os.environ.get("FAKE_STALL"):
    time.sleep(600)
sys.exit(int(os.environ.get("FAKE_EXIT_CODE", "0")))
"""


class CellLaunchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        (self.repo / "seed.txt").write_text("seed\n", encoding="utf-8")
        self._declare({"cell": {"version": 1, "agents": ["codex", "claude"], "key": ["bkf.json"]}})
        self.brief = self.root / "unit.md"
        self.out = self.root / "units"
        self.state = self.root / "state"
        self.state.mkdir()
        self.sbx_state = self.root / "sbx-state"
        self.sbx_state.mkdir()
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self._install("sbx", f"#!/bin/sh\nexec {sys.executable} {TOOLING / 'tests' / 'fake_sbx.py'} \"$@\"\n")
        self._install("codex", _FAKE_CELL_AGENT)
        self._install("claude", _FAKE_CELL_AGENT)
        env_patch = mock.patch.dict(
            os.environ,
            {
                "PATH": f"{self.bin_dir}{os.pathsep}{os.environ['PATH']}",
                "FAKE_STATE": str(self.state),
                "FAKE_SBX_STATE": str(self.sbx_state),
                "BKF_AGENT_STALL_TIMEOUT": "60",
            },
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _install(self, name: str, script: str) -> None:
        path = self.bin_dir / name
        path.write_text(script, encoding="utf-8")
        path.chmod(0o755)

    def _declare(self, data: dict) -> None:
        (self.repo / "bkf.json").write_text(json.dumps(data), encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "declare")

    def _write_brief(self, gate: str | None) -> None:
        if gate is None:
            self.brief.write_text("## Result\nDo work.\n", encoding="utf-8")
        else:
            self.brief.write_text("## Result\nChange seed.\n\n```gate\n{0}\n```\n".format(gate), encoding="utf-8")

    def _begin(self) -> Path:
        result = subprocess.run(
            [sys.executable, str(CLI), "unit", "begin", str(self.brief), "--dir", str(self.out)],
            cwd=self.repo, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.out / "unit"

    def _seed_template(self, kit: str) -> None:
        import unit_cell
        import unit_cell_template

        tree = subprocess.run(
            ["git", "-C", str(self.repo), "rev-parse", "HEAD^{tree}"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        config = unit_cell.cell_config(str(self.repo), tree)
        repository, _, tag = unit_cell_template.template_tag(str(self.repo), tree, config, kit).partition(":")
        path = self.sbx_state / "templates.json"
        entries = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
        entries.append({"repository": f"docker.io/library/{repository}", "tag": tag})
        path.write_text(json.dumps(entries), encoding="utf-8")

    def _launch(self, agent: str, unit_dir: Path, *, expect_error: bool = False):
        import unit_launch
        from bkf_unit import _Notes
        from unit_errors import RunError

        notes = _Notes(unit_dir / "status.log")
        if expect_error:
            with self.assertRaises(RunError) as error:
                unit_launch._launch(agent, self.brief, unit_dir, str(self.repo), notes, None, None)
            return error.exception
        return unit_launch._launch(agent, self.brief, unit_dir, str(self.repo), notes, None, None)

    def _status(self, unit_dir: Path) -> list[str]:
        return (unit_dir / "status.log").read_text(encoding="utf-8").splitlines()

    def _cells_left(self) -> list[str]:
        meta = self.sbx_state / "meta"
        return sorted(path.name for path in meta.glob("*.json")) if meta.is_dir() else []

    def _sbx_calls(self) -> list[list[str]]:
        calls = self.sbx_state / "calls.jsonl"
        if not calls.is_file():
            return []
        return [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_codex_runs_in_cell_and_receipt_passes(self) -> None:
        import unit_review

        self._seed_template("codex")
        self._write_brief("test -f created.txt")
        unit_dir = self._begin()
        os.environ["FAKE_CREATE_FILE"] = "created.txt"
        with mock.patch("unit_launch.write_receipt", return_value={"red": 0}) as receipt:
            code, launch_dir = self._launch("codex", unit_dir)

        self.assertEqual(code, 0)
        self.assertEqual((launch_dir / "exit").read_text(encoding="utf-8"), "0\n")
        self.assertEqual((launch_dir / "last-message.md").read_text(encoding="utf-8"), "codex done\n")
        for name in ("events.jsonl", "stderr.log", "cell.patch", "diffstat.txt"):
            self.assertTrue((launch_dir / name).is_file(), name)
        self.assertTrue((self.repo / "created.txt").is_file())
        self.assertFalse((self.repo / ".plan-porteiro").exists())
        self.assertIn("created.txt", (launch_dir / "diffstat.txt").read_text(encoding="utf-8"))
        receipt.assert_called_once_with(unit_dir, str(self.repo), ["test -f created.txt"], unit_review.gate_timeout())
        self.assertTrue(self._status(unit_dir)[-1].endswith("launch 1: codex gpt-6-luna high exit=0 cell receipt=pass"))
        self.assertEqual(self._cells_left(), [])

        exec_calls = [call for call in self._sbx_calls() if call[0] == "exec"]
        self.assertTrue(exec_calls)
        agent_call = [call for call in exec_calls if any("codex exec" in part for part in call)][0]
        self.assertIn("-i", agent_call)
        self.assertIn("-s danger-full-access", agent_call[-1])

        args = json.loads((self.state / "codex-args-1.json").read_text(encoding="utf-8"))
        self.assertEqual(args[args.index("-m") + 1], "gpt-6-luna")
        self.assertEqual(args[args.index("-s") + 1], "danger-full-access")
        self.assertIn('model_reasoning_effort="high"', args)
        self.assertEqual((self.state / "codex-delegated-1.txt").read_text(encoding="utf-8"), "1")
        self.assertEqual(Path((self.state / "codex-cwd-1.txt").read_text(encoding="utf-8")).name, "work")
        self.assertEqual((self.state / "codex-stdin-1.md").read_text(encoding="utf-8"),
                         (launch_dir / "brief.md").read_text(encoding="utf-8"))

    def test_cell_prompt_carries_guide_and_where_you_run(self) -> None:
        import unit_review

        self._seed_template("codex")
        self._write_brief("test -f seed.txt")
        unit_dir = self._begin()
        with mock.patch("unit_launch.write_receipt", return_value={"red": 0}):
            _, launch_dir = self._launch("codex", unit_dir)
        prompt = (launch_dir / "brief.md").read_text(encoding="utf-8")
        guide_path = Path(unit_review.guides_path()) / "agentic-work-implementation.md"
        self.assertIn(guide_path.read_text(encoding="utf-8").strip(), prompt)
        self.assertIn("## Where you run", prompt)
        self.assertIn("Run the brief's gate commands yourself", prompt)
        self.assertNotIn("\n## Command bridge\n", prompt)
        self.assertNotIn("\n## Gate receipt\n", prompt)
        self.assertNotIn(str(guide_path), prompt)

    def test_patch_refused_applies_nothing_and_writes_no_receipt(self) -> None:
        from unit_cell import Cell
        from unit_errors import RunError

        hook = (
            b"diff --git a/.git/hooks/pre-commit b/.git/hooks/pre-commit\n"
            b"new file mode 100755\n"
            b"--- /dev/null\n"
            b"+++ b/.git/hooks/pre-commit\n"
            b"@@ -0,0 +1 @@\n"
            b"+#!/bin/sh\n"
        )
        self._seed_template("codex")
        self._write_brief("test -f seed.txt")
        unit_dir = self._begin()
        with mock.patch.object(Cell, "diff", return_value=hook), \
                mock.patch("unit_launch.write_receipt") as receipt:
            error = self._launch("codex", unit_dir, expect_error=True)

        self.assertIn(".git/hooks/pre-commit", error.args[0])
        launch_dir = unit_dir / "launches" / "1"
        self.assertIn(".git/hooks/pre-commit", (launch_dir / "refused.txt").read_text(encoding="utf-8"))
        self.assertTrue((launch_dir / "cell.patch").is_file())
        self.assertFalse((self.repo / ".git" / "hooks" / "pre-commit").exists())
        receipt.assert_not_called()
        self.assertTrue(self._status(unit_dir)[-1].endswith("exit=0 cell patch refused"), self._status(unit_dir))
        self.assertEqual(self._cells_left(), [])

    def test_silent_cell_agent_is_stopped_and_partial_edit_applied(self) -> None:
        self._seed_template("codex")
        self._write_brief("test -f partial.txt")
        unit_dir = self._begin()
        os.environ["FAKE_CREATE_FILE"] = "partial.txt"
        os.environ["FAKE_STALL"] = "1"
        os.environ["BKF_AGENT_STALL_TIMEOUT"] = "2"
        with mock.patch("unit_launch.write_receipt") as receipt:
            code, launch_dir = self._launch("codex", unit_dir)

        self.assertEqual(code, 124)
        self.assertEqual((launch_dir / "exit").read_text(encoding="utf-8"), "124\n")
        self.assertTrue((self.repo / "partial.txt").is_file())
        receipt.assert_not_called()
        self.assertTrue(self._status(unit_dir)[-1].endswith("exit=124 stalled cell"), self._status(unit_dir))
        self.assertEqual(self._cells_left(), [])

    def test_claude_runs_in_cell_without_gate(self) -> None:
        self._seed_template("claude")
        self._write_brief(None)
        unit_dir = self._begin()
        with mock.patch("unit_launch.write_receipt") as receipt:
            code, launch_dir = self._launch("claude", unit_dir)

        self.assertEqual(code, 0)
        self.assertEqual((launch_dir / "last-message.md").read_text(encoding="utf-8"), "claude done")
        args = json.loads((self.state / "claude-args-1.json").read_text(encoding="utf-8"))
        self.assertEqual(args[args.index("--model") + 1], "claude-haiku-5-5")
        self.assertIn("--dangerously-skip-permissions", args)
        self.assertNotIn("\n## Command bridge\n", (launch_dir / "brief.md").read_text(encoding="utf-8"))
        receipt.assert_not_called()
        self.assertTrue(self._status(unit_dir)[-1].endswith("claude claude-haiku-5-5 medium exit=0 cell"))
        self.assertEqual(self._cells_left(), [])

    def test_agent_not_listed_in_cell_agents_is_refused(self) -> None:
        self._declare({"cell": {"version": 1, "agents": ["codex"], "key": ["bkf.json"]}})
        self._write_brief(None)
        unit_dir = self._begin()
        error = self._launch("claude", unit_dir, expect_error=True)
        self.assertEqual(str(error), "claude runs only in a cell, and cell.agents ['codex'] does not list it")


class RequireBackendTests(unittest.TestCase):
    def _bin_with(self, *names):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for name in names:
            path = Path(temp.name) / name
            path.write_text("#!/bin/sh\n", encoding="utf-8")
            path.chmod(path.stat().st_mode | 0o111)
        return temp.name

    def _env(self, bin_dir, backend=None):
        from unittest import mock

        env = {"PATH": bin_dir}
        if backend:
            env["BKF_UNIT_BACKEND"] = backend
        return mock.patch.dict(os.environ, env, clear=True)

    def test_codex_is_the_default_and_must_be_installed(self):
        from bkf_unit import require_backend
        from unit_errors import RunError

        with self._env(self._bin_with()):
            with self.assertRaises(RunError) as error:
                require_backend()
        self.assertEqual(str(error.exception), "codex not found")

    def test_codex_present_passes(self):
        from bkf_unit import require_backend

        with self._env(self._bin_with("codex")):
            require_backend()

    def test_claude_backend_does_not_need_codex(self):
        from bkf_unit import require_backend

        with self._env(self._bin_with("claude"), backend="claude"):
            require_backend()

    def test_claude_backend_without_claude_is_refused(self):
        from bkf_unit import require_backend
        from unit_errors import RunError

        with self._env(self._bin_with("codex"), backend="claude"):
            with self.assertRaises(RunError) as error:
                require_backend()
        self.assertEqual(str(error.exception), "claude not found")

    def test_unknown_backend_is_refused(self):
        from bkf_unit import require_backend
        from unit_errors import RunError

        with self._env(self._bin_with("codex"), backend="nothing"):
            with self.assertRaises(RunError) as error:
                require_backend()
        self.assertIn("backend not implemented: nothing", str(error.exception))


class CellGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name).resolve()
        self.repo = root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        (self.repo / "tracked.txt").write_text("base\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "init")
        self.brief = root / "unit.md"
        self.out = root / "units"
        self.sbx_state = root / "sbx-state"
        self.sbx_state.mkdir()
        bin_dir = root / "bin"
        bin_dir.mkdir()
        sbx = bin_dir / "sbx"
        sbx.write_text('#!/bin/sh\nexec "{0}" "{1}" "$@"\n'.format(sys.executable, FAKE_SBX), encoding="utf-8")
        sbx.chmod(0o755)
        self.env = os.environ.copy()
        self.env["PATH"] = str(bin_dir) + os.pathsep + os.environ["PATH"]
        self.env["FAKE_SBX_STATE"] = str(self.sbx_state)

    def write_brief(self, gate: str) -> None:
        self.brief.write_text("## Result\nChange tracked.txt.\n\n```gate\n{0}\n```\n".format(gate), encoding="utf-8")

    def run_bkf_unit(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), "unit", *arguments, str(self.brief), "--dir", str(self.out)],
            cwd=self.repo, capture_output=True, text=True, env=self.env, check=False,
        )

    def declare_cell(self, extra=None) -> None:
        declaration = {"cell": {"version": 1, "key": []}}
        declaration.update(extra or {})
        (self.repo / "bkf.json").write_text(json.dumps(declaration), encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "declare cell")
        base = subprocess.run(
            ["git", "-C", str(self.repo), "rev-parse", "HEAD^{tree}"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        config = cell_config(str(self.repo), base)
        repository, tag = template_tag(str(self.repo), base, config, "codex").split(":", 1)
        templates = [{"repository": "docker.io/library/" + repository, "tag": tag}]
        (self.sbx_state / "templates.json").write_text(json.dumps(templates), encoding="utf-8")

    def sbx_execs(self):
        calls = self.sbx_state / "calls.jsonl"
        if not calls.is_file():
            return []
        return [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()
                if json.loads(line)[:1] == ["exec"]]

    def test_gate_runs_in_the_cell_and_writes_the_receipt(self) -> None:
        self.declare_cell()
        self.write_brief("echo made > cell-marker.txt")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)

        result = self.run_bkf_unit("gate")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("receipt: pass (1 command(s))", result.stdout)
        self.assertFalse((self.repo / "cell-marker.txt").exists())
        self.assertTrue(any("echo made > cell-marker.txt" in argv for argv in self.sbx_execs()))
        receipt = self.out / "unit" / "receipt" / "receipt.json"
        self.assertTrue(receipt.is_file())
        self.assertTrue((self.out / "unit" / "receipt" / "gate" / "gate.md").is_file())
        self.assertEqual(sorted(p.name for p in (self.sbx_state / "meta").glob("*.json")), [])

    def test_check_without_receipt_runs_the_gate_in_the_cell(self) -> None:
        self.declare_cell()
        self.write_brief("echo made > cell-marker.txt")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)

        result = self.run_bkf_unit("check", "--gate-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("pass (1 command(s))", result.stdout)
        self.assertFalse((self.repo / "cell-marker.txt").exists())
        self.assertTrue(any("echo made > cell-marker.txt" in argv for argv in self.sbx_execs()))

    def test_template_prepare_failure_exits_3_with_the_log_named(self) -> None:
        self.declare_cell({"worktree": {"prepare": ["false"]}})
        self.write_brief("true")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)

        result = self.run_bkf_unit("gate")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("prepare-1.log", result.stderr)
        self.assertFalse((self.out / "unit" / "receipt" / "receipt.json").exists())


if __name__ == "__main__":
    unittest.main()
