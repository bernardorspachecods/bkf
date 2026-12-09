from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLING = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLING))
import pane_state

ENV = {"TMUX": "/tmp/tmux-501/default,123,0", "TMUX_PANE": "%3"}
PANE_PID = 50


def dead_pid() -> int:
    child = subprocess.Popen(["true"])
    child.wait()
    return child.pid


class CurrentPaneTest(unittest.TestCase):
    def test_reads_socket_server_pid_and_pane(self) -> None:
        self.assertEqual(pane_state.current_pane(ENV), ("/tmp/tmux-501/default", "123", "%3"))

    def test_none_when_tmux_or_pane_is_missing(self) -> None:
        self.assertIsNone(pane_state.current_pane({}))
        self.assertIsNone(pane_state.current_pane({"TMUX": ENV["TMUX"]}))
        self.assertIsNone(pane_state.current_pane({"TMUX_PANE": "%3"}))

    def test_none_when_tmux_has_fewer_than_three_parts(self) -> None:
        self.assertIsNone(pane_state.current_pane({"TMUX": "/tmp/tmux-501/default,123", "TMUX_PANE": "%3"}))
        self.assertIsNone(pane_state.current_pane({"TMUX": "garbage", "TMUX_PANE": "%3"}))

    def test_none_when_pane_does_not_match(self) -> None:
        for pane in ("3", "%x", "%3x", "%"):
            with self.subTest(pane=pane):
                self.assertIsNone(pane_state.current_pane({"TMUX": ENV["TMUX"], "TMUX_PANE": pane}))


class PaneKeyTest(unittest.TestCase):
    def test_sanitizes_and_keeps_full_value(self) -> None:
        self.assertEqual(pane_state.pane_key("/tmp/tmux-501/default", "123", "%3"),
                         "tmp_tmux_501_default_123_3")
        long_socket = "/tmp/" + "x" * 300
        self.assertIn("x" * 300, pane_state.pane_key(long_socket, "123", "%3"))

    def test_differs_when_only_server_pid_differs(self) -> None:
        first = pane_state.pane_key("/tmp/tmux-501/default", "123", "%3")
        second = pane_state.pane_key("/tmp/tmux-501/default", "456", "%3")
        self.assertNotEqual(first, second)


class StateFileTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "panes"
        self.key = "tmp_tmux_501_default_123_3"

    def test_write_then_read_returns_state(self) -> None:
        pane_state.write(self.key, "asking", os.getpid(), state_dir=self.dir)
        self.assertEqual(pane_state.read(self.key, state_dir=self.dir), "asking")
        stored = json.loads((self.dir / f"{self.key}.json").read_text(encoding="utf-8"))
        self.assertEqual(stored, {"state": "asking", "pid": os.getpid()})
        self.assertFalse((self.dir / f"{self.key}.json.tmp").exists())

    def test_read_none_when_absent(self) -> None:
        self.assertIsNone(pane_state.read(self.key, state_dir=self.dir))

    def test_read_none_when_malformed(self) -> None:
        self.dir.mkdir(parents=True)
        (self.dir / f"{self.key}.json").write_text("{not json", encoding="utf-8")
        self.assertIsNone(pane_state.read(self.key, state_dir=self.dir))
        (self.dir / f"{self.key}.json").write_text(json.dumps({"state": ["x"], "pid": os.getpid()}))
        self.assertIsNone(pane_state.read(self.key, state_dir=self.dir))

    def test_dead_pid_reads_none_and_is_removed(self) -> None:
        pane_state.write(self.key, "ready", dead_pid(), state_dir=self.dir)
        self.assertIsNone(pane_state.read(self.key, state_dir=self.dir))
        self.assertFalse((self.dir / f"{self.key}.json").exists())

    def test_permission_error_means_alive(self) -> None:
        pane_state.write(self.key, "ready", os.getpid(), state_dir=self.dir)
        with mock.patch("pane_state.os.kill", side_effect=PermissionError):
            self.assertEqual(pane_state.read(self.key, state_dir=self.dir), "ready")

    def test_write_never_raises(self) -> None:
        blocker = Path(self.tmp.name) / "file"
        blocker.write_text("x", encoding="utf-8")
        pane_state.write(self.key, "ready", os.getpid(), state_dir=blocker / "panes")

    def test_remove_is_quiet_when_absent(self) -> None:
        pane_state.remove(self.key, state_dir=self.dir)

    def test_state_dir_is_looked_up_at_call_time(self) -> None:
        with mock.patch.object(pane_state, "STATE_DIR", self.dir):
            pane_state.write(self.key, "ready", os.getpid())
            self.assertEqual(pane_state.read(self.key), "ready")


class HandleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name) / "panes"
        self.key = pane_state.pane_key("/tmp/tmux-501/default", "123", "%3")
        self.file = self.dir / f"{self.key}.json"
        patches = [
            mock.patch.object(pane_state, "STATE_DIR", self.dir),
            mock.patch.dict(os.environ, ENV, clear=True),
            mock.patch.object(pane_state, "_tmux_pane_pid", return_value=PANE_PID),
            mock.patch.object(pane_state, "_process_table", return_value={os.getpid(): PANE_PID}),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.tmux = pane_state._tmux_pane_pid
        self.ps = pane_state._process_table

    def stored_pid(self) -> int:
        return json.loads(self.file.read_text(encoding="utf-8"))["pid"]

    def test_each_event_sets_its_state(self) -> None:
        for event in ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "PreInvocation"):
            with self.subTest(event=event):
                pane_state.handle({"hook_event_name": event})
                self.assertEqual(pane_state.read(self.key, state_dir=self.dir), "ready")

    def test_dialog_notifications_set_asking(self) -> None:
        for kind in ("permission_prompt", "elicitation_dialog"):
            with self.subTest(kind=kind):
                pane_state.handle({"hook_event_name": "Notification", "notification_type": kind})
                self.assertEqual(pane_state.read(self.key, state_dir=self.dir), "asking")

    def test_unrelated_notification_changes_nothing(self) -> None:
        pane_state.handle({"hook_event_name": "Notification", "notification_type": "idle_prompt"})
        self.assertFalse(self.dir.exists())
        pane_state.handle({"hook_event_name": "PostToolUse"})
        pane_state.handle({"hook_event_name": "Notification", "notification_type": "idle_prompt"})
        self.assertEqual(pane_state.read(self.key, state_dir=self.dir), "ready")

    def test_session_end_removes_the_record(self) -> None:
        pane_state.handle({"hook_event_name": "SessionStart"})
        pane_state.handle({"hook_event_name": "SessionEnd"})
        self.assertFalse(self.file.exists())

    def test_unknown_event_changes_nothing(self) -> None:
        pane_state.handle({"hook_event_name": "PreToolUse"})
        self.assertFalse(self.dir.exists())

    def test_antigravity_event_name_is_read(self) -> None:
        pane_state.handle({"hookEventName": "PostToolUse", "conversationId": "c1"})
        self.assertEqual(pane_state.read(self.key, state_dir=self.dir), "ready")

    def test_outside_tmux_nothing_is_written_or_probed(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            pane_state.handle({"hook_event_name": "SessionStart"})
        self.assertFalse(self.dir.exists())
        self.tmux.assert_not_called()
        self.ps.assert_not_called()

    def test_session_start_finds_agent_in_process_walk(self) -> None:
        table = {600: 500, 500: PANE_PID, PANE_PID: 1, 1: 0}
        self.ps.return_value = table
        with mock.patch("pane_state.os.getpid", return_value=600):
            pane_state.handle({"hook_event_name": "SessionStart"})
        self.assertEqual(self.stored_pid(), 500)

    def test_writes_nothing_when_no_ancestor_is_child_of_pane(self) -> None:
        self.ps.return_value = {600: 599, 599: 1, 1: 0}
        with mock.patch("pane_state.os.getpid", return_value=600):
            pane_state.handle({"hook_event_name": "SessionStart"})
        self.assertFalse(self.file.exists())

    def test_writes_nothing_when_pane_pid_is_unknown(self) -> None:
        self.tmux.return_value = None
        pane_state.handle({"hook_event_name": "SessionStart"})
        self.assertFalse(self.file.exists())
        self.ps.assert_not_called()

    def test_later_event_keeps_stored_pid_without_ps(self) -> None:
        stored = os.getppid()
        pane_state.write(self.key, "asking", stored, state_dir=self.dir)
        self.tmux.reset_mock()
        self.ps.reset_mock()
        pane_state.handle({"hook_event_name": "PostToolUse"})
        self.assertEqual(self.stored_pid(), stored)
        self.assertEqual(pane_state.read(self.key, state_dir=self.dir), "ready")
        self.tmux.assert_not_called()
        self.ps.assert_not_called()

    def test_dead_record_is_looked_up_again(self) -> None:
        pane_state.write(self.key, "ready", dead_pid(), state_dir=self.dir)
        pane_state.handle({"hook_event_name": "PostToolUse"})
        self.ps.assert_called_once()
        self.assertEqual(self.stored_pid(), os.getpid())


class FindAgentTest(unittest.TestCase):
    def test_cycle_in_process_table_ends(self) -> None:
        self.assertIsNone(pane_state._find_agent(7, PANE_PID, {7: 8, 8: 7}))


if __name__ == "__main__":
    unittest.main()
