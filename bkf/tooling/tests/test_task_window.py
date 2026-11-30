"""Tests task_window: the window option that names a task, read and written by pane, never without one."""

from __future__ import annotations

import shutil
import unittest
from unittest.mock import patch

import task_tmux
import task_window
from task_tmux import Result
from throwaway_tmux import ThrowawayTmux


class Recorder:
    """A runner that records every call and answers with a fixed result."""

    def __init__(self, result: Result = Result(0, "", "")) -> None:
        self.calls: list[list[str]] = []
        self.result = result

    def __call__(self, args, stdin=None) -> Result:
        self.calls.append(list(args))
        return self.result


class PaneRules(unittest.TestCase):
    def test_only_a_pane_id_counts_as_a_pane(self) -> None:
        self.assertEqual(task_window.pane_of({"TMUX_PANE": "%12"}), "%12")
        for value in ("", "12", "%", "%1;kill", "@3", "%1 ", " %1"):
            self.assertIsNone(task_window.pane_of({"TMUX_PANE": value}), value)
        self.assertIsNone(task_window.pane_of({}))

    def test_without_a_pane_no_tmux_call_is_made_and_no_task_is_read(self) -> None:
        runner = Recorder()
        self.assertIsNone(task_window.current_task({}, runner))
        self.assertIsNone(task_window.read_default_title({}, runner))
        with self.assertRaises(task_window.WindowError):
            task_window.require_task(None, {}, runner)
        with self.assertRaises(task_window.WindowError):
            task_window.where({}, runner)
        with self.assertRaises(task_window.WindowError):
            task_window.clear_default_title({}, runner)
        self.assertEqual(runner.calls, [])

    def test_a_given_id_needs_no_window(self) -> None:
        runner = Recorder()
        self.assertEqual(task_window.require_task("t20260101-000000-abcd", {}, runner), "t20260101-000000-abcd")
        self.assertEqual(runner.calls, [])

    def test_every_call_targets_the_pane_and_the_option_names_the_task(self) -> None:
        runner = Recorder(Result(0, "t20260101-000000-abcd\n", ""))
        environ = {"TMUX_PANE": "%4", "BKF_TMUX_SOCKET": "sock-x"}
        self.assertEqual(task_window.current_task(environ, runner), "t20260101-000000-abcd")
        task_window.set_task("%4", "t20260101-000000-abcd", environ, runner)
        self.assertEqual(runner.calls[0], ["tmux", "-L", "sock-x", "show-options", "-wqv", "-t", "%4", "@bkf_task"])
        self.assertEqual(runner.calls[1], ["tmux", "-L", "sock-x", "set-option", "-w", "-t", "%4", "@bkf_task",
                                           "t20260101-000000-abcd"])
        for call in runner.calls:
            self.assertIn("-t", call)

    def test_an_option_that_is_not_a_task_id_names_no_task(self) -> None:
        self.assertIsNone(task_window.current_task({"TMUX_PANE": "%4"}, Recorder(Result(0, "../x\n", ""))))
        self.assertIsNone(task_window.current_task({"TMUX_PANE": "%4"}, Recorder(Result(0, "", ""))))

    def test_the_live_task_is_the_tagged_task_only_while_it_exists(self) -> None:
        import tempfile
        from pathlib import Path

        import task_store as store_module

        with tempfile.TemporaryDirectory() as directory:
            store = Path(directory) / "tasks"
            task = store_module.create(store, repo="/repo", title="t").id
            environ = {"TMUX_PANE": "%4"}
            self.assertEqual(task_window.live_task(store, environ, Recorder(Result(0, task + "\n", ""))), task)
            gone = Recorder(Result(0, "t20990101-000000-dead\n", ""))
            self.assertIsNone(task_window.live_task(store, environ, gone))
            self.assertIsNone(task_window.live_task(store, environ, Recorder(Result(1, "", "no server"))))
            self.assertIsNone(task_window.live_task(store, {}, Recorder()))

    def test_the_tag_command_sets_the_option_on_the_windows_own_pane(self) -> None:
        self.assertEqual(task_window.tag_command("t20260101-000000-abcd", {"BKF_TMUX_SOCKET": "sock x"}),
                         "tmux -L 'sock x' set-option -w -t \"$TMUX_PANE\" @bkf_task t20260101-000000-abcd")
        self.assertEqual(task_window.tag_command("t20260101-000000-abcd", {}),
                         "tmux set-option -w -t \"$TMUX_PANE\" @bkf_task t20260101-000000-abcd")
        with self.assertRaises(task_window.WindowError):
            task_window.tag_command("../x", {})

    def test_a_failing_tmux_call_is_a_window_error_not_an_empty_answer(self) -> None:
        with self.assertRaises(task_window.WindowError):
            task_window.current_task({"TMUX_PANE": "%4"}, Recorder(Result(1, "", "no server running")))

    def test_set_task_refuses_an_invalid_id_before_tmux(self) -> None:
        runner = Recorder()
        with self.assertRaises(task_window.WindowError):
            task_window.set_task("%4", "../escape", {}, runner)
        self.assertEqual(runner.calls, [])

    def test_where_reads_session_window_and_name(self) -> None:
        runner = Recorder(Result(0, "main\t@3\tAgentic work\n", ""))
        self.assertEqual(task_window.where({"TMUX_PANE": "%4"}, runner),
                         task_window.Where("main", "@3", "Agentic work"))


