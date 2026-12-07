import json
import sys
import unittest
import unittest.mock
from pathlib import Path

TOOLING = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLING))

from launch_guard import AGY_REASON, REASON, check  # noqa: E402


def call(command, background=False, tool="Bash"):
    return check({"tool_name": tool, "tool_input": {"command": command, "run_in_background": background}})


class LaunchGuardTests(unittest.TestCase):
    def assertBlocked(self, command, background=False):
        result = call(command, background)
        self.assertIsNotNone(result, command)
        output = result["hookSpecificOutput"]
        self.assertEqual(output["permissionDecision"], "deny")
        self.assertIn("run_in_background: true", output["permissionDecisionReason"])

    def assertAllowed(self, command, background=False):
        self.assertIsNone(call(command, background), command)

    def test_each_launcher_in_the_foreground_is_blocked(self):
        for command in (
            "delegate-run.sh name brief.md",
            "codex exec -m m -",
            "~/.claude/skills/agentic-work/scripts/delegate-run.sh n b",
            "cd /repo && /abs/delegate-run.sh n b HEAD",
            "FOO=1 bash scripts/delegate-run.sh a b",
            "DELEGATE_IN_PLACE=1 delegate-run.sh n b",
            "bkf unit launch agy brief.md",
            "bkf unit launch codex brief.md --dir units",
            "/path/to/plan-unit.sh launch agy brief.md",
            "plan-unit.sh launch codex brief.md",
        ):
            with self.subTest(command=command):
                self.assertBlocked(command)

    def test_a_background_call_is_allowed(self):
        for command in (
            "cd /repo && ~/.claude/skills/agentic-work/scripts/delegate-run.sh n b",
            "delegate-run.sh n b integration gpt-6-luna high",
            "codex exec -m m -",
            "bkf unit launch agy brief.md --dir units",
            "plan-unit.sh launch codex brief.md --dir units",
        ):
            with self.subTest(command=command):
                self.assertAllowed(command, background=True)

    def test_backgrounding_by_hand_is_blocked_even_with_the_flag(self):
        self.assertBlocked("nohup delegate-run.sh n b >o 2>&1 &", background=True)
        self.assertBlocked("delegate-run.sh n b &", background=True)
        self.assertBlocked("sleep 1; delegate-run.sh n b &", background=True)
        self.assertBlocked("nohup codex exec - < p.md > out &")
        self.assertBlocked("bkf unit launch agy brief.md &", background=True)
        self.assertBlocked("nohup plan-unit.sh launch codex brief.md &", background=True)

    def test_the_loop_that_hid_three_delegations_is_blocked(self):
        for command in (
            "S=/s; for n in a b d; do nohup ~/.claude/skills/agentic-work/scripts/delegate-run.sh $n $S/b-$n.md HEAD > $S/r-$n.log 2>&1 & done; sleep 20",
            "for n in a b; do delegate-run.sh $n b.md; done",
            "while read n; do delegate-run.sh $n b; done < names",
            "( delegate-run.sh a b & )",
            "bash -c 'delegate-run.sh a b' &",
            "bash -c 'nohup delegate-run.sh a b &'",
            "xargs -P3 delegate-run.sh < names",
            "xargs -P3 bkf unit launch agy < briefs",
            "xargs -P3 plan-unit.sh launch codex < briefs",
            "for b in a.md b.md; do bkf unit launch agy $b; done",
            "for b in a.md b.md; do plan-unit.sh launch codex $b; done",
            "delegate-run.sh a b; delegate-run.sh c d",
            "delegate-run.sh a b && delegate-run.sh c d",
        ):
            with self.subTest(command=command):
                self.assertBlocked(command, background=True)

    def test_one_launcher_in_a_compound_or_a_shell_string_is_allowed_in_the_background(self):
        for command in (
            "bash -c 'delegate-run.sh a b'",
            "cd /repo && DELEGATE_IN_PLACE=1 ~/.claude/skills/agentic-work/scripts/delegate-run.sh n b HEAD gpt-6-luna high",
            "{ delegate-run.sh a b; }",
        ):
            with self.subTest(command=command):
                self.assertAllowed(command, background=True)

    def test_commands_that_only_read_or_mention_the_names_are_allowed(self):
        for command in (
            "grep -rn delegate-run.sh .",
            "cat scripts/delegate-run.sh",
            "ls -la | grep delegate-run.sh",
            "tail -f /tmp/x.log",
            "echo 'delegate-run.sh n b'",
            "codex --help",
            "codex login status",
            "bash scripts/test-delegate-run.sh",
            "git log --oneline -3",
            "bkf unit begin brief.md --dir units",
            "bkf unit check brief.md --dir units --gate-only",
            "bkf unit gate brief.md --dir units",
            "bkf unit worktree brief.md --dir units",
            "bkf unit integrate brief.md --dir units",
            "bkf unit discard brief.md --dir units",
            "bkf unit verdict brief.md --dir units pass",
            "xargs bkf validate < files",
            "xargs bkf unit gate < briefs",
        ):
            with self.subTest(command=command):
                self.assertAllowed(command)

    def test_text_fed_to_a_command_by_a_heredoc_is_not_a_launch(self):
        command = (
            "cat > run.sh <<'EOF'\n"
            "bash delegate-run.sh x brief.md\n"
            "codex exec -\n"
            "EOF\n"
            "echo done"
        )
        self.assertAllowed(command)
        self.assertBlocked(command + "\nbash delegate-run.sh x b")

    def test_other_tools_and_bad_input_are_ignored(self):
        self.assertIsNone(call("delegate-run.sh n b", tool="Read"))
        self.assertIsNone(check({"tool_name": "Bash"}))
        self.assertIsNone(check({"tool_name": "Bash", "tool_input": {"command": ""}}))
        self.assertIsNone(check({"tool_name": "Bash", "tool_input": {"command": "echo 'unterminated"}}))

    def run_event(self, data):
        import contextlib
        import io

        import hook_events

        stdout = io.StringIO()
        with unittest.mock.patch("sys.stdin", io.StringIO(json.dumps(data))), contextlib.redirect_stdout(stdout):
            status = hook_events.main(["guard"])
        return status, stdout.getvalue()

    def test_the_hook_entry_point_prints_the_deny_payload(self):
        data = {"tool_name": "Bash", "tool_input": {"command": "delegate-run.sh n b"}, "session_id": "t"}
        status, output = self.run_event(data)
        self.assertEqual(status, 0)
        payload = json.loads(output)
        self.assertEqual(payload["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(payload["hookSpecificOutput"]["permissionDecisionReason"], REASON)

    def test_the_hook_entry_point_stays_silent_for_a_background_launch(self):
        data = {
            "tool_name": "Bash",
            "tool_input": {"command": "delegate-run.sh n b", "run_in_background": True},
            "session_id": "t",
        }
        status, output = self.run_event(data)
        self.assertEqual(status, 0)
        self.assertEqual(output.strip(), "")

    def agy_call(self, command, tool="run_command", **extra):
        args = {"CommandLine": command, **extra}
        return check({"hookEventName": "PreToolUse", "conversationId": "c1", "toolCall": {"name": tool, "args": args}})

    def test_agy_allows_async_single_launcher_without_daemon(self):
        for command in (
            "bkf unit launch agy brief.md --dir units",
            "plan-unit.sh launch codex brief.md --dir units",
            "delegate-run.sh n b",
            "codex exec -m m -",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.agy_call(command, WaitMsBeforeAsync=500))
                self.assertIsNone(self.agy_call(command, WaitMsBeforeAsync=1000, IsDaemon=False))

    def test_agy_denies_missing_high_bool_wait_or_daemon_or_by_hand(self):
        for extra in (
            {},
            {"WaitMsBeforeAsync": 1001},
            {"WaitMsBeforeAsync": True},
            {"WaitMsBeforeAsync": "500"},
            {"WaitMsBeforeAsync": 500, "IsDaemon": True},
        ):
            with self.subTest(extra=extra):
                result = self.agy_call("bkf unit launch agy brief.md", **extra)
                self.assertEqual(result, {"decision": "deny", "reason": AGY_REASON})
                self.assertNotIn("hookSpecificOutput", result)
                self.assertIn("WaitMsBeforeAsync: 500", result["reason"])
        for command in (
            "nohup bkf unit launch agy brief.md &",
            "bkf unit launch agy brief.md &",
            "for b in a.md b.md; do bkf unit launch agy $b; done",
            "xargs -P3 bkf unit launch agy < briefs",
            "bkf unit launch agy a.md; bkf unit launch agy b.md",
        ):
            with self.subTest(command=command):
                result = self.agy_call(command, WaitMsBeforeAsync=500)
                self.assertEqual(result, {"decision": "deny", "reason": AGY_REASON})

    def test_agy_ignores_safe_commands_other_tools_and_malformed_payloads(self):
        self.assertIsNone(self.agy_call("git status"))
        self.assertIsNone(self.agy_call("bkf unit launch agy brief.md", tool="read_file"))
        self.assertIsNone(check({"conversationId": "c1"}))
        self.assertIsNone(check({"toolCall": "bad"}))
        self.assertIsNone(check({"toolCall": {"name": "run_command", "args": "bad"}}))


if __name__ == "__main__":
    unittest.main()
