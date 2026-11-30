import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from harness import cli
from harness.gate import gate_commands, run_gate


PROJECT = Path(__file__).resolve().parents[1]


class GateCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cwd = self.root / "work"
        self.cwd.mkdir()

    def run_cli(self, out, *commands, timeout="5", notes=()):
        args = [
            sys.executable,
            "-m",
            "harness",
            "gate",
            "run",
            "--cwd",
            str(self.cwd),
            "--timeout",
            str(timeout),
            "--out",
            str(out),
        ]
        for note in notes:
            args.extend(["--note", note])
        args.append("--")
        args.extend(commands)
        env = os.environ.copy()
        env["PYTHONPATH"] = str(PROJECT)
        return subprocess.run(args, cwd=str(PROJECT), env=env, text=True, capture_output=True)

    def test_green_exact_markdown_json_working_directory_and_closed_stdin(self):
        out = self.root / "output"
        command = "pwd; if read -r value; then echo stdin-open; else echo stdin-closed; fi"
        result = self.run_cli(out, command, notes=("first note", "second note"))

        self.assertEqual(result.returncode, 0, result.stderr)
        log = "\n".join([str(self.cwd.resolve()), "stdin-closed", ""])
        self.assertEqual((out / "gate-1.log").read_text(), log)
        expected = (
            "# Gate\n\n"
            "The harness ran these commands in {cwd}, outside any agent.\n"
            "first note\n"
            "second note\n\n"
            "Result: all green (1 commands).\n\n"
            "### `{command}`\n\n"
            "exit code: 0\n\n"
            "~~~~\n"
            "{log}"
            "~~~~\n"
        ).format(cwd=self.cwd, command=command, log=log)
        self.assertEqual((out / "gate.md").read_text(), expected)
        data = json.loads((out / "gate.json").read_text())
        self.assertEqual(data["cwd"], str(self.cwd))
        self.assertEqual(data["timeout"], 5.0)
        self.assertEqual(data["red"], 0)
        self.assertEqual(
            {key: value for key, value in data["commands"][0].items() if key != "seconds"},
            {
                "command": command,
                "exit_code": 0,
                "timed_out": False,
                "log": "gate-1.log",
            },
        )
        seconds = data["commands"][0]["seconds"]
        self.assertIsInstance(seconds, (int, float))
        self.assertGreaterEqual(seconds, 0)

    def test_red_preserves_code_tail_and_runs_later_command(self):
        out = self.root / "red"
        first = "echo before; echo failed >&2; exit 7"
        result = self.run_cli(out, first, "echo after")

        self.assertEqual(result.returncode, 1)
        self.assertEqual((out / "gate-1.log").read_text(), "before\nfailed\n")
        self.assertEqual((out / "gate-2.log").read_text(), "after\n")
        self.assertEqual(
            (out / "gate.md").read_text(),
            "# Gate\n\n"
            "The harness ran these commands in {cwd}, outside any agent.\n\n"
            "Result: RED, 1 of 2 commands failed. A reviewer cannot override a red result.\n\n"
            "### `{first}`\n\n"
            "exit code: 7\n\n"
            "~~~~\n"
            "before\nfailed\n"
            "~~~~\n\n"
            "### `echo after`\n\n"
            "exit code: 0\n\n"
            "~~~~\n"
            "after\n"
            "~~~~\n".format(cwd=self.cwd, first=first),
        )
        data = json.loads((out / "gate.json").read_text())
        self.assertEqual([entry["exit_code"] for entry in data["commands"]], [7, 0])
        self.assertEqual(data["red"], 1)

    def test_markdown_closing_fence_starts_after_unterminated_log_output(self):
        out = self.root / "unterminated"
        result = self.run_cli(out, "printf x")

        self.assertEqual(result.returncode, 0)
        self.assertEqual(
            (out / "gate.md").read_text(),
            "# Gate\n\n"
            "The harness ran these commands in {cwd}, outside any agent.\n\n"
            "Result: all green (1 commands).\n\n"
            "### `printf x`\n\n"
            "exit code: 0\n\n"
            "~~~~\n"
            "x\n"
            "~~~~\n".format(cwd=self.cwd),
        )

    def test_log_keeps_all_output_but_markdown_has_only_last_100_lines(self):
        out = self.root / "tail"
        command = "seq 1 105"
        result = self.run_cli(out, command)

        self.assertEqual(result.returncode, 0)
        self.assertEqual(len((out / "gate-1.log").read_text().splitlines()), 105)
        markdown = (out / "gate.md").read_text()
        tail = markdown.split("~~~~\n", 1)[1].rsplit("\n~~~~", 1)[0].splitlines()
        self.assertEqual(len(tail), 100)
        self.assertEqual(tail[0], "6")
        self.assertEqual(tail[-1], "105")
        self.assertTrue(markdown.endswith("\n~~~~\n"))

    def test_no_commands_is_a_gap_and_passes(self):
        out = self.root / "empty"
        result = self.run_cli(out)

        self.assertEqual(result.returncode, 0)
        self.assertEqual(
            (out / "gate.md").read_text(),
            "# Gate\n\nThe harness ran these commands in {cwd}, outside any agent.\n"
            "No gate commands were given, so no checks were run. This is a gap, not a pass.\n".format(
                cwd=self.cwd
            ),
        )
        data = json.loads((out / "gate.json").read_text())
        self.assertEqual(data["commands"], [])
        self.assertEqual(data["red"], 0)

    def test_non_finite_timeout_is_a_usage_error(self):
        out = self.root / "invalid-timeout"
        result = self.run_cli(out, "true", timeout="nan")

        self.assertEqual(result.returncode, 2)
        self.assertIn("--timeout must be a finite number greater than zero", result.stderr)
        self.assertFalse(out.exists())

    def test_timeout_kills_background_process_group_and_records_124(self):
        out = self.root / "timeout"
        child_pid_file = self.root / "child.pid"
        command = "sleep 30 & echo $! > {pidfile}; wait".format(pidfile=child_pid_file)
        result = self.run_cli(out, command, timeout="1")

        self.assertEqual(result.returncode, 1)
        child_pid = int(child_pid_file.read_text())
        self.assertFalse(_process_exists(child_pid), "timed-out background child is still alive")
        data = json.loads((out / "gate.json").read_text())
        entry = data["commands"][0]
        self.assertEqual(entry["exit_code"], 124)
        self.assertTrue(entry["timed_out"])
        self.assertEqual(
            (out / "gate.md").read_text(),
            "# Gate\n\n"
            "The harness ran these commands in {cwd}, outside any agent.\n\n"
            "Result: RED, 1 of 1 commands failed. A reviewer cannot override a red result.\n\n"
            "### `{command}`\n\n"
            "exit code: 124 (timed out after 1 seconds)\n\n"
            "~~~~\n~~~~\n".format(cwd=self.cwd, command=command),
        )

    def test_timeout_sends_term_to_background_child_before_escalation(self):
        out = self.root / "term-trap-child"
        marker_file = self.root / "term-received"
        marker = shlex.quote(str(marker_file))
        command = (
            "bash -c 'trap \"printf term > {marker}; exit 0\" TERM; "
            "while :; do sleep 0.1; done' & wait"
        ).format(marker=marker)

        result = self.run_cli(out, command, timeout="1")

        self.assertEqual(result.returncode, 1)
        self.assertTrue(
            marker_file.exists(),
            "background child did not handle SIGTERM before the SIGKILL escalation",
        )
        data = json.loads((out / "gate.json").read_text())
        self.assertEqual(data["commands"][0]["exit_code"], 124)
        self.assertTrue(data["commands"][0]["timed_out"])

    def test_timeout_reaps_shell_without_waiting_for_the_full_grace_period(self):
        out = self.root / "timeout-reaps-shell"
        result = self.run_cli(out, "sleep 30", timeout="1")

        self.assertEqual(result.returncode, 1)
        data = json.loads((out / "gate.json").read_text())
        entry = data["commands"][0]
        self.assertEqual(entry["exit_code"], 124)
        self.assertTrue(entry["timed_out"])
        self.assertLess(entry["seconds"] - 1.0, 1.5)

    def test_timeout_kills_child_that_ignores_term_after_escalation(self):
        out = self.root / "term-ignoring-child"
        child_pid_file = self.root / "term-ignoring-child.pid"
        process_group_file = self.root / "term-ignoring-child.pgid"
        command = (
            "echo $$ > {pgidfile}; "
            "bash -c 'trap \"\" TERM; echo $$ > {pidfile}; exec sleep 30' & wait"
        ).format(pgidfile=process_group_file, pidfile=child_pid_file)

        result = self.run_cli(out, command, timeout="1")

        self.assertEqual(result.returncode, 1)
        child_pid = int(child_pid_file.read_text())
        process_group = int(process_group_file.read_text())
        self.assertFalse(_process_exists(child_pid), "SIGTERM-ignoring child is still alive")
        self.assertFalse(_process_group_exists(process_group), "timed-out process group is still alive")
        data = json.loads((out / "gate.json").read_text())
        entry = data["commands"][0]
        self.assertEqual(entry["exit_code"], 124)
        self.assertTrue(entry["timed_out"])
        self.assertGreaterEqual(entry["seconds"], 2.9)

    def test_completed_shell_does_not_leave_its_background_child(self):
        out = self.root / "background"
        child_pid_file = self.root / "background-child.pid"
        command = "sleep 30 & echo $! > {pidfile}".format(pidfile=child_pid_file)

        result = self.run_cli(out, command)

        self.assertEqual(result.returncode, 0)
        child_pid = int(child_pid_file.read_text())
        self.assertFalse(_process_exists(child_pid), "completed command left a background child alive")


