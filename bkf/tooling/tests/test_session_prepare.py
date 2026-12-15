from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Callable
from unittest.mock import patch

import bkf_cli
import bkf_store
import session_prepare


TOOLING = Path(__file__).resolve().parents[1]
GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


def git(cwd: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(cwd), *arguments], capture_output=True, text=True, check=True,
        env={**os.environ, **GIT_IDENTITY},
    )
    return result.stdout.strip()


def declaration(prepare: list[str], *, launch: bool | None = True, copy: list[str] | None = None) -> str:
    section: dict[str, object] = {"prepare": prepare}
    if launch is not None:
        section["launch"] = launch
    if copy is not None:
        section["copy"] = copy
    return json.dumps({"worktree": section}) + "\n"


def group_alive(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


class PrepareTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.store = self.root / "store"
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "file.txt").write_text("one\n", encoding="utf-8")
        git(self.repo, "add", "file.txt")
        git(self.repo, "commit", "-q", "-m", "first")
        environment = patch.dict(os.environ, {"BKF_STATE_DIR": str(self.store)})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop(session_prepare.TIMEOUT_VARIABLE, None)
        self.waits: list[float] = []
        pause = patch.object(session_prepare, "_pause", self.waits.append)
        pause.start()
        self.addCleanup(pause.stop)

    def declare(self, text: str, name: str = "bkf.json") -> None:
        (self.repo / name).write_text(text, encoding="utf-8")
        git(self.repo, "add", name)
        git(self.repo, "commit", "-q", "-m", "declare")

    def new_tree(self, name: str = "tree") -> Path:
        tree = self.root / name
        git(self.repo, "worktree", "add", "-q", "--detach", str(tree))
        return tree

    def notice_of(self, tree: Path | None = None) -> Path:
        return session_prepare.notice_path(self.store, tree or self.repo)

    def folder_of(self, tree: Path | None = None) -> Path:
        return self.notice_of(tree).parent

    def write_old_notice(self, tree: Path | None = None) -> None:
        self.notice_of(tree).parent.mkdir(parents=True, exist_ok=True)
        self.notice_of(tree).write_text("an old notice\n", encoding="utf-8")

    def run_prepare(self, *arguments: str) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                status = bkf_cli.main(["prepare", *arguments])
            except SystemExit as exc:
                status = exc.code
        return status, stdout.getvalue(), stderr.getvalue()

    def test_success_deletes_the_notice_and_exits_zero(self) -> None:
        self.declare(declaration(["test -f file.txt"]))
        self.write_old_notice()
        status, output, error = self.run_prepare("--dir", str(self.repo))
        self.assertEqual((status, error), (0, ""))
        self.assertFalse(self.notice_of().exists())
        self.assertTrue((self.folder_of() / "attempt-1" / "prepare" / "gate.json").exists())

    def test_failure_then_success_on_the_second_attempt_leaves_no_notice(self) -> None:
        self.declare(declaration(["test -f second.txt || { touch second.txt; exit 3; }"]))
        self.write_old_notice()
        status, output, error = self.run_prepare("--dir", str(self.repo))
        self.assertEqual((status, output, error), (0, "attempt 2 of 3 in 5 seconds\n", ""))
        self.assertEqual(self.waits, [5])
        self.assertFalse(self.notice_of().exists())
        attempt = self.folder_of() / "attempt-2" / "prepare" / "gate.json"
        self.assertTrue(attempt.exists())

    def test_failed_command_writes_the_notice_and_exits_one(self) -> None:
        self.declare(declaration(["echo fine", "echo broken; exit 3"]))
        status, output, error = self.run_prepare("--dir", str(self.repo))
        self.assertEqual(status, 1)
        self.assertEqual(self.waits, [5, 15])
        self.assertEqual(output, "attempt 2 of 3 in 5 seconds\nattempt 3 of 3 in 15 seconds\n")
        self.assertIn("preparation failed", error)
        text = self.notice_of().read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertEqual(lines[0], "[bkf launch] Automatic notice, not written by the user.")
        self.assertEqual(lines[2], 'What happened: "echo broken; exit 3" exited with 3.')
        self.assertEqual(lines[3], "Attempts: 3 of 3.")
        log = self.folder_of() / "attempt-3" / "prepare" / "gate.md"
        self.assertTrue(log.is_file())
        self.assertEqual(lines[4], f"Log: {log}")
        self.assertIn(f'run "bkf prepare --dir {shlex.quote(str(self.repo))}" again until it passes.', text)
        self.assertIn("Do not change versioned files (for example a lockfile)", text)
        self.assertIn("An MCP server that failed when this session started does not reconnect by itself", text)
        before = next(i for i, line in enumerate(lines) if line.startswith("Before"))
        self.assertLess(lines.index(f"Log: {log}"), before)

    def test_timeout_is_reported_with_its_seconds_and_not_retried(self) -> None:
        self.declare(declaration(["sleep 5"]))
        os.environ[session_prepare.TIMEOUT_VARIABLE] = "0.5"
        status, _, _ = self.run_prepare("--dir", str(self.repo))
        self.assertEqual(status, 1)
        self.assertEqual(self.waits, [])
        self.assertFalse((self.folder_of() / "attempt-2").exists())
        text = self.notice_of().read_text(encoding="utf-8")
        self.assertIn('What happened: "sleep 5" timed out after 0.5 seconds.', text)
        self.assertIn("Attempts: 1 of 3.", text)

    def test_refused_timeout_leaves_the_notice_as_it_is(self) -> None:
        self.declare(declaration(["test -f file.txt"]))
        self.write_old_notice()
        for value in ("abc", "0", "-2", "nan", "inf", ""):
            with self.subTest(value=value):
                os.environ[session_prepare.TIMEOUT_VARIABLE] = value
                status, output, error = self.run_prepare("--dir", str(self.repo))
                self.assertEqual((status, output), (1, ""))
                self.assertTrue(error.startswith("bkf prepare: "), error)
                self.assertEqual(error.count("\n"), 1)
                self.assertEqual(self.notice_of().read_text(encoding="utf-8"), "an old notice\n")

    def test_declaration_that_is_not_valid_is_the_notice(self) -> None:
        self.declare("{not json\n")
        status, _, _ = self.run_prepare("--dir", str(self.repo))
        self.assertEqual(status, 1)
        self.assertEqual(self.waits, [])
        self.assertFalse((self.folder_of() / "attempt-2").exists())
        text = self.notice_of().read_text(encoding="utf-8")
        self.assertIn("What happened: bkf.json is not valid JSON with a `worktree` object.", text)
        self.assertIn("Attempts: 1 of 3.", text)
        self.assertNotIn("Log:", text)

    def test_failed_attempt_that_left_no_gate_json_is_not_retried(self) -> None:
        fake = self.root / "gateless-tooling"
        fake.mkdir(parents=True)
        (fake / "unit_prepare.py").write_text(
            'import sys\nsys.stderr.write("the preparation stopped before its commands\\n")\n'
            'sys.exit(0 if sys.argv[1] == "launch-declared" else 1)\n', encoding="utf-8",
        )
        self.declare(declaration(["true"]))
        with patch.object(session_prepare, "TOOLING_DIR", fake):
            status, output, _ = self.run_prepare("--dir", str(self.repo))
        self.assertEqual((status, output, self.waits), (1, "", []))
        text = self.notice_of().read_text(encoding="utf-8")
        self.assertIn("What happened: the preparation stopped before its commands.", text)
        self.assertIn("Attempts: 1 of 3.", text)
        self.assertNotIn("Log:", text)

    def test_declaration_with_a_launch_that_is_not_a_boolean_is_the_notice(self) -> None:
        self.declare(json.dumps({"worktree": {"prepare": ["true"], "launch": "true"}}) + "\n")
        status, _, _ = self.run_prepare("--dir", str(self.repo))
        self.assertEqual(status, 1)
        self.assertIn("worktree.launch must be true or false", self.notice_of().read_text(encoding="utf-8"))

    def test_missing_tooling_is_a_failure_with_a_notice(self) -> None:
        self.declare(declaration(["test -f file.txt"]))
        missing = self.root / "nowhere"
        with patch.object(session_prepare, "TOOLING_DIR", missing):
            self.assertTrue(session_prepare.declared(str(self.repo)))
            status, _, _ = self.run_prepare("--dir", str(self.repo))
        self.assertEqual(status, 1)
        self.assertIn(f"the bkf tooling folder is missing: {missing}", self.notice_of().read_text(encoding="utf-8"))

    def test_unit_prepare_that_crashes_is_a_failure_never_nothing_declared(self) -> None:
        fake = self.root / "fake-tooling"
        fake.mkdir(parents=True)
        (fake / "unit_prepare.py").write_text('raise RuntimeError("unit_prepare crashed")\n', encoding="utf-8")
        self.declare(declaration(["true"]))
        with patch.object(session_prepare, "TOOLING_DIR", fake):
            self.assertTrue(session_prepare.declared(str(self.repo)))
            status, output, _ = self.run_prepare("--dir", str(self.repo))
        self.assertEqual((status, output), (1, ""))
        text = self.notice_of().read_text(encoding="utf-8")
        self.assertIn("What happened: RuntimeError: unit_prepare crashed.", text)

    def test_repository_with_its_own_json_and_harness_folder_runs_the_real_harness(self) -> None:
        json_module = 'raise SystemExit("the repository json.py was imported")\n'
        (self.repo / "json.py").write_text(json_module, encoding="utf-8")
        (self.repo / "harness").mkdir()
        (self.repo / "harness" / "placeholder.txt").write_text("not the harness\n", encoding="utf-8")
        git(self.repo, "add", "json.py", "harness/placeholder.txt")
        self.declare(declaration(["test -f file.txt"]))
        status, _, error = self.run_prepare("--dir", str(self.repo))
        self.assertEqual((status, error), (0, ""))

    def test_nothing_declared_exits_zero_and_removes_the_notice(self) -> None:
        self.write_old_notice()
        status, output, error = self.run_prepare("--dir", str(self.repo))
        self.assertEqual((status, output, error), (0, "nothing to prepare\n", ""))
        self.assertFalse(self.notice_of().exists())

    def test_declared_is_false_for_no_declaration_and_for_launch_false(self) -> None:
        with patch.object(session_prepare, "_run_prepare", side_effect=AssertionError("unit_prepare ran")):
            self.assertFalse(session_prepare.declared(str(self.repo)))
        self.declare(declaration(["true"], launch=False))
        self.assertFalse(session_prepare.declared(str(self.repo)))

    def test_worktree_off_is_not_declared_like_an_absent_section(self) -> None:
        self.declare(json.dumps({"worktree": {"off": "no preparation"}}))
        self.assertFalse(session_prepare.declared(str(self.repo)))

    def test_declared_is_true_when_launch_is_absent_and_commands_are_listed(self) -> None:
        self.declare(declaration(["true"], launch=None))
        self.assertTrue(session_prepare.declared(str(self.repo)))

    def test_declared_is_true_for_copy_only_and_false_when_copy_is_empty_or_launch_is_false(self) -> None:
        self.declare(declaration([], launch=None, copy=["extra.txt"]))
        self.assertTrue(session_prepare.declared(str(self.repo)))
        self.declare(declaration([], copy=["extra.txt"]))
        self.assertTrue(session_prepare.declared(str(self.repo)))
        self.declare(declaration([], launch=None, copy=[]))
        self.assertFalse(session_prepare.declared(str(self.repo)))
        self.declare(declaration(["true"], launch=False, copy=["extra.txt"]))
        self.assertFalse(session_prepare.declared(str(self.repo)))

    def test_declared_is_true_for_a_declaration_and_for_a_failure(self) -> None:
        self.declare(declaration(["true"]))
        self.assertTrue(session_prepare.declared(str(self.repo)))

    def test_declared_reads_the_repository_of_a_subdirectory(self) -> None:
        self.declare(declaration(["true"]))
        sub = self.repo / "sub"
        sub.mkdir()
        self.assertTrue(session_prepare.declared(str(sub)))

    def test_declared_treats_plan_run_json_alone_as_undeclared(self) -> None:
        self.declare(declaration(["true"]), name=".plan-run.json")
        self.assertFalse(session_prepare.declared(str(self.repo)))

    def test_declared_prefers_bkf_json_when_both_exist(self) -> None:
        self.declare(declaration(["true"]), name=".plan-run.json")
        self.declare(declaration(["true"], launch=False))
        self.assertFalse(session_prepare.declared(str(self.repo)))

    def test_tree_prepares_that_folder(self) -> None:
        self.declare(declaration(["touch marked.txt"]))
        status, _, error = self.run_prepare("--dir", str(self.repo))
        self.assertEqual((status, error), (0, ""))
        self.assertTrue((self.repo / "marked.txt").is_file())
        self.assertFalse(self.notice_of().exists())

    def test_default_tree_is_the_current_folder(self) -> None:
        self.declare(declaration(["touch current.txt"]))
        previous = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, previous)
        self.assertEqual(session_prepare.main([]), 0)
        self.assertTrue((self.repo / "current.txt").is_file())

    def test_dir_that_is_missing_is_refused(self) -> None:
        self.declare(declaration(["true"]))
        status, _, error = self.run_prepare("--dir", str(self.root / "missing"))
        self.assertEqual(status, 1)
        self.assertEqual(error, f"bkf prepare: the directory is missing: {self.root / 'missing'}\n")

    def test_notice_repeats_the_dir_as_the_rerun_command(self) -> None:
        self.declare(declaration(["false"]))
        tree = self.root / "spaced tree"
        tree.mkdir()
        self.run_prepare("--dir", str(tree))
        text = self.notice_of(tree).read_text(encoding="utf-8")
        self.assertIn(f'run "bkf prepare --dir {shlex.quote(str(tree))}" again', text)

    def test_notice_and_attempts_sit_in_the_folder_of_the_tree(self) -> None:
        self.assertEqual(
            self.notice_of(),
            self.store / "prepare" / bkf_store.repo_key(bkf_store.repo_identity(str(self.repo))) / self.repo.name / "notice.md",
        )

    def test_declared_is_false_for_an_empty_folder_that_is_not_a_repository(self) -> None:
        plain = self.root / "plain"
        plain.mkdir()
        with patch.object(session_prepare, "_run_prepare", side_effect=AssertionError("unit_prepare ran")):
            self.assertFalse(session_prepare.declared(str(plain)))

    def test_command_with_quotes_spaces_and_dollar_runs_verbatim(self) -> None:
        self.declare(declaration(["printf '%s\\n' 'a \"b\" $HOME' > 'out file.txt'"]))
        tree = self.new_tree()
        status, _, error = self.run_prepare("--dir", str(tree))
        self.assertEqual((status, error), (0, ""))
        self.assertEqual((tree / "out file.txt").read_text(encoding="utf-8"), 'a "b" $HOME\n')

    def prepare_in_a_process(self, tree: Path) -> subprocess.CompletedProcess[str]:
        environment = {**os.environ, "BKF_STATE_DIR": str(self.store), "PYTHONPATH": str(TOOLING)}
        return subprocess.run(
            [sys.executable, str(TOOLING / "bkf_cli.py"), "prepare", "--dir", str(tree)],
            cwd=str(self.root), env=environment, capture_output=True, text=True, check=False,
        )

    def test_copy_is_declared_and_never_applied(self) -> None:
        (self.repo / "extra.txt").write_text("not committed\n", encoding="utf-8")
        self.declare(declaration(["true"], copy=["extra.txt"]))
        tree = self.new_tree()
        result = self.prepare_in_a_process(tree)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(
            result.stdout,
            "worktree.copy is applied only by bkf unit worktree, so this folder did not get: extra.txt\n"
            "$ true\nworktree.prepare: 1 command(s) passed\n",
        )
        self.assertFalse((tree / "extra.txt").exists())

    def test_copy_only_prints_the_copy_line_and_exits_zero(self) -> None:
        (self.repo / "extra.txt").write_text("not committed\n", encoding="utf-8")
        self.declare(declaration([], launch=None, copy=["extra.txt", "dir/x.env"]))
        tree = self.new_tree()
        result = self.prepare_in_a_process(tree)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(
            result.stdout,
            "worktree.copy is applied only by bkf unit worktree, so this folder did not get: extra.txt, dir/x.env\n",
        )
        self.assertFalse((tree / "extra.txt").exists())
        self.assertFalse(self.notice_of().exists())

    def test_no_copy_line_when_copy_is_empty_or_launch_is_false(self) -> None:
        self.declare(declaration(["true"], copy=[]))
        self.assertEqual(
            self.prepare_in_a_process(self.new_tree("empty-copy")).stdout, "$ true\nworktree.prepare: 1 command(s) passed\n",
        )
        self.declare(declaration(["true"], launch=False, copy=["extra.txt"]))
        result = self.prepare_in_a_process(self.new_tree("launch-false"))
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "nothing to prepare\n", ""))

    def test_command_that_reads_stdin_gets_end_of_file(self) -> None:
        os.environ[session_prepare.TIMEOUT_VARIABLE] = "30"
        self.declare(declaration(["cat > stdin.txt"]))
        tree = self.new_tree()
        status, _, error = self.run_prepare("--dir", str(tree))
        self.assertEqual((status, error), (0, ""))
        self.assertEqual((tree / "stdin.txt").read_bytes(), b"")

    def test_prepare_folder_of_an_earlier_run_is_deleted(self) -> None:
        self.declare(declaration(["true"]))
        stale = self.folder_of() / "attempt-1" / "old.txt"
        stale.parent.mkdir(parents=True)
        stale.write_text("old\n", encoding="utf-8")
        status, _, _ = self.run_prepare("--dir", str(self.repo))
        self.assertEqual(status, 0)
        self.assertFalse(stale.exists())

    def test_pending_notice_says_the_preparation_did_not_finish(self) -> None:
        session_prepare.write_pending_notice(self.store, self.repo)
        text = self.notice_of().read_text(encoding="utf-8")
        self.assertEqual(text.splitlines()[0], "[bkf launch] Automatic notice, not written by the user.")
        self.assertIn("What happened: the preparation did not finish.", text)
        self.assertNotIn("Log:", text)

    def test_pending_notice_does_not_name_the_log_of_an_earlier_run(self) -> None:
        old_log = self.folder_of() / "attempt-1" / "prepare" / "gate.md"
        old_log.parent.mkdir(parents=True)
        old_log.write_text("# Gate\nan earlier run\n", encoding="utf-8")
        session_prepare.write_pending_notice(self.store, self.repo)
        text = self.notice_of().read_text(encoding="utf-8")
        self.assertNotIn("Log:", text)
        self.assertNotIn(str(old_log), text)

    def declared_in_a_process(self, tooling: Path | None = None) -> subprocess.CompletedProcess[str]:
        script = (
            "import sys\nfrom pathlib import Path\nimport session_prepare\n"
            "if len(sys.argv) > 2:\n    session_prepare.TOOLING_DIR = Path(sys.argv[2])\n"
            "print(session_prepare.declared(sys.argv[1]))\n"
        )
        arguments = [sys.executable, "-c", script, str(self.repo), *([str(tooling)] if tooling else [])]
        return subprocess.run(
            arguments, capture_output=True, text=True, cwd=str(self.root), check=False,
            env={**os.environ, "PYTHONPATH": str(TOOLING)},
        )

    def test_declared_writes_nothing_to_its_streams_for_an_invalid_declaration(self) -> None:
        self.declare("{not json\n")
        result = self.declared_in_a_process()
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "True\n", ""))

    def test_declared_writes_nothing_to_its_streams_for_unit_prepare_that_prints_on_both(self) -> None:
        fake = self.root / "noisy-tooling"
        fake.mkdir(parents=True)
        (fake / "unit_prepare.py").write_text(
            'import sys\nprint("to stdout")\nprint("to stderr", file=sys.stderr)\nsys.exit(2)\n', encoding="utf-8",
        )
        self.declare(declaration(["true"]))
        result = self.declared_in_a_process(fake)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "True\n", ""))

    def test_command_on_two_lines_is_one_line_in_the_notice(self) -> None:
        self.declare(declaration(["echo one\nexit 3"]))
        status, _, _ = self.run_prepare("--dir", str(self.repo))
        self.assertEqual(status, 1)
        lines = self.notice_of().read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[2], 'What happened: "echo one exit 3" exited with 3.')
        gate = self.folder_of() / "attempt-1" / "prepare" / "gate.json"
        self.assertEqual(json.loads(gate.read_text(encoding="utf-8"))["commands"][0]["command"], "echo one\nexit 3")

    def start_command(self) -> subprocess.Popen[str]:
        environment = {**os.environ, "BKF_STATE_DIR": str(self.store), "PYTHONPATH": str(TOOLING)}
        self.stdout_path = self.root / "stdout.txt"
        stdout = self.stdout_path.open("w", encoding="utf-8")
        self.addCleanup(stdout.close)
        return subprocess.Popen(
            [sys.executable, str(TOOLING / "bkf_cli.py"), "prepare", "--dir", str(self.repo)],
            cwd=str(self.root), env=environment,
            stdout=stdout, stderr=subprocess.PIPE, text=True, start_new_session=True,
        )

    def wait_for(self, condition: Callable[[], bool], what: str) -> None:
        deadline = time.monotonic() + 60
        while not condition():
            if time.monotonic() > deadline:
                self.fail(f"{what} did not happen")
            time.sleep(0.02)

    def wait_for_file(self, path: Path) -> None:
        self.wait_for(path.exists, f"{path} written")

    def wait_for_line(self, line: str) -> None:
        self.wait_for(lambda: line + "\n" in self.stdout_path.read_text(encoding="utf-8"), repr(line))

    def assert_interrupted(self, process: subprocess.Popen[str]) -> str:
        stdout, stderr = process.communicate(timeout=60)
        self.assertEqual(process.returncode, 130, stderr)
        self.assertNotIn("Traceback", stderr)
        text = self.notice_of().read_text(encoding="utf-8")
        self.assertIn("What happened: interrupted with Ctrl-C.", text)
        self.assertNotIn("Before the user's request", text)
        skipped = f'The user skipped the preparation. Run "bkf prepare --dir {shlex.quote(str(self.repo))}" only if the work needs it.'
        self.assertIn(skipped, text)
        self.wait_for(lambda: not group_alive(process.pid), "the end of the command's process group")
        return text

    def test_ctrl_c_in_a_command_ends_it_and_writes_the_notice(self) -> None:
        started = self.root / "started.txt"
        pid = self.root / "pid.txt"
        self.declare(declaration([f"echo $$ > '{pid}'; echo started > '{started}'; sleep 30"]))
        process = self.start_command()
        self.wait_for_file(started)
        os.killpg(process.pid, signal.SIGINT)
        text = self.assert_interrupted(process)
        self.assertIn("Attempts: 1 of 3.", text)
        self.assertNotIn("Log:", text)
        group = int(pid.read_text(encoding="utf-8"))
        self.wait_for(lambda: not group_alive(group), "the end of the prepared command")
        self.assertEqual(self.waits, [])

    def test_ctrl_c_twice_in_a_row_still_ends_with_the_notice(self) -> None:
        started = self.root / "started.txt"
        self.declare(declaration([f"trap '' TERM; echo started > '{started}'; sleep 30"]))
        process = self.start_command()
        self.wait_for_file(started)
        os.killpg(process.pid, signal.SIGINT)
        time.sleep(0.5)
        os.killpg(process.pid, signal.SIGINT)
        self.assert_interrupted(process)

    def test_ctrl_c_in_a_wait_ends_the_wait_and_writes_the_notice(self) -> None:
        self.declare(declaration(["echo broken; exit 3"]))
        process = self.start_command()
        self.wait_for_line("attempt 2 of 3 in 5 seconds")
        started = time.monotonic()
        os.killpg(process.pid, signal.SIGINT)
        text = self.assert_interrupted(process)
        self.assertLess(time.monotonic() - started, 4, "Ctrl-C did not end the 5 second wait")
        self.assertIn("Attempts: 1 of 3.", text)

    def test_notice_path_is_absolute_for_a_relative_store(self) -> None:
        self.assertTrue(session_prepare.notice_path(Path("relative-store"), self.repo).is_absolute())


if __name__ == "__main__":
    unittest.main()
