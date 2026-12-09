from __future__ import annotations

import contextlib
import io
import json
import os
import unittest
from unittest.mock import patch

import hook_events
import merge_guard


def payload(command: str, agent_id: str | None = "agent-1") -> dict:
    data = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}
    if agent_id is not None:
        data["agent_id"] = agent_id
    return data


class MergeGuardTest(unittest.TestCase):
    def denied(self, command: str, agent_id: str | None = "agent-1") -> bool:
        return merge_guard.check(payload(command, agent_id)) is not None

    def test_a_subagent_is_denied_every_changing_subcommand(self) -> None:
        for name in merge_guard.CHANGING:
            with self.subTest(name):
                self.assertTrue(self.denied(f"bkf merge {name} --task t1"))

    def test_the_denial_names_the_main_agent(self) -> None:
        output = merge_guard.check(payload("bkf merge land"))
        reason = output["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("main agent", reason)

    def test_the_status_command_stays_allowed_for_a_subagent(self) -> None:
        self.assertFalse(self.denied("bkf merge status --json"))
        self.assertFalse(self.denied("bkf merges land"))
        self.assertFalse(self.denied("xbkf merge land"))

    def test_a_delegated_session_without_agent_id_is_denied_changing_calls(self) -> None:
        with patch.dict(os.environ, {"BKF_DELEGATED": "1"}, clear=False):
            for name in merge_guard.CHANGING:
                with self.subTest(name):
                    self.assertTrue(self.denied(f"bkf merge {name} --task t1", agent_id=None))
            self.assertFalse(self.denied("bkf merge status --json", agent_id=None))

    def test_the_main_agent_is_allowed(self) -> None:
        for name in merge_guard.CHANGING:
            with self.subTest(name):
                self.assertFalse(self.denied(f"bkf merge {name}", agent_id=None))

    def test_every_shell_form_of_a_changing_call_is_denied(self) -> None:
        for command in (
            "bash -lc 'bkf merge land'",
            "(bkf merge land)",
            "timeout 60 bkf merge wait",
            "x=$(bkf merge enter)",
            "echo `bkf merge land`",
            "cd x && bkf merge verify",
            "cd x; sh -c \"bkf merge enter\"",
            "/usr/local/bin/bkf merge fail --reason x",
            "env BKF_X=1 bkf merge leave",
            "nohup bkf merge land &",
            "bkf merge\\\nland",
        ):
            with self.subTest(command):
                self.assertTrue(self.denied(command))

    def test_a_heredoc_body_is_data_and_a_mention_in_one_is_not_a_run(self) -> None:
        self.assertFalse(self.denied("cat <<'EOF'\nbkf merge land\nEOF"))

    def test_other_tools_and_empty_commands_are_left_alone(self) -> None:
        self.assertIsNone(merge_guard.check({"tool_name": "Read", "agent_id": "a", "tool_input": {}}))
        self.assertIsNone(merge_guard.check(payload("   ")))

    def test_the_guard_hook_event_denies_a_subagent_merge_before_git_asks(self) -> None:
        code, output, stderr = self.invoke("guard", payload("git branch -D x && bkf merge land"))
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(output)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_the_guard_hook_event_still_asks_for_a_git_discard_by_the_main_agent(self) -> None:
        code, output, _ = self.invoke("guard", payload("git branch -D x", agent_id=None))
        self.assertEqual(json.loads(output)["hookSpecificOutput"]["permissionDecision"], "ask")

    def invoke(self, event: str, data: dict) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr), \
                patch("sys.stdin", io.StringIO(json.dumps(data))):
            code = hook_events.main([event])
        return code, stdout.getvalue(), stderr.getvalue()

    def agy_payload(
        self, command: str, *, tool: str = "run_command", agent_id: str | None = None, root_id: str | None = None
    ) -> dict:
        data = {
            "hookEventName": "PreToolUse",
            "conversationId": "c1",
            "toolCall": {"name": tool, "args": {"CommandLine": command}},
        }
        if agent_id is not None:
            data["agent_id"] = agent_id
        if root_id is not None:
            data["rootConversationId"] = root_id
        return data

    def test_agy_denies_changing_calls_when_delegated_or_agent_id_set(self) -> None:
        with patch.dict(os.environ, {"BKF_DELEGATED": "1"}, clear=False):
            for name in merge_guard.CHANGING:
                with self.subTest(name=name):
                    result = merge_guard.check(self.agy_payload(f"bkf merge {name} --task t1"))
                    self.assertEqual(result, {"decision": "deny", "reason": merge_guard.REASON})
                    self.assertNotIn("hookSpecificOutput", result)
            self.assertIsNone(merge_guard.check(self.agy_payload("bkf merge status --json")))
            self.assertIsNone(merge_guard.check(self.agy_payload("bkf merge land", tool="read_file")))
            self.assertIsNone(merge_guard.check({"conversationId": "c1"}))

        with patch.dict(os.environ, {}, clear=True):
            result = merge_guard.check(self.agy_payload("bkf merge land", agent_id="a1"))
            self.assertEqual(result, {"decision": "deny", "reason": merge_guard.REASON})
            subagent_result = merge_guard.check(self.agy_payload("bkf merge land", root_id="root-conv"))
            self.assertEqual(subagent_result, {"decision": "deny", "reason": merge_guard.REASON})

    def test_agy_allows_changing_calls_when_not_delegated_and_no_agent_id(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            for name in merge_guard.CHANGING:
                with self.subTest(name=name):
                    self.assertIsNone(merge_guard.check(self.agy_payload(f"bkf merge {name}")))
                    self.assertIsNone(merge_guard.check(self.agy_payload(f"bkf merge {name}", root_id="c1")))


if __name__ == "__main__":
    unittest.main()