@unittest.skipUnless(shutil.which("tmux"), "tmux is not on PATH")
class RealWindowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmux = ThrowawayTmux()
        self.addCleanup(self.tmux.close)
        self.window, self.pane = self.tmux.new_window("/tmp", "first")
        self.other_window, self.other_pane = self.tmux.new_window("/tmp", "second")

    def test_a_tagged_window_names_its_task_and_a_new_window_names_none(self) -> None:
        environ = self.tmux.env_for(self.pane)
        self.assertIsNone(task_window.current_task(environ))
        task_window.set_task(self.pane, "t20260101-000000-abcd", environ)
        self.assertEqual(task_window.current_task(environ), "t20260101-000000-abcd")
        self.assertIsNone(task_window.current_task(self.tmux.env_for(self.other_pane)))

    def test_the_option_follows_the_window_when_it_moves_session(self) -> None:
        task_window.set_task(self.pane, "t20260101-000000-abcd", self.tmux.env_for(self.pane))
        self.tmux.run("new-session", "-d", "-s", "elsewhere", "sleep 600")
        self.tmux.run("move-window", "-s", self.window, "-t", "=elsewhere:")
        self.assertEqual(task_window.current_task(self.tmux.env_for(self.pane)), "t20260101-000000-abcd")

    def test_the_default_title_is_set_read_and_cleared(self) -> None:
        environ = self.tmux.env_for(self.pane)
        self.assertIsNone(task_window.read_default_title(environ))
        task_window.set_default_title(self.pane, "Agentic work", environ)
        self.assertEqual(task_window.read_default_title(environ), "Agentic work")
        task_window.clear_default_title(environ)
        self.assertIsNone(task_window.read_default_title(environ))

    def test_where_names_the_pane_window(self) -> None:
        where = task_window.where(self.tmux.env_for(self.pane))
        self.assertEqual((where.session, where.window_id, where.window_name), ("main", self.window, "first"))

    def test_no_tmux_call_reaches_the_server_without_a_pane(self) -> None:
        with patch.object(task_tmux, "default_runner", side_effect=AssertionError("tmux was called")):
            self.assertIsNone(task_window.current_task({**self.tmux.environ}))
            with self.assertRaises(task_window.WindowError):
                task_window.require_task(None, {**self.tmux.environ})


if __name__ == "__main__":
    unittest.main()
