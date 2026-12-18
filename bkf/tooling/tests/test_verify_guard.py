from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hook_events
import verify_guard


def call(command: str, **extra: object) -> dict:
    return {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command, **extra}}


class WaitingTests(unittest.TestCase):
    def assert_refused(self, *commands: str) -> None:
        for command in commands:
            with self.subTest(command=command):
                output = verify_guard.check(call(command))
                self.assertIsNotNone(output)
                decision = output["hookSpecificOutput"]
                self.assertEqual(decision["permissionDecision"], "deny")
                self.assertIn("run_in_background: true", decision["permissionDecisionReason"])

    def assert_allowed(self, *commands: str) -> None:
        for command in commands:
            with self.subTest(command=command):
                self.assertIsNone(verify_guard.check(call(command)))

    def test_long_sleeps_are_refused_in_every_form(self) -> None:
        self.assert_refused(
            "sleep 240; tail x", "sleep 2m", "sleep 31", "sleep 0.5h", "sleep 1d", "sleep 20 20", "sleep infinity",
            "cd x && sleep 60 && ls", "(sleep 60)", "echo $(sleep 60)", "sleep 60 > log 2>&1", "nohup sleep 60 &",
            "while true; do sleep 60; done", "bash -c 'sleep 60'", "zsh -lc \"bash -c 'sleep 60'\"",
            "timeout 600 sleep 240", "gtimeout -k 5 -s INT 600 sleep 240", "timeout 600 zsh -c 'sleep 240'",
        )

    def test_short_sleeps_and_text_about_sleeping_are_allowed(self) -> None:
        self.assert_allowed(
            "sleep 5", "sleep 10 10", "sleep 30", "sleep 2s", "sleep 0.5; ls", "timeout 600 sleep 5", "sleep \"$DELAY\"",
            "echo 'sleep 240'", "rg 'sleep 240' .", "cat > x.sh <<'EOF'\nsleep 240\nEOF",
        )

    def test_loops_that_read_the_load_average_are_refused(self) -> None:
        self.assert_refused(
            "until [ \"$(uptime | awk '{print $1}')\" -lt 14 ]; do sleep 30; done",
            "for i in $(seq 50); do l=$(sysctl -n vm.loadavg); sleep 5; done",
            "until [ $(uptime | awk '{print $1}') -lt 14 ]; do sleep 30; done",
            "while (( $(sysctl vm.loadavg | awk '{print int($3)}') > 14 )); do sleep 5; done",
            "for ((i = 0; i < 9; i++)); do cat /proc/loadavg; sleep 5; done",
            "while [ \"`/usr/bin/uptime`\" ]; do sleep 5; done",
            "while true; do\n  uptime\n  sleep 10\ndone",
            "for a in 1 2; do for b in 1; do :; done; uptime; done",
            "timeout 900 bash -c 'until uptime | grep -q x; do sleep 10; done'",
        )

    def test_other_loops_and_load_reads_outside_a_loop_are_allowed(self) -> None:
        self.assert_allowed(
            "until curl -s localhost:3000; do sleep 1; done", "uptime", "cat /proc/loadavg; sysctl -n vm.loadavg",
            "echo 'wait for it'; uptime; echo done", "# for now\nuptime\n# done", "for f in a b; do echo $f; done; uptime",
            "for s in a b; do curl -s $s | jq .uptime; done", "for h in uptime-kuma; do echo $h; done",
            "git commit -m 'while uptime; do done'",
        )

    def test_only_bash_calls_are_judged(self) -> None:
        self.assertIsNone(verify_guard.check({"tool_name": "Read", "tool_input": {"file_path": "/x"}}))
        self.assertIsNone(verify_guard.check({"toolCall": {"name": "run_command", "args": {"CommandLine": "sleep 240"}}}))

    def test_the_guard_hook_denies_a_long_sleep(self) -> None:
        output = io.StringIO()
        with patch("sys.stdin", io.StringIO(json.dumps(call("sleep 240")))), contextlib.redirect_stdout(output):
            self.assertEqual(hook_events.main(["guard"]), 0)
        self.assertEqual(json.loads(output.getvalue())["hookSpecificOutput"]["permissionDecision"], "deny")


if __name__ == "__main__":
    unittest.main()
