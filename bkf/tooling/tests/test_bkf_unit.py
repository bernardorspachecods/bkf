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

import claude_harness


TOOLING = Path(__file__).resolve().parents[1]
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
    "BKF_UNIT_SANDBOX": os.environ.get("BKF_UNIT_SANDBOX"),
    "TMUX": os.environ.get("TMUX"),
    "TMUX_PANE": os.environ.get("TMUX_PANE"),
    "CWD": os.getcwd(),
}), encoding="utf-8")
if os.environ.get("FAKE_CREATE_FILE"):
    pathlib.Path(os.environ["FAKE_CREATE_FILE"]).write_text("created\\n", encoding="utf-8")
gate_log = pathlib.Path(".plan-porteiro/gate.log")
if gate_log.is_file():
    (state / f"gate-log-{count}.txt").write_text(gate_log.read_text(encoding="utf-8"), encoding="utf-8")
if os.environ.get("FAKE_CREATE_ON_RESUME") and "--conversation" in args:
    pathlib.Path(os.environ["FAKE_CREATE_ON_RESUME"]).write_text("created\\n", encoding="utf-8")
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
if os.environ.get("FAKE_CHECKPOINT"):
    print(json.dumps({"event": "step_update", "step_update": {"step_index": 3, "state": "DONE", "step_type": "checkpoint"}}))
resuming = "--conversation" in args
if not (resuming and os.environ.get("FAKE_SILENT_RESUME")) and not os.environ.get("FAKE_NO_SESSION"):
    print(json.dumps({"event": "init", "conversation_id": os.environ.get("FAKE_SESSION_ID", "conv-1")}))
print(json.dumps({"event": "step", "data": "working"}))
print(json.dumps({"event": "result", "result": {"status": "ERROR", "response": "ignored"}}))
print(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": os.environ.get("FAKE_RESPONSE", "agy done\\n")}}))
sys.exit(int(os.environ.get("FAKE_EXIT_CODE", "0")))
"""

_FAKE_CODEX = """#!/usr/bin/env python3
import json, os, pathlib, sys

args = sys.argv[1:]
state = pathlib.Path(os.environ["FAKE_STATE"])
count = len(list(state.glob("codex-args-*.json"))) + 1
(state / f"codex-args-{count}.json").write_text(json.dumps(args), encoding="utf-8")
(state / f"codex-stdin-{count}.md").write_text(sys.stdin.read(), encoding="utf-8")
(state / f"codex-env-{count}.json").write_text(json.dumps({"BKF_UNIT_SANDBOX": os.environ.get("BKF_UNIT_SANDBOX")}), encoding="utf-8")
out_path = pathlib.Path(args[args.index("-o") + 1])
out_path.write_text("codex done\\n", encoding="utf-8")
resuming = "resume" in args
if not (resuming and os.environ.get("FAKE_SILENT_RESUME")):
    print(json.dumps({"type": "thread.started", "thread_id": os.environ.get("FAKE_SESSION_ID", "t-1")}))
    print(json.dumps({"type": "turn.started"}))
sys.exit(int(os.environ.get("FAKE_EXIT_CODE", "0")))
"""


_FAKE_CLAUDE = """#!/usr/bin/env python3
import json, os, pathlib, sys

args = sys.argv[1:]
state = pathlib.Path(os.environ["FAKE_STATE"])
count = len(list(state.glob("claude-args-*.json"))) + 1
(state / f"claude-args-{count}.json").write_text(json.dumps(args), encoding="utf-8")
(state / f"claude-stdin-{count}.md").write_text(sys.stdin.read(), encoding="utf-8")
(state / f"claude-env-{count}.json").write_text(json.dumps({
    "BKF_DELEGATED": os.environ.get("BKF_DELEGATED"),
    "BKF_UNIT_SANDBOX": os.environ.get("BKF_UNIT_SANDBOX"),
    "TMUX": os.environ.get("TMUX"),
    "DISABLE_TELEMETRY": os.environ.get("DISABLE_TELEMETRY"),
    "CWD": os.getcwd(),
}), encoding="utf-8")
if os.environ.get("FAKE_CHECK_MERGE"):
    sys.path.insert(0, os.environ["FAKE_CHECK_MERGE"])
    import merge_guard
    decision = merge_guard.check({"tool_name": "Bash", "tool_input": {"command": "bkf merge land"}})
    (state / f"claude-guard-{count}.json").write_text(json.dumps(decision), encoding="utf-8")
if os.environ.get("FAKE_CREATE_FILE"):
    pathlib.Path(os.environ["FAKE_CREATE_FILE"]).write_text("created\\n", encoding="utf-8")
session = os.environ.get("FAKE_SESSION_ID", "claude-1")
print(json.dumps({"type": "system", "subtype": "init", "session_id": session}))
for before in os.environ.get("FAKE_COMPACTIONS", "").split():
    print(json.dumps({"type": "system", "subtype": "compact_boundary", "session_id": session,
                      "compact_metadata": {"trigger": "auto", "pre_tokens": int(before)}}))
if os.environ.get("FAKE_REFUSAL"):
    print(os.environ["FAKE_REFUSAL"])
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "claude done\\n", "session_id": session}))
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


