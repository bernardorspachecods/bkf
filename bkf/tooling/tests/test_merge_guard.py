from __future__ import annotations

import contextlib
import io
import json
import os
import unittest
from unittest.mock import patch

import hook_events
import merge_guard


def payload(command: str) -> dict:
    return {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}


class MergeGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        patcher = patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("BKF_DELEGATED", None)

    @staticmethod
    def delegate() -> None:
        os.environ["BKF_DELEGATED"] = "1"

    def denied(self, command: str) -> bool:
        return merge_guard.check(payload(command)) is not None

    def test_a_delegated_agent_is_denied_every_changing_subcommand(self) -> None:
        self.delegate()
        for name in merge_guard.CHANGING:
            with self.subTest(name):
                self.assertTrue(self.denied(f"bkf merge {name} --task t1"))

    def test_the_denial_names_the_main_agent(self) -> None:
        self.delegate()
        output = merge_guard.check(payload("bkf merge land"))
        reason = output["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("main agent", reason)

    def test_the_status_command_stays_allowed_for_a_delegated_agent(self) -> None:
        self.delegate()
        self.assertFalse(self.denied("bkf merge status --json"))
        self.assertFalse(self.denied("bkf merges land"))
        self.assertFalse(self.denied("xbkf merge land"))

    def test_the_bare_form_is_denied_to_a_delegated_agent_and_status_and_help_are_not(self) -> None:
        self.delegate()
        for command in ("bkf merge", "bkf merge --close", "bkf merge --target main", "bkf merge; echo done"):
            with self.subTest(command):
                self.assertTrue(self.denied(command))
        for command in ("bkf merge --help", "bkf merge status --json", "bkf merges"):
            with self.subTest(command):
                self.assertFalse(self.denied(command))

    def test_the_bare_form_is_allowed_to_the_main_agent(self) -> None:
        for command in ("bkf merge", "bkf merge --close"):
            with self.subTest(command):
                self.assertFalse(self.denied(command))

    def test_the_main_agent_is_allowed(self) -> None:
        for name in merge_guard.CHANGING:
            with self.subTest(name):
                self.assertFalse(self.denied(f"bkf merge {name}"))

    def test_every_shell_form_of_a_changing_call_is_denied(self) -> None:
        self.delegate()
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
        self.delegate()
        self.assertFalse(self.denied("cat <<'EOF'\nbkf merge land\nEOF"))

    def test_a_mention_in_an_argument_or_a_printf_is_not_a_run(self) -> None:
        self.delegate()
        for command in (
            "printf 'run bkf merge later' > f",
            'git commit -m "bkf merge lands it"',
            'grep -n "bkf merge" docs/x.md',
            "echo bkf merge",
            'echo "$(echo bkf merge)"',
            "bkf merge status",
            "bkf merge --help",
            "python3 other.py merge land",
            "python3 bkf_cli.py merge status",
            "(bkf merge status)",
            "(echo bkf merge)",
            "uv run pytest merge",
            "uv pip install bkf merge",
        ):
            with self.subTest(command):
                self.assertFalse(self.denied(command))

    def test_the_changing_forms_are_denied_to_a_delegated_agent(self) -> None:
        self.delegate()
        for command in (
            "bkf merge",
            "bkf merge verify",
            "/Users/x/.local/bin/bkf merge land",
            "cd wt && bkf merge --close",
            'sh -c "bkf merge enter"',
            "FOO=1 bkf merge wait",
            "python3 bkf_cli.py merge land",
            "(bkf merge verify)",
            "(cd x; bkf merge)",
            "{ bkf merge land; }",
            "uv run bkf merge",
            "uv run --quiet bkf merge land",
            "uv run --with x bkf merge wait",
            "uvx bkf@1.2.3 merge land",
            "uvx --from bkf-tooling==1.2.3 bkf merge verify",
            "/usr/bin/python3 /x/bkf_cli.py merge",
            "timeout -s KILL 60 bkf merge wait",
            "timeout -k 5 100 bkf merge land",
            "timeout --kill-after 5 --signal KILL 100 bkf merge land",
            "gtimeout 60 bkf merge land",
            "timeout 60 timeout 30 bkf merge land",
            'echo "$(bkf merge land)"',
            'echo "<<X"\nbkf merge land\nX',
        ):
            with self.subTest(command):
                self.assertTrue(self.denied(command))

    def test_other_tools_and_empty_commands_are_left_alone(self) -> None:
        self.delegate()
        self.assertIsNone(merge_guard.check({"tool_name": "Read", "tool_input": {}}))
        self.assertIsNone(merge_guard.check(payload("   ")))

    def test_the_guard_hook_event_denies_a_delegated_merge_before_git_asks(self) -> None:
        self.delegate()
        code, output, stderr = self.invoke("guard", payload("git branch -D x && bkf merge land"))
        self.assertEqual((code, stderr), (0, ""))
        self.assertEqual(json.loads(output)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_the_guard_hook_event_still_asks_for_a_git_discard_by_the_main_agent(self) -> None:
        code, output, _ = self.invoke("guard", payload("git branch -D x"))
        self.assertEqual(json.loads(output)["hookSpecificOutput"]["permissionDecision"], "ask")

    def invoke(self, event: str, data: dict) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr), \
                patch("sys.stdin", io.StringIO(json.dumps(data))):
            code = hook_events.main([event])
        return code, stdout.getvalue(), stderr.getvalue()

    def agy_payload(self, command: str, *, tool: str = "run_command", root_id: str | None = None) -> dict:
        data = {
            "hookEventName": "PreToolUse",
            "conversationId": "c1",
            "toolCall": {"name": tool, "args": {"CommandLine": command}},
        }
        if root_id is not None:
            data["rootConversationId"] = root_id
        return data

    def test_agy_denies_changing_calls_when_delegated(self) -> None:
        self.delegate()
        for name in merge_guard.CHANGING:
            with self.subTest(name=name):
                result = merge_guard.check(self.agy_payload(f"bkf merge {name} --task t1"))
                self.assertEqual(result, {"decision": "deny", "reason": merge_guard.REASON})
                self.assertNotIn("hookSpecificOutput", result)
        self.assertIsNone(merge_guard.check(self.agy_payload("bkf merge status --json")))
        self.assertIsNone(merge_guard.check(self.agy_payload("bkf merge land", tool="read_file")))
        self.assertIsNone(merge_guard.check({"conversationId": "c1"}))

    def test_agy_denies_changing_calls_from_an_antigravity_subagent(self) -> None:
        result = merge_guard.check(self.agy_payload("bkf merge land", root_id="root-conv"))
        self.assertEqual(result, {"decision": "deny", "reason": merge_guard.REASON})

    def test_agy_allows_changing_calls_when_not_delegated_and_not_a_subagent(self) -> None:
        for name in merge_guard.CHANGING:
            with self.subTest(name=name):
                self.assertIsNone(merge_guard.check(self.agy_payload(f"bkf merge {name}")))
                self.assertIsNone(merge_guard.check(self.agy_payload(f"bkf merge {name}", root_id="c1")))


class MergeGuardExpansionTest(unittest.TestCase):
    def setUp(self) -> None:
        patcher = patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ["BKF_DELEGATED"] = "1"

    def denied(self, command: str) -> bool:
        return merge_guard.check(payload(command)) is not None

    def test_a_merge_named_in_single_quotes_is_text(self):
        for command in ("printf '%s\\n' 'row: `bkf merge verify` runs it'", "echo '$(bkf merge land)'",
                        "cat <<'EOF'\n`bkf merge land`\nEOF"):
            with self.subTest(command):
                self.assertFalse(self.denied(command))

    def test_a_merge_that_bash_expands_is_denied(self):
        for command in ("echo $(bkf merge land)", "echo `bkf merge land`", "printf '%s' \"`bkf merge land`\"",
                        "cat <<EOF\n`bkf merge land`\nEOF", "cat <<EOF\nit's `bkf merge land`\nEOF",
                        "echo `echo $(bkf merge land)`"):
            with self.subTest(command):
                self.assertTrue(self.denied(command))

    def test_a_read_only_merge_inside_an_expansion_stays_allowed(self):
        self.assertFalse(self.denied("echo `bkf merge status`"))
        self.assertFalse(self.denied("cat <<EOF\n$(bkf merge --help)\nEOF"))


if __name__ == "__main__":
    unittest.main()
