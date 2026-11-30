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

HARNESS_DIR = pathlib.Path(__file__).resolve().parents[1]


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

    def tearDown(self):
        self.temp.cleanup()

    def declare(self, commands):
        (self.repo / ".plan-run.json").write_text(
            json.dumps({"worktree": {"prepare": commands}}), encoding="utf-8"
        )
        subprocess.run(["git", "-C", str(self.repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-qm", "declare"], check=True)

    def run_cli(self):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(HARNESS_DIR)
        return subprocess.run(
            [
                sys.executable, "-m", "harness", "prepare", "--run", str(self.run),
                "--repo", str(self.repo), "--tree", str(self.tree),
            ],
            cwd=str(HARNESS_DIR), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )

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
        env["PYTHONPATH"] = str(HARNESS_DIR)
        process = subprocess.Popen(
            [
                sys.executable, "-m", "harness", "prepare", "--run", str(self.run),
                "--repo", str(self.repo), "--tree", str(self.tree), "--timeout", "60",
            ],
            cwd=str(HARNESS_DIR), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True,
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