VERSION_1_CHECK = {"version": 1, "steps": {"seed": {"run": "true", "inputs": ["seed.txt"]}}}


VERSION_2_CHECK = {
    "version": 2,
    "budgets": {"fast": 60, "full": 120},
    "tests": {"max_files": 5, "kinds": {"unit": {"files": ["**/*.test.ts"], "run": "true {files}"}}},
    "steps": {
        "web": {"kind": "unit", "inputs": ["seed.txt"]},
        "db": {"run": "true", "inputs": ["seed.txt"], "slow": True},
        "db-perf": {"run": "true", "inputs": ["seed.txt"], "ci": True},
    },
}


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

    def declare_check(self, check: object) -> None:
        (self.repo / "bkf.json").write_text(json.dumps({"check": check}) + "\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "declare check")

    def test_declared_check_is_the_gate_of_a_brief_without_one(self) -> None:
        self.declare_check(VERSION_1_CHECK)
        self.install_fake("bkf", '#!/bin/sh\necho "$@" >> "$FAKE_STATE/bkf-calls"\n')
        self.brief.write_text("## Result\nChange seed.\n", encoding="utf-8")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)

        gate = self.run_bkf_unit("gate")

        self.assertEqual(gate.returncode, 0, gate.stdout + gate.stderr)
        self.assertIn("receipt: pass (1 command(s))", gate.stdout)
        self.assertEqual((self.state / "bkf-calls").read_text(encoding="utf-8"), "check --fast\n")

    def test_declared_check_runs_before_the_brief_gate_lines_once(self) -> None:
        self.declare_check(VERSION_1_CHECK)
        self.install_fake("bkf", '#!/bin/sh\necho "$@" >> "$FAKE_STATE/bkf-calls"\n')
        self.write_brief("bkf check --fast\necho extra >> \"$FAKE_STATE/bkf-calls\"")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)

        gate = self.run_bkf_unit("gate")

        self.assertIn("receipt: pass (2 command(s))", gate.stdout)
        self.assertEqual((self.state / "bkf-calls").read_text(encoding="utf-8"), "check --fast\nextra\n")

    def test_check_turned_off_adds_no_gate(self) -> None:
        self.declare_check({"off": "no tests"})
        self.brief.write_text("## Result\nChange seed.\n", encoding="utf-8")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)

        gate = self.run_bkf_unit("gate")

        self.assertIn("receipt: none (no gate commands)", gate.stdout)

    def test_version_2_gate_takes_the_menu_lines(self) -> None:
        self.declare_check(VERSION_2_CHECK)
        self.install_fake("bkf", '#!/bin/sh\nprintf "%s|" "$@" >> "$FAKE_STATE/bkf-calls"\n'
                                 'echo >> "$FAKE_STATE/bkf-calls"\n')
        self.write_brief("bkf check db\nbkf check db-perf\nbkf test \"app/(auth)/x.test.ts\" 'a b.test.ts'\n"
                         "bkf  check --fast")
        begun = self.run_bkf_unit("begin")
        self.assertEqual(begun.returncode, 0, begun.stderr)

        gate = self.run_bkf_unit("gate")

        self.assertIn("receipt: pass (4 command(s))", gate.stdout, gate.stdout + gate.stderr)
        self.assertEqual((self.state / "bkf-calls").read_text(encoding="utf-8").splitlines(), [
            "check|db|", "check|db-perf|", "test|app/(auth)/x.test.ts|a b.test.ts|", "check|--fast|",
        ])

    def assert_refusal(self, message: str, line: str) -> None:
        self.assertIn("gate line refused: {0}".format(line), message)
        self.assertIn("slow: db; ci: db-perf", message)
        self.assertIn("bkf test FILE...", message)

    def test_version_2_refuses_other_gate_lines(self) -> None:
        import unit_gate
        from unit_errors import RunError

        self.declare_check(VERSION_2_CHECK)
        unit_dir = self.state / "base-only"
        unit_dir.mkdir()
        (unit_dir / "base").write_text("HEAD\n", encoding="utf-8")
        lines = (
            "pnpm --filter x test", "bkf check web", "bkf check --again db", "bkf check db && rm -rf x",
            "scripts/x.sh", "bkf check", "bkf check --fast db", "bkf test", "bkf test --help",
            "bkf test /etc/x.test.ts", "bkf test a.test.ts; rm x", "bkf test $(echo a).test.ts",
            "bkf test app/(auth)/x.test.ts",
        )
        for line in lines:
            with self.subTest(line=line):
                self.write_brief(line)

                with self.assertRaises(RunError) as refused:
                    unit_gate.unit_gate_commands(self.brief, self.repo, unit_dir)

                self.assert_refusal(str(refused.exception), line)

    def test_version_2_refused_gate_line_stops_begin_and_worktree_before_anything_runs(self) -> None:
        self.declare_check(VERSION_2_CHECK)
        line = "pnpm --filter x test"
        self.write_brief(line)
        for command in ("worktree", "begin"):
            with self.subTest(command=command):
                result = self.run_bkf_unit(command)

                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assert_refusal(result.stderr, line)
                self.assertFalse((self.out / "unit").exists())

    def test_version_2_gate_check_and_launch_refuse_an_edited_brief(self) -> None:
        self.declare_check(VERSION_2_CHECK)
        self.install_fake("agy", _FAKE_AGY)
        self.write_brief("bkf check db")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)
        self.write_brief("echo ran >> \"$FAKE_STATE/ran\"")

        for arguments in (("gate",), ("check",), ("launch", "agy")):
            with self.subTest(arguments=arguments):
                result = self.run_bkf_unit(*arguments)

                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn("gate line refused", result.stderr)
        self.assertFalse((self.state / "ran").exists())
        self.assertEqual(list(self.state.glob("agy-args-*")), [])
        self.assertFalse((self.out / "unit" / "rounds").exists())

    def test_invalid_declaration_at_the_base_stops_begin_and_worktree(self) -> None:
        self.declare_check({"version": 2, "steps": {}})
        self.write_brief("bkf check --fast")
        for command in ("begin", "worktree"):
            with self.subTest(command=command):
                result = self.run_bkf_unit(command)

                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn("cannot read the check declaration at the unit's base", result.stderr)
                self.assertFalse((self.out / "unit").exists())

    def test_version_2_launch_refuses_a_bridge_that_lists_scripts(self) -> None:
        self.install_fake("agy", _FAKE_AGY)
        self.brief.write_text("## Result\nChange seed.\n", encoding="utf-8")
        (self.repo / "bkf.json").write_text(
            json.dumps({"check": VERSION_2_CHECK, "bridge": {"pnpmScripts": ["^db:test$"]}}), encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "scripts in the bridge")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)

        result = self.run_bkf_unit("launch", "agy")

        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('set `bridge` to {"off": "..."}, units verify through bkf', result.stderr)
        self.assertEqual(list(self.state.glob("agy-args-*")), [])

    def test_version_2_prompt_names_the_bridge_without_a_bridge_section(self) -> None:
        self.install_fake("agy", _FAKE_AGY)
        self.install_fake("bkf", "#!/bin/sh\n")
        self.env["BKF_UNIT_AUTO_ROUNDS"] = "0"
        self.brief.write_text("## Result\nChange seed.\n", encoding="utf-8")
        for extra in ({}, {"bridge": {"off": "units verify through bkf"}}):
            with self.subTest(extra=extra):
                shutil.rmtree(self.out, ignore_errors=True)
                (self.repo / "bkf.json").write_text(
                    json.dumps({"check": VERSION_2_CHECK, **extra}), encoding="utf-8")
                git(self.repo, "add", "-A")
                git(self.repo, "commit", "-q", "--allow-empty", "-m", "declare")
                self.assertEqual(self.run_bkf_unit("begin").returncode, 0)

                result = self.run_bkf_unit("launch", "agy")

                self.assertEqual(result.returncode, 0, result.stderr)
                prompt = (self.out / "unit" / "launches" / "1" / "brief.md").read_text(encoding="utf-8")
                bridge = prompt.split("## Command bridge")[1].split("\n## ")[0]
                self.assertIn(".plan-porteiro/ponte bkf test FILE...", bridge)
                self.assertNotIn("pnpm", bridge)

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

    def make_brief_in_plan(self, plan_name: str, models: str | None) -> Path:
        plan = self.brief.parent / plan_name
        (plan / "briefs").mkdir(parents=True)
        text = "## Goal\nChange seed.\n"
        if models is not None:
            text += "\n## Models\n" + models
        (plan / "plan.md").write_text(text, encoding="utf-8")
        brief = plan / "briefs" / (plan_name + ".md")
        brief.write_text("## Result\nChange seed.\n", encoding="utf-8")
        return brief

    def test_launch_refuses_plan_brief_without_models_and_launches_nothing(self) -> None:
        self.install_fake("agy", _FAKE_AGY)
        for name, models in (("placeholder", "_written with bkf plan models_\n"), ("absent", None)):
            with self.subTest(models=name):
                self.brief = self.make_brief_in_plan(name, models)
                result = self.run_bkf_unit("launch", "agy")
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertIn(
                    f"plan {name} has no models: the user chooses them; ask the user, "
                    f"record them with bkf plan models --plan {name}, then launch again",
                    result.stderr,
                )
                self.assertFalse((self.out / name).exists())
                self.assertFalse((self.state / "agy-args-1.json").exists())

    def test_launch_plan_brief_with_models_launches(self) -> None:
        self.install_fake("agy", _FAKE_AGY)
        self.brief = self.make_brief_in_plan("chosen", "coordinator: gemini-4-hydrogen medium\n")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)
        result = self.run_bkf_unit("launch", "agy")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.state / "agy-args-1.json").is_file())

    def test_launch_brief_in_briefs_folder_without_plan_md_launches(self) -> None:
        self.install_fake("agy", _FAKE_AGY)
        self.brief = self.brief.parent / "scratch" / "briefs" / "unit.md"
        self.brief.parent.mkdir(parents=True)
        self.brief.write_text("## Result\nChange seed.\n", encoding="utf-8")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)
        result = self.run_bkf_unit("launch", "agy")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.state / "agy-args-1.json").is_file())

    def test_wave_with_one_plan_brief_lacking_models_launches_none(self) -> None:
        self.install_fake("agy", _FAKE_AGY)
        chosen = self.make_brief_in_plan("chosen", "coordinator: gemini-4-hydrogen medium\n")
        missing = self.make_brief_in_plan("missing", None)
        result = self.run_wave("launch", "agy", str(chosen), str(missing))
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("plan missing has no models", result.stderr)
        self.assertFalse((self.state / "agy-args-1.json").exists())
        self.assertFalse((self.state / "agy-args-2.json").exists())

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
        self.assertEqual(env_seen["BKF_UNIT_SANDBOX"], "1")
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
            f"bkf unit check {brief.resolve()}" for brief in (self.brief, second)))

        del self.env["FAKE_BARRIER"]
        self.env["FAKE_EXIT_CODE"] = "7"
        result = self.run_wave("launch", "agy", str(self.brief), str(second))
        self.assertEqual(result.returncode, 1)
        self.assertIn("unit: exit 7", result.stdout)
        self.assertIn("other: exit 7", result.stdout)

        self.env["FAKE_CHECKPOINT"] = "1"
        result = self.run_wave("launch", "agy", str(self.brief), str(second))
        launch_dir = (self.out / "unit" / "launches" / "3").resolve()
        self.assertIn(f"unit: exit 7, launch {launch_dir}, compacted 1 time(s): the unit was probably too big; "
                      "keep the next units small", result.stdout)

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
        env_seen = json.loads((self.state / "codex-env-1.json").read_text(encoding="utf-8"))
        self.assertEqual(env_seen["BKF_UNIT_SANDBOX"], "1")

    def test_silent_agent_is_stopped_with_its_children(self) -> None:
        self.install_fake("agy", _FAKE_STALLED_AGY)
        self.brief.write_text("## Result\nDo work.\n", encoding="utf-8")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)

        self.env["BKF_AGENT_STALL_TIMEOUT"] = "0.9"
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
            "for index in range(40):\n"
            "    with path.open('a', encoding='utf-8') as output:\n"
            "        output.write('x' * (index + 1) + '\\n')\n"
            "    time.sleep(0.05)\n"
        )
        with mock.patch.dict(os.environ, {"BKF_AGENT_STALL_TIMEOUT": "0.9"}):
            process = subprocess.Popen([sys.executable, "-c", script], start_new_session=True)
            self.assertEqual(unit_launch.wait_for_agent(process, [watched]), (0, False))

    def test_wait_for_agent_keeps_a_silent_agent_while_the_bridge_is_busy(self) -> None:
        import unit_launch

        with mock.patch.dict(os.environ, {"BKF_AGENT_STALL_TIMEOUT": "0.2"}):
            process = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(1)"], start_new_session=True
            )
            code, stalled = unit_launch.wait_for_agent(
                process, [self.state / "missing.log"], busy=lambda: True
            )
        self.assertEqual((code, stalled), (0, False))

    def test_wait_for_agent_without_timeout_waits_with_no_watcher(self) -> None:
        import unit_launch

        with mock.patch.dict(os.environ, {"BKF_AGENT_STALL_TIMEOUT": "0"}):
            process = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(0.3)"], start_new_session=True
            )
            self.assertEqual(unit_launch.wait_for_agent(process, []), (0, False))

    def test_the_sandbox_marker_never_reaches_the_commands_of_the_bridge(self) -> None:
        self.install_fake("agy", _FAKE_AGY)
        self.write_brief('test -z "$BKF_UNIT_SANDBOX"')
        self.env.pop("BKF_UNIT_SANDBOX", None)
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)

        self.env["FAKE_CALL_PONTE_GATE"] = "1"
        result = self.run_bkf_unit("launch", "agy")
        self.assertEqual(result.returncode, 0, result.stderr)

        env_seen = json.loads((self.state / "agy-env-1.json").read_text(encoding="utf-8"))
        self.assertEqual(env_seen["BKF_UNIT_SANDBOX"], "1")
        ponte_res = json.loads((self.state / "ponte-gate-1.json").read_text(encoding="utf-8"))
        self.assertEqual(ponte_res["returncode"], 0, ponte_res)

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

        check_res = self.run_bkf_unit("check")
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

    def _review_back(self, verdict: str = "back") -> None:
        self.assertEqual(self.run_bkf_unit("check").returncode, 0)
        result = subprocess.run(
            [sys.executable, str(CLI), "unit", "verdict", str(self.brief), verdict, "--dir", str(self.out)]
            + (["--note", "fix the thing"] if verdict == "back" else []),
            cwd=self.repo, capture_output=True, text=True, env=self.env, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def _print_arg(self, count: int) -> str:
        args = json.loads((self.state / f"agy-args-{count}.json").read_text(encoding="utf-8"))
        return [a for a in args if a.startswith("--print=")][0]

    def _codex_args(self, count: int) -> list[str]:
        return json.loads((self.state / f"codex-args-{count}.json").read_text(encoding="utf-8"))

    def _status_last(self) -> str:
        return (self.out / "unit" / "status.log").read_text(encoding="utf-8").splitlines()[-1]

    def _start_unit(self, agent: str) -> None:
        self.install_fake("agy", _FAKE_AGY)
        self.install_fake("codex", _FAKE_CODEX)
        self.install_fake("claude", _FAKE_CLAUDE)
        self.brief.write_text("## Result\nDo work.\n", encoding="utf-8")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)
        result = self.run_bkf_unit("launch", agent)
        self.assertEqual(result.returncode, 0, result.stderr)

    def _launches(self) -> list[str]:
        return sorted((path.name for path in (self.out / "unit" / "launches").iterdir()), key=int)

    def _status_lines(self) -> list[str]:
        return (self.out / "unit" / "status.log").read_text(encoding="utf-8").splitlines()

    def _launch_gated(self, rounds: str, gate: str = "test -f created.txt") -> subprocess.CompletedProcess[str]:
        self.install_fake("agy", _FAKE_AGY)
        self.env["BKF_UNIT_AUTO_ROUNDS"] = rounds
        if gate:
            self.write_brief(gate)
        else:
            self.brief.write_text("## Result\nDo work.\n", encoding="utf-8")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)
        return self.run_bkf_unit("launch", "agy")

    def test_auto_rounds_resume_twice_then_start_fresh(self) -> None:
        result = self._launch_gated("3")
        self.assertEqual(result.returncode, 0, result.stderr)

        self.assertEqual(self._launches(), ["1", "2", "3", "4"])
        for count in (2, 3):
            args = json.loads((self.state / f"agy-args-{count}.json").read_text(encoding="utf-8"))
            self.assertEqual(args[args.index("--conversation") + 1], "conv-1")
            continuation = (self.out / "unit" / "launches" / str(count) / "continuation.md").read_text(encoding="utf-8")
            self.assertEqual(self._print_arg(count), "--print=" + continuation)
            self.assertIn("its gate receipt is not run.", continuation)
        fresh_args = json.loads((self.state / "agy-args-4.json").read_text(encoding="utf-8"))
        self.assertNotIn("--conversation", fresh_args)
        fresh_brief = (self.out / "unit" / "launches" / "4" / "brief.md").read_text(encoding="utf-8")
        self.assertIn("## Earlier attempts", fresh_brief)
        self.assertIn("Change seed.", fresh_brief)
        lines = self._status_lines()
        self.assertTrue(any(line.endswith("exit=0 auto (not run) resumed conv-1") for line in lines), lines)
        self.assertTrue(any(line.endswith("launch 4: agy gemini-4-hydrogen-medium medium exit=0 auto fresh (not run)")
                            for line in lines), lines)
        self.assertTrue(lines[-1].endswith("launch 4: gate still not run after 3 automatic round(s)"), lines[-1])
        self.assertIn("launches/4", result.stdout)

    def test_auto_round_stops_at_a_green_gate(self) -> None:
        self.env["FAKE_CALL_PONTE_GATE"] = "1"
        self.env["FAKE_CREATE_ON_RESUME"] = "created.txt"
        result = self._launch_gated("3")
        self.assertEqual(result.returncode, 0, result.stderr)

        self.assertEqual(self._launches(), ["1", "2"])
        continuation = (self.out / "unit" / "launches" / "2" / "continuation.md").read_text(encoding="utf-8")
        self.assertIn("its gate receipt is red. Its output is in `.plan-porteiro/gate.log`.", continuation)
        self.assertTrue(self._status_last().endswith("exit=0 auto (red) resumed conv-1"), self._status_last())
        self.assertFalse((self.state / "gate-log-1.txt").exists())
        self.assertIn("Full output for: test -f created.txt", (self.state / "gate-log-2.txt").read_text(encoding="utf-8"))
        self.assertEqual(self.run_bkf_unit("check").returncode, 0)

    def test_auto_round_without_a_session_starts_fresh(self) -> None:
        self.env["FAKE_NO_SESSION"] = "1"
        result = self._launch_gated("2")
        self.assertEqual(result.returncode, 0, result.stderr)

        self.assertEqual(self._launches(), ["1", "2", "3"])
        for count in (2, 3):
            args = json.loads((self.state / f"agy-args-{count}.json").read_text(encoding="utf-8"))
            self.assertNotIn("--conversation", args)
            self.assertIn("## Earlier attempts", self._print_arg(count))
        self.assertTrue(any(line.endswith("launch 2: agy gemini-4-hydrogen-medium medium exit=0 auto fresh (not run)")
                            for line in self._status_lines()), self._status_lines())

    def test_blocked_answer_gets_no_auto_round(self) -> None:
        self.env["FAKE_RESPONSE"] = "I could not.\nBLOCKED: the brief names a file that does not exist\n"
        result = self._launch_gated("3")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._launches(), ["1"])

    def test_failed_agent_gets_no_auto_round(self) -> None:
        self.env["FAKE_EXIT_CODE"] = "7"
        result = self._launch_gated("3")
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(self._launches(), ["1"])

    def test_auto_rounds_zero_turns_them_off(self) -> None:
        import unit_launch

        result = self._launch_gated("0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._launches(), ["1"])
        self.assertEqual(unit_launch.auto_rounds({"BKF_UNIT_AUTO_ROUNDS": "x"}), unit_launch.AUTO_ROUNDS_DEFAULT)
        self.assertEqual(unit_launch.auto_rounds({"BKF_UNIT_AUTO_ROUNDS": "-1"}), unit_launch.AUTO_ROUNDS_DEFAULT)
        self.assertEqual(unit_launch.auto_rounds({}), 3)

    def test_brief_without_gate_gets_no_auto_round(self) -> None:
        result = self._launch_gated("3", gate="")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._launches(), ["1"])

    def test_first_launch_writes_session_json(self) -> None:
        self._start_unit("agy")
        session = json.loads((self.out / "unit" / "launches" / "1" / "session.json").read_text(encoding="utf-8"))
        self.assertEqual(session["backend"], "agy")
        self.assertEqual(session["id"], "conv-1")

        self.env["FAKE_SESSION_ID"] = "t-9"
        shutil.rmtree(self.out)
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)
        self.assertEqual(self.run_bkf_unit("launch", "codex").returncode, 0)
        session = json.loads((self.out / "unit" / "launches" / "1" / "session.json").read_text(encoding="utf-8"))
        self.assertEqual((session["backend"], session["id"]), ("codex", "t-9"))

    def test_back_round_resumes_agy_with_the_continuation(self) -> None:
        self._start_unit("agy")
        self._review_back()
        result = self.run_bkf_unit("launch", "agy")
        self.assertEqual(result.returncode, 0, result.stderr)

        agy_args = json.loads((self.state / "agy-args-2.json").read_text(encoding="utf-8"))
        self.assertEqual(agy_args[agy_args.index("--conversation") + 1], "conv-1")
        launch2 = self.out / "unit" / "launches" / "2"
        continuation = (launch2 / "continuation.md").read_text(encoding="utf-8")
        self.assertEqual(self._print_arg(2), "--print=" + continuation)
        self.assertIn("## Previous review problems", continuation)
        self.assertIn("fix the thing", continuation)
        self.assertNotIn("Do work.", continuation)
        self.assertNotIn("Do work.", self._print_arg(2))
        self.assertTrue(self._status_last().endswith(
            "launch 2: agy gemini-4-hydrogen-medium medium exit=0 resumed conv-1"), self._status_last())
        session = json.loads((launch2 / "session.json").read_text(encoding="utf-8"))
        self.assertEqual(session["id"], "conv-1")

    def test_back_round_resumes_codex_with_the_continuation_on_stdin(self) -> None:
        self._start_unit("codex")
        self._review_back()
        result = self.run_bkf_unit("launch", "codex")
        self.assertEqual(result.returncode, 0, result.stderr)

        args = self._codex_args(2)
        self.assertEqual(args[args.index("resume") + 1:][-2:], ["t-1", "-"])
        launch2 = self.out / "unit" / "launches" / "2"
        continuation = (launch2 / "continuation.md").read_text(encoding="utf-8")
        self.assertEqual((self.state / "codex-stdin-2.md").read_text(encoding="utf-8"), continuation)
        self.assertNotIn("Do work.", continuation)
        self.assertTrue(self._status_last().endswith("exit=0 resumed t-1"), self._status_last())

    def test_fresh_flag_back_round_starts_a_new_session(self) -> None:
        self._start_unit("agy")
        self._review_back()
        result = self.run_bkf_unit("launch", "agy", "--fresh")
        self.assertEqual(result.returncode, 0, result.stderr)

        args = json.loads((self.state / "agy-args-2.json").read_text(encoding="utf-8"))
        self.assertNotIn("--conversation", args)
        brief2 = (self.out / "unit" / "launches" / "2" / "brief.md").read_text(encoding="utf-8")
        self.assertEqual(self._print_arg(2), "--print=" + brief2)
        self.assertFalse((self.out / "unit" / "launches" / "2" / "continuation.md").exists())
        self.assertNotIn("resumed", self._status_last())

    def test_other_backend_back_round_starts_a_new_session(self) -> None:
        self._start_unit("agy")
        self._review_back()
        result = self.run_bkf_unit("launch", "codex")
        self.assertEqual(result.returncode, 0, result.stderr)

        self.assertNotIn("resume", self._codex_args(1))
        brief2 = (self.out / "unit" / "launches" / "2" / "brief.md").read_text(encoding="utf-8")
        self.assertEqual((self.state / "codex-stdin-1.md").read_text(encoding="utf-8"), brief2)
        self.assertNotIn("resumed", self._status_last())

    def test_pass_verdict_starts_a_new_session(self) -> None:
        self._start_unit("agy")
        self._review_back("pass")
        result = self.run_bkf_unit("launch", "agy")
        self.assertEqual(result.returncode, 0, result.stderr)

        args = json.loads((self.state / "agy-args-2.json").read_text(encoding="utf-8"))
        self.assertNotIn("--conversation", args)
        self.assertFalse((self.out / "unit" / "launches" / "2" / "continuation.md").exists())

    def test_resume_that_fails_before_starting_falls_back_to_a_new_session(self) -> None:
        self._start_unit("agy")
        self._review_back()
        self.env["FAKE_EXIT_CODE"] = "7"
        self.env["FAKE_SILENT_RESUME"] = "1"
        result = self.run_bkf_unit("launch", "agy")
        self.assertEqual(result.returncode, 7, result.stderr)

        for count in (2, 3):
            args = json.loads((self.state / f"agy-args-{count}.json").read_text(encoding="utf-8"))
            self.assertEqual(args[args.index("--conversation") + 1], "conv-1")
        fallback = json.loads((self.state / "agy-args-4.json").read_text(encoding="utf-8"))
        self.assertNotIn("--conversation", fallback)
        brief2 = (self.out / "unit" / "launches" / "2" / "brief.md").read_text(encoding="utf-8")
        self.assertEqual(self._print_arg(4), "--print=" + brief2)

        status = (self.out / "unit" / "status.log").read_text(encoding="utf-8")
        self.assertIn("launch 2: resuming the conversation conv-1 failed (attempt 1 of 2); trying again", status)
        self.assertIn("launch 2: the conversation conv-1 could not be resumed; starting a new one", status)
        self.assertTrue(self._status_last().endswith("launch 2: agy gemini-4-hydrogen-medium medium exit=7"),
                        self._status_last())

    def test_codex_resume_that_fails_before_starting_falls_back(self) -> None:
        self._start_unit("codex")
        self._review_back()
        self.env["FAKE_EXIT_CODE"] = "7"
        self.env["FAKE_SILENT_RESUME"] = "1"
        result = self.run_bkf_unit("launch", "codex")
        self.assertEqual(result.returncode, 7, result.stderr)

        for count in (2, 3):
            self.assertIn("resume", self._codex_args(count))
        self.assertNotIn("resume", self._codex_args(4))
        brief2 = (self.out / "unit" / "launches" / "2" / "brief.md").read_text(encoding="utf-8")
        self.assertEqual((self.state / "codex-stdin-4.md").read_text(encoding="utf-8"), brief2)
        status = (self.out / "unit" / "status.log").read_text(encoding="utf-8")
        self.assertIn("launch 2: the conversation t-1 could not be resumed; starting a new one", status)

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

    def _claude_args(self, count: int) -> list[str]:
        return json.loads((self.state / f"claude-args-{count}.json").read_text(encoding="utf-8"))

    def test_launch_claude_with_the_harness_arguments_sandbox_and_session(self) -> None:
        self.install_fake("claude", _FAKE_CLAUDE)
        self.brief.write_text("## Result\nDo work.\n", encoding="utf-8")
        self.env["FAKE_CREATE_FILE"] = "new_file.txt"
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)
        result = self.run_bkf_unit("launch", "claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("exit: 0", result.stdout)

        launch_dir = self.out / "unit" / "launches" / "1"
        self.assertEqual((launch_dir / "last-message.md").read_text(encoding="utf-8"), "claude done\n")
        self.assertIn("new_file.txt", (launch_dir / "diffstat.txt").read_text(encoding="utf-8"))
        args = self._claude_args(1)
        self.assertEqual(args[:5], ["-p", "--output-format", "stream-json", "--verbose", "--model"])
        self.assertEqual(args[args.index("--model") + 1], "haiku")
        self.assertEqual(args[args.index("--effort") + 1], "medium")
        self.assertEqual(args[args.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(args[args.index("--allowedTools") + 1], ",".join(claude_harness.TOOLS))
        self.assertIn("--system-prompt", args)
        self.assertIn("--strict-mcp-config", args)
        self.assertNotIn("--resume", args)
        self.assertNotIn("--no-session-persistence", args)
        settings = json.loads(args[args.index("--settings") + 1])
        self.assertTrue(settings["sandbox"]["enabled"])
        self.assertTrue(settings["sandbox"]["autoAllowBashIfSandboxed"])
        self.assertFalse(settings["sandbox"]["allowUnsandboxedCommands"])
        self.assertEqual((self.state / "claude-stdin-1.md").read_text(encoding="utf-8"),
                         (launch_dir / "brief.md").read_text(encoding="utf-8"))

        env_seen = json.loads((self.state / "claude-env-1.json").read_text(encoding="utf-8"))
        self.assertEqual(env_seen["BKF_DELEGATED"], "1")
        self.assertEqual(env_seen["BKF_UNIT_SANDBOX"], "1")
        self.assertEqual(env_seen["DISABLE_TELEMETRY"], "1")
        self.assertIsNone(env_seen["TMUX"])
        self.assertEqual(Path(env_seen["CWD"]).resolve(), self.repo.resolve())

        session = json.loads((launch_dir / "session.json").read_text(encoding="utf-8"))
        self.assertEqual((session["backend"], session["id"]), ("claude", "claude-1"))

    def test_launch_reports_a_compacted_agent_as_a_unit_too_big(self) -> None:
        self.install_fake("claude", _FAKE_CLAUDE)
        self.brief.write_text("## Result\nDo work.\n", encoding="utf-8")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)
        result = self.run_bkf_unit("launch", "claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("compacted", result.stdout)

        self.env["FAKE_COMPACTIONS"] = "150000 182000"
        result = self.run_bkf_unit("launch", "claude", "--fresh")
        self.assertEqual(result.returncode, 0, result.stderr)
        notice = ("compacted 2 time(s) (largest context before compaction: 182000 tokens): "
                  "the unit was probably too big; keep the next units small")
        self.assertIn(notice, result.stdout)
        self.assertTrue(self._status_last().endswith(f"launch 2: {notice}"), self._status_last())

    def test_launch_writes_the_refusals_for_the_review_only_when_there_are_any(self) -> None:
        self.install_fake("claude", _FAKE_CLAUDE)
        self.brief.write_text("## Result\nDo work.\n", encoding="utf-8")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)
        result = self.run_bkf_unit("launch", "claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("refused", result.stdout)
        self.assertFalse((self.out / "unit" / "launches" / "1" / "denials.md").exists())

        long_command = "python3 - <<'EOF'\nD = \".\" + \"env\"\n" + "x = 1\n" * 1000 + "open(D)\nEOF"
        uses = [("m1", "a", "cat .env"), ("m2", "b", long_command)]
        events = [{"type": "assistant", "message": {"id": turn, "content": [
            {"type": "tool_use", "id": identifier, "name": "Bash", "input": {"command": command}}]}}
            for turn, identifier, command in uses]
        events.insert(1, {"type": "user", "message": {"content": [{
            "type": "tool_result", "tool_use_id": "a", "is_error": True,
            "content": "PreToolUse:Bash hook error: Reading .env is forbidden."}]}})
        self.env["FAKE_REFUSAL"] = "\n".join(map(json.dumps, events))
        result = self.run_bkf_unit("launch", "claude", "--fresh")

        self.assertEqual(result.returncode, 0, result.stderr)
        notice = "refused 1 time(s): read launches/2/denials.md before the verdict"
        self.assertIn(notice, result.stdout)
        self.assertTrue(self._status_last().endswith(f"launch 2: {notice}"), self._status_last())
        report = (self.out / "unit" / "launches" / "2" / "denials.md").read_text(encoding="utf-8")
        for shown in ("    cat .env\n", "Reading .env is forbidden.", 'D = "." + "env"', "    open(D)\n",
                      "characters cut"):
            self.assertIn(shown, report)
        self.assertLess(len(report), len(long_command))

    def test_back_round_resumes_claude_with_the_continuation(self) -> None:
        self._start_unit("claude")
        self._review_back()
        result = self.run_bkf_unit("launch", "claude")
        self.assertEqual(result.returncode, 0, result.stderr)

        args = self._claude_args(2)
        self.assertEqual(args[args.index("--resume") + 1], "claude-1")
        launch2 = self.out / "unit" / "launches" / "2"
        continuation = (launch2 / "continuation.md").read_text(encoding="utf-8")
        self.assertEqual((self.state / "claude-stdin-2.md").read_text(encoding="utf-8"), continuation)
        self.assertIn("was sent back with the notes below", continuation)
        self.assertIn("The brief and the role guide still apply", continuation)
        self.assertIn("fix the thing", continuation)
        self.assertNotIn("Do work.", continuation)
        self.assertTrue(self._status_last().endswith("exit=0 resumed claude-1"), self._status_last())

    def test_delegated_claude_session_is_denied_bkf_merge_by_the_guard(self) -> None:
        self.install_fake("claude", _FAKE_CLAUDE)
        self.brief.write_text("## Result\nDo work.\n", encoding="utf-8")
        self.assertEqual(self.run_bkf_unit("begin").returncode, 0)
        self.env["FAKE_CHECK_MERGE"] = str(TOOLING)
        result = self.run_bkf_unit("launch", "claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        decision = json.loads((self.state / "claude-guard-1.json").read_text(encoding="utf-8"))
        self.assertEqual(decision["hookSpecificOutput"]["permissionDecision"], "deny")


if __name__ == "__main__":
    unittest.main()