def _process_exists(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _process_group_exists(process_group):
    try:
        os.killpg(process_group, 0)
    except OSError:
        return False
    return True


def _wait_until(condition, seconds=10):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


def _read_pid(path):
    try:
        return int(Path(path).read_text())
    except (OSError, ValueError):
        return None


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


class GateInterruptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cwd = self.root / "work"
        self.cwd.mkdir()

    def pid_files(self, name):
        files = (self.root / (name + ".parent.pid"), self.root / (name + ".child.pid"))
        self.addCleanup(_kill_leftovers, files)
        return files

    def start_cli(self, out, command):
        args = [
            sys.executable, "-m", "harness", "gate", "run",
            "--cwd", str(self.cwd), "--timeout", "60", "--out", str(out), "--", command,
        ]
        env = os.environ.copy()
        env["PYTHONPATH"] = str(PROJECT)
        process = subprocess.Popen(
            args, cwd=str(PROJECT), env=env, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
        )
        self.addCleanup(_stop_process, process)
        return process

    def assert_signal_ends_command(self, signum):
        parent_file, child_file = self.pid_files("signal-{0}".format(signum))
        command = "echo $$ > {parent}; sleep 300 & echo $! > {child}; wait".format(
            parent=parent_file, child=child_file
        )
        process = self.start_cli(self.root / "out-{0}".format(signum), command)
        self.assertTrue(_wait_until(lambda: _read_pid(child_file) is not None), "the command did not start")
        parent, child = _read_pid(parent_file), _read_pid(child_file)

        process.send_signal(signum)
        _, stderr = process.communicate(timeout=30)

        self.assertEqual(process.returncode, 128 + signum)
        self.assertNotIn("Traceback", stderr)
        self.assertTrue(_wait_until(lambda: not _process_exists(parent)), "command shell is still alive")
        self.assertTrue(_wait_until(lambda: not _process_exists(child)), "background child is still alive")

    def test_sigint_ends_the_command_group_and_exits_with_130(self):
        self.assert_signal_ends_command(signal.SIGINT)

    def test_sigterm_ends_the_command_group_and_exits_with_143(self):
        self.assert_signal_ends_command(signal.SIGTERM)

    def test_sighup_ends_the_command_group_and_exits_with_129(self):
        self.assert_signal_ends_command(signal.SIGHUP)

    def test_second_sigint_does_not_cut_the_cleanup_short(self):
        parent_file, child_file = self.pid_files("second-sigint")
        command = "trap '' TERM; echo $$ > {parent}; sleep 300 & echo $! > {child}; wait".format(
            parent=parent_file, child=child_file
        )
        process = self.start_cli(self.root / "second-sigint", command)
        self.assertTrue(_wait_until(lambda: _read_pid(child_file) is not None), "the command did not start")
        parent, child = _read_pid(parent_file), _read_pid(child_file)

        # The command ignores TERM, so the cleanup waits its grace period; the second signal lands inside it.
        process.send_signal(signal.SIGINT)
        time.sleep(0.3)
        process.send_signal(signal.SIGINT)
        _, stderr = process.communicate(timeout=30)

        self.assertEqual(process.returncode, 128 + signal.SIGINT)
        self.assertNotIn("Traceback", stderr)
        self.assertTrue(_wait_until(lambda: not _process_exists(parent)), "command shell is still alive")
        self.assertTrue(_wait_until(lambda: not _process_exists(child)), "TERM-ignoring child is still alive")

    def test_sigint_during_the_cleanup_of_a_finished_command_ends_its_leftover_child(self):
        parent_file, child_file = self.pid_files("finished-leftover")
        command = "trap '' TERM; echo $$ > {parent}; sleep 300 & echo $! > {child}".format(
            parent=parent_file, child=child_file
        )
        process = self.start_cli(self.root / "finished-leftover", command)
        self.assertTrue(_wait_until(lambda: _read_pid(child_file) is not None), "the command did not start")
        parent, child = _read_pid(parent_file), _read_pid(child_file)
        # The command has ended and been reaped once its shell is gone; the cleanup then waits for the child.
        self.assertTrue(_wait_until(lambda: not _process_exists(parent)), "command shell did not end")

        process.send_signal(signal.SIGINT)
        _, stderr = process.communicate(timeout=30)

        self.assertEqual(process.returncode, 128 + signal.SIGINT)
        self.assertNotIn("Traceback", stderr)
        self.assertTrue(_wait_until(lambda: not _process_exists(child)), "TERM-ignoring child is still alive")

    def test_keyboard_interrupt_in_run_gate_ends_the_command_and_is_raised_again(self):
        parent_file, child_file = self.pid_files("in-process")
        command = "echo $$ > {parent}; sleep 300 & echo $! > {child}; wait".format(
            parent=parent_file, child=child_file
        )
        real_wait = subprocess.Popen.wait
        started = []

        def interrupt_first_wait(process, timeout=None):
            if started:
                return real_wait(process, timeout)
            started.append(process.pid)
            self.assertTrue(_wait_until(lambda: _read_pid(child_file) is not None), "the command did not start")
            raise KeyboardInterrupt

        with mock.patch.object(subprocess.Popen, "wait", interrupt_first_wait):
            with self.assertRaises(KeyboardInterrupt):
                run_gate(str(self.cwd), 60, str(self.root / "in-process"), [command])

        child = _read_pid(child_file)
        self.assertTrue(_wait_until(lambda: not _process_group_exists(started[0])), "command group is still alive")
        self.assertTrue(_wait_until(lambda: not _process_exists(child)), "background child is still alive")

    def assert_inherited_ignore_keeps_command_running(self, signum):
        parent_file, child_file = self.pid_files("inherited-{0}".format(signum))
        started = self.root / "started-{0}".format(signum)
        go = self.root / "go-{0}".format(signum)
        command = "echo $$ > {parent}; touch {started}; until [ -e {go} ]; do sleep 0.05; done".format(
            parent=parent_file, started=started, go=go
        )
        out = self.root / "inherited-{0}".format(signum)
        args = [
            sys.executable, "-m", "harness", "gate", "run",
            "--cwd", str(self.cwd), "--timeout", "60", "--out", str(out), "--", command,
        ]
        env = os.environ.copy()
        env["PYTHONPATH"] = str(PROJECT)
        process = subprocess.Popen(
            args, cwd=str(PROJECT), env=env, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
            preexec_fn=lambda: signal.signal(signum, signal.SIG_IGN),
        )
        self.addCleanup(_stop_process, process)
        self.assertTrue(_wait_until(started.exists), "the command did not start")

        # The command is running, so the CLI has already decided what to do with the signal.
        process.send_signal(signum)
        go.touch()
        _, stderr = process.communicate(timeout=30)

        self.assertEqual(process.returncode, 0, stderr)
        self.assertEqual(json.loads((out / "gate.json").read_text())["red"], 0)

    def test_sighup_ignored_when_started_does_not_stop_gate_run(self):
        self.assert_inherited_ignore_keeps_command_running(signal.SIGHUP)

    def test_sigint_ignored_when_started_does_not_stop_gate_run(self):
        self.assert_inherited_ignore_keeps_command_running(signal.SIGINT)

    def test_main_restores_the_signal_handlers_it_installed(self):
        stop_signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        before = [signal.getsignal(signum) for signum in stop_signals]
        result = cli.main([
            "gate", "run", "--cwd", str(self.cwd), "--timeout", "5",
            "--out", str(self.root / "restored"), "--", "true",
        ])

        self.assertEqual(result, 0)
        self.assertEqual([signal.getsignal(signum) for signum in stop_signals], before)


class GateCommandsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def brief(self, name, text):
        path = self.root / name
        path.write_text(text, encoding="utf-8", newline="")
        return str(path)

    def test_reads_gate_fences_in_order_skipping_comments_untagged_and_duplicates(self):
        first = self.brief(
            "first.md",
            "```text\nignored\n```\n```gate\n  alpha  \n\n# skip\nbeta\n```\n```gate\nalpha\ngamma\n```\n",
        )
        second = self.brief("second.md", "```gate\ndelta\n```\n")
        self.assertEqual(gate_commands([first, second]), ["alpha", "beta", "gamma", "delta"])

    def test_tag_selects_another_fence_and_only_exact_tag_lines_open_one(self):
        brief = self.brief(
            "tags.md",
            "```premise\nfact\n```\n```gate\ncheck\n```\n```gated\nnot a gate\n```\n",
        )
        self.assertEqual(gate_commands([brief], "premise"), ["fact"])
        self.assertEqual(gate_commands([brief]), ["check"])

    def test_brief_without_fences_gives_an_empty_list(self):
        self.assertEqual(gate_commands([self.brief("none.md", "no fences here\n")]), [])


if __name__ == "__main__":
    unittest.main()
