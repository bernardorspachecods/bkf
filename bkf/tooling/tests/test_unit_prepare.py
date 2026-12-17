import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

TOOLING_DIR = pathlib.Path(__file__).resolve().parents[1]


def _wait_until(condition, seconds=10):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


def _read_pid(path):
    try:
        return int(path.read_text())
    except (OSError, ValueError):
        return None


def _process_exists(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _stop_process(process):
    if process.poll() is None:
        process.kill()
    process.communicate()


def _kill_leftovers(pid_files):
    for path in pid_files:
        pid = _read_pid(path)
        if pid is None:
            continue
        for kill in (os.killpg, os.kill):
            try:
                kill(pid, signal.SIGKILL)
            except OSError:
                pass


class PrepareCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.tree = self.root / "tree"
        self.tree.mkdir()
        self.run = self.root / "run"
        self.run.mkdir()
        subprocess.run(["git", "-C", str(self.repo), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.email", "test@example.com"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "config", "user.name", "Test"], check=True)
        (self.repo / "README").write_text("r\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-qm", "init"], check=True)

    def tearDown(self):
        self.temp.cleanup()

    def commit_declaration(self, text):
        (self.repo / "bkf.json").write_text(text, encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-qm", "declare"], check=True)

    def declare_document(self, document):
        self.commit_declaration(json.dumps(document))

    def declare_section(self, section):
        self.declare_document({"worktree": section})

    def declare(self, commands):
        self.declare_section({"prepare": commands})

    def environment(self):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(TOOLING_DIR)
        return env

    def prepare_command(self, *arguments):
        return [sys.executable, "-m", "unit_prepare"] + list(arguments)

    def run_unit_prepare(self, *arguments, stdin=None):
        return subprocess.run(
            self.prepare_command(*arguments),
            cwd=str(TOOLING_DIR), env=self.environment(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            input=stdin,
        )

    def prepare_arguments(self, *options):
        return [
            "prepare", "--run", str(self.run), "--repo", str(self.repo), "--tree", str(self.tree),
        ] + list(options)

    def run_cli(self, *options, stdin=None):
        return self.run_unit_prepare(*self.prepare_arguments(*options), stdin=stdin)

    def test_prepare_runs_declared_command_and_prints_note(self):
        self.declare(["echo prepared > marker.txt"])
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.tree / "marker.txt").read_text(), "prepared\n")
        self.assertIn(b"worktree.prepare: 1 command(s) passed", result.stdout)

    def test_prepare_failure_returns_one_and_prints_the_error(self):
        self.declare(["exit 7"])
        result = self.run_cli()
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"preparing the worktree failed", result.stderr)

    def test_without_launch_a_true_launch_changes_nothing(self):
        (self.repo / "secret.env").write_text("from checkout\n", encoding="utf-8")
        self.declare_section({"copy": ["secret.env"], "prepare": ["echo prepared > marker.txt"], "launch": True})
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.tree / "secret.env").read_text(), "from checkout\n")
        self.assertEqual((self.tree / "marker.txt").read_text(), "prepared\n")
        self.assertIn(b"worktree.copy: secret.env", result.stdout)
        self.assertNotIn(b"$ ", result.stdout)

    def test_launch_copies_nothing_even_over_a_changed_target_or_an_invalid_path(self):
        (self.repo / "secret.env").write_text("from checkout\n", encoding="utf-8")
        self.declare_section({
            "copy": ["secret.env", "../outside"], "prepare": ["echo prepared > marker.txt"], "launch": True,
        })
        (self.tree / "secret.env").write_text("changed in the tree\n", encoding="utf-8")
        result = self.run_cli("--launch")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.tree / "secret.env").read_text(), "changed in the tree\n")
        self.assertEqual((self.tree / "marker.txt").read_text(), "prepared\n")
        self.assertIn(
            b"worktree.copy is applied only by bkf unit worktree, so this folder did not get: secret.env, ../outside\n",
            result.stdout,
        )

    def test_launch_without_a_launch_key_runs_the_commands(self):
        self.declare_section({"prepare": ["echo prepared > marker.txt"]})
        result = self.run_cli("--launch")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.tree / "marker.txt").read_text(), "prepared\n")
        self.assertIn(b"$ echo prepared > marker.txt\n", result.stdout)

    def test_launch_with_copy_only_prints_the_copy_line_and_runs_nothing(self):
        (self.repo / "secret.env").write_text("from checkout\n", encoding="utf-8")
        for section in ({"copy": ["secret.env"], "prepare": []}, {"copy": ["secret.env"]}):
            with self.subTest(section=section):
                self.declare_section(section)
                result = self.run_cli("--launch")
                self.assertEqual((result.returncode, result.stderr), (0, b""))
                self.assertEqual(
                    result.stdout,
                    b"worktree.copy is applied only by bkf unit worktree, so this folder did not get: secret.env\n",
                )
                self.assertFalse((self.tree / "secret.env").exists())

    def test_launch_prints_no_copy_line_when_copy_is_empty_or_absent(self):
        for section in ({"copy": [], "prepare": ["echo prepared > marker.txt"]}, {"prepare": ["true"]}):
            with self.subTest(section=section):
                self.declare_section(section)
                result = self.run_cli("--launch")
                self.assertNotIn(b"worktree.copy", result.stdout)

    def test_launch_prints_nothing_and_runs_nothing_when_launch_is_false(self):
        (self.repo / "secret.env").write_text("from checkout\n", encoding="utf-8")
        sections = (
            {"prepare": ["echo prepared > marker.txt"], "launch": False},
            {"copy": ["secret.env"], "prepare": ["echo prepared > marker.txt"], "launch": False},
            {"copy": ["secret.env"], "launch": False},
        )
        for section in sections:
            with self.subTest(section=section):
                self.declare_section(section)
                result = self.run_cli("--launch")
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
                self.assertFalse((self.tree / "marker.txt").exists())
                self.assertFalse((self.tree / "secret.env").exists())

    def test_launch_prints_nothing_and_runs_nothing_with_no_commands_and_no_copy(self):
        for section in ({"prepare": [], "launch": True}, {"prepare": []}, {"copy": []}):
            with self.subTest(section=section):
                self.declare_section(section)
                result = self.run_cli("--launch")
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))

    def test_launch_with_no_declaration_at_head_prints_nothing(self):
        result = self.run_cli("--launch")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))

    def test_launch_prints_each_command_before_it_runs_and_runs_it_unchanged(self):
        command = r'''printf '%s\n' "two  words" '$HOME' > "out file.txt"'''
        self.declare_section({"prepare": ["echo start", command], "launch": True})
        result = self.run_cli("--launch")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(("$ echo start\n$ " + command + "\n").encode(), result.stdout)
        self.assertEqual((self.tree / "out file.txt").read_text(), "two  words\n$HOME\n")

    def test_launch_shows_a_slow_command_before_it_ends(self):
        self.declare_section({"prepare": ["sleep 3; echo done > done.txt"], "launch": True})
        process = subprocess.Popen(
            self.prepare_command(*self.prepare_arguments("--launch")),
            cwd=str(TOOLING_DIR), env=self.environment(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.addCleanup(_stop_process, process)
        first_line = process.stdout.readline()
        self.assertEqual(first_line, b"$ sleep 3; echo done > done.txt\n")
        self.assertIsNone(process.poll(), "the command had already ended when its line was read")
        self.assertFalse((self.tree / "done.txt").exists())
        process.communicate(timeout=60)
        self.assertEqual(process.returncode, 0)

    def test_launch_gives_a_command_end_of_file_on_standard_input(self):
        self.declare_section({"prepare": ["cat > stdin.txt"], "launch": True})
        result = self.run_cli("--launch", stdin=b"not for the command\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.tree / "stdin.txt").read_text(), "")

    def test_launch_failure_returns_one_after_printing_the_command(self):
        self.declare_section({"prepare": ["exit 7"], "launch": True})
        result = self.run_cli("--launch")
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"$ exit 7\n", result.stdout)
        self.assertIn(b"preparing the worktree failed", result.stderr)

    def test_a_launch_that_is_not_a_boolean_is_an_error_for_every_caller(self):
        for value in (1, 0, "true", None, [True]):
            with self.subTest(value=value):
                self.declare_section({"prepare": ["echo prepared > marker.txt"], "launch": value})
                for options in ((), ("--launch",)):
                    result = self.run_cli(*options)
                    self.assertEqual(result.returncode, 1, options)
                    self.assertIn(b"worktree.launch must be true or false", result.stderr)
                    self.assertFalse((self.tree / "marker.txt").exists())
                result = self.run_unit_prepare("launch-declared", "--repo", str(self.repo))
                self.assertEqual((result.returncode, result.stdout), (2, b""))
                self.assertIn(b"worktree.launch must be true or false", result.stderr)

    def test_launch_declared_exits_zero_when_launch_is_absent_or_true_and_something_is_listed(self):
        documents = (
            {"worktree": {"prepare": ["echo prepared"]}},
            {"worktree": {"prepare": ["echo prepared"], "launch": True}},
            {"worktree": {"copy": ["secret.env"]}},
            {"worktree": {"copy": ["secret.env"], "prepare": [], "launch": True}},
        )
        for document in documents:
            with self.subTest(document=document):
                self.declare_document(document)
                result = self.run_unit_prepare("launch-declared", "--repo", str(self.repo))
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))

    def test_launch_declared_exits_three_with_no_output_when_not_declared(self):
        result = self.run_unit_prepare("launch-declared", "--repo", str(self.repo))
        self.assertEqual((result.returncode, result.stdout, result.stderr), (3, b"", b""))
        documents = (
            {"worktree": {"prepare": ["echo prepared"], "launch": False}},
            {"worktree": {"copy": ["secret.env"], "prepare": ["echo prepared"], "launch": False}},
            {"worktree": {"prepare": [], "launch": True}},
            {"worktree": {"prepare": [], "copy": []}},
            {"bridge": {"pnpmScripts": []}},
        )
        for document in documents:
            with self.subTest(document=document):
                self.declare_document(document)
                result = self.run_unit_prepare("launch-declared", "--repo", str(self.repo))
                self.assertEqual((result.returncode, result.stdout, result.stderr), (3, b"", b""))

    def test_launch_declared_exits_two_for_a_declaration_that_is_not_valid(self):
        self.commit_declaration("{not json")
        result = self.run_unit_prepare("launch-declared", "--repo", str(self.repo))
        self.assertEqual((result.returncode, result.stdout), (2, b""))
        self.assertIn(b"is not valid JSON", result.stderr)

    def test_launch_declared_exits_two_when_the_folder_is_not_a_repository(self):
        folder = self.root / "plain"
        folder.mkdir()
        result = self.run_unit_prepare("launch-declared", "--repo", str(folder))
        self.assertEqual((result.returncode, result.stdout), (2, b""))
        self.assertIn(b"cannot read HEAD", result.stderr)

    def test_launch_declared_exits_two_when_the_repository_has_no_commit(self):
        empty = self.root / "empty"
        subprocess.run(["git", "init", "-q", str(empty)], check=True)
        result = self.run_unit_prepare("launch-declared", "--repo", str(empty))
        self.assertEqual((result.returncode, result.stdout), (2, b""))
        self.assertIn(b"cannot read HEAD", result.stderr)

    def test_launch_in_a_folder_that_is_not_a_repository_fails_with_one(self):
        folder = self.root / "plain"
        folder.mkdir()
        result = self.run_unit_prepare(
            "prepare", "--run", str(self.run), "--repo", str(folder), "--tree", str(self.tree), "--launch",
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"cannot read HEAD", result.stderr)

    def assert_signal_ends_prepare(self, signum):
        pid_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, pid_dir, True)
        parent_file = pathlib.Path(pid_dir) / "parent.pid"
        child_file = pathlib.Path(pid_dir) / "child.pid"
        self.addCleanup(_kill_leftovers, [parent_file, child_file])
        self.declare(["echo $$ > {parent}; sleep 300 & echo $! > {child}; wait".format(
            parent=parent_file, child=child_file
        )])
        env = os.environ.copy()
        env["PYTHONPATH"] = str(TOOLING_DIR)
        process = subprocess.Popen(
            [
                sys.executable, "-m", "unit_prepare", "prepare", "--run", str(self.run),
                "--repo", str(self.repo), "--tree", str(self.tree), "--timeout", "60",
            ],
            cwd=str(TOOLING_DIR), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True,
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        )
        self.addCleanup(_stop_process, process)
        self.assertTrue(_wait_until(lambda: _read_pid(child_file) is not None), "the command did not start")
        parent, child = _read_pid(parent_file), _read_pid(child_file)

        process.send_signal(signum)
        _, stderr = process.communicate(timeout=30)

        self.assertEqual(process.returncode, 128 + signum)
        self.assertNotIn(b"Traceback", stderr)
        self.assertTrue(_wait_until(lambda: not _process_exists(parent)), "command shell is still alive")
        self.assertTrue(_wait_until(lambda: not _process_exists(child)), "background child is still alive")

    def test_sigint_ends_the_prepare_command_group_and_exits_with_130(self):
        self.assert_signal_ends_prepare(signal.SIGINT)

    def test_sigterm_ends_the_prepare_command_group_and_exits_with_143(self):
        self.assert_signal_ends_prepare(signal.SIGTERM)

    def test_sighup_ends_the_prepare_command_group_and_exits_with_129(self):
        self.assert_signal_ends_prepare(signal.SIGHUP)


if __name__ == "__main__":
    unittest.main()
