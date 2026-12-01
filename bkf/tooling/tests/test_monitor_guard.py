"""Tests monitor_guard: a subagent waits with Monitor only by following a log or reading a web socket; the main agent is never checked."""

from __future__ import annotations

import contextlib
import io
import json
import unittest
from unittest.mock import patch

import hook_events
import monitor_guard

WAITS = (
    "until [ -f done ]; do sleep 5; done; echo done",
    "sleep 290; echo tick",
    "tail -f /dev/null & until [ -f done ]; do sleep 5; done",
    "echo waiting",
    "",
)
LOGS = ("tail -n +1 -F log | grep --line-buffered x",)


def payload(command: str | None, agent_id: str | None = "agent-1") -> dict:
    data = {"hook_event_name": "PreToolUse", "tool_name": "Monitor", "tool_input": {} if command is None else {"command": command}}
    if agent_id is not None:
        data["agent_id"] = agent_id
    return data


class MonitorGuardTest(unittest.TestCase):
    def test_a_subagent_is_denied_a_wait_and_allowed_a_log_or_a_web_socket(self) -> None:
        for command in WAITS:
            with self.subTest(command):
                self.assertIsNotNone(monitor_guard.check(payload(command)))
        for command in LOGS:
            with self.subTest(command):
                self.assertIsNone(monitor_guard.check(payload(command)))
        ws = {"tool_name": "Monitor", "agent_id": "agent-1", "tool_input": {"ws": "wss://example.test/feed"}}
        self.assertIsNone(monitor_guard.check(ws))

    def test_the_main_agent_is_never_checked(self) -> None:
        for command in WAITS + LOGS:
            with self.subTest(command):
                self.assertIsNone(monitor_guard.check(payload(command, agent_id=None)))

    def test_other_tools_are_left_alone(self) -> None:
        self.assertIsNone(monitor_guard.check({"tool_name": "Bash", "agent_id": "a", "tool_input": {"command": "sleep 9"}}))

    def test_the_guard_hook_event_denies_a_subagent_wait(self) -> None:
        code, output, stderr = self.invoke("guard", payload("sleep 290; echo tick"))
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(output)["hookSpecificOutput"]["permissionDecision"], "deny")

    def invoke(self, event: str, data: dict) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr), \
                patch("sys.stdin", io.StringIO(json.dumps(data))):
            code = hook_events.main([event])
        return code, stdout.getvalue(), stderr.getvalue()


if __name__ == "__main__":
    unittest.main()
