from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import background_limit
import hook_events

HUNG = "cd /w && node -e 'run()' | grep -E '^R '"
STARTS = (
    "Command running in background with ID: {task}. Output is being written to: /tmp/x/{task}.output.",
    "Command did not complete within its 600s timeout and was moved to the background (ID: {task}). Output is being written to: /tmp/x.",
    "Command was manually backgrounded by user with ID: {task}. Output is being written to: /tmp/x.",
)


def bash(command: str, background: bool = True) -> dict:
    return {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command, "run_in_background": background}}


def call(call_id: str, command: str) -> dict:
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": call_id, "name": "Bash", "input": {"command": command, "timeout": 600000}},
    ]}}


def result(call_id: str, text: str, as_list: bool = False) -> dict:
    content = [{"type": "text", "text": text}] if as_list else text
    return {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": call_id, "content": content},
    ]}}


def notification(task: str) -> dict:
    return {"type": "attachment", "attachment": {"type": "queued_command", "prompt": (
        f"<task-notification>\n<task-id>{task}</task-id>\n<status>failed</status>\n</task-notification>"
    )}}


class BackgroundLimitTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.transcript = self.base / "session.jsonl"
        self.warned = self.base / "state" / "s.background"

    def write(self, *entries: dict) -> dict:
        self.transcript.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8")
        return {"session_id": "s", "transcript_path": str(self.transcript)}

    def started(self, command: str, task: str = "brna4qfud", wording: int = 1) -> list[dict]:
        return [call("toolu_1", command), result("toolu_1", STARTS[wording].format(task=task))]

    def test_a_background_command_without_a_limit_is_denied(self) -> None:
        for command in (HUNG, "pnpm test:changed --run; echo $? > /tmp/done", "sleep 3000"):
            with self.subTest(command):
                decision = background_limit.guard(bash(command))["hookSpecificOutput"]
                self.assertEqual(decision["permissionDecision"], "deny")
                self.assertIn("timeout <seconds>", decision["permissionDecisionReason"])

    def test_a_background_command_with_a_limit_or_a_unit_launch_is_allowed(self) -> None:
        for command in (
            "timeout 1800 pnpm check:full",
            "cd /w && timeout -k 10 600 node -e 'run()'; echo $? > /tmp/done",
            "/usr/bin/timeout 90s zsh -c 'a && b'",
            "gtimeout 60 make",
            "bkf unit launch claude brief.md",
        ):
            with self.subTest(command):
                self.assertIsNone(background_limit.guard(bash(command)))

    def test_a_command_backgrounded_by_hand_is_denied_in_the_foreground_and_the_background(self) -> None:
        for command in (
            "cd /w; F=$TMPDIR/g.done; rm -f $F; (timeout 1800 .plan-porteiro/ponte gate > $TMPDIR/g.log 2>&1; "
            "echo $? > $F) & \nfor i in {1..85}; do [ -f $F ] && break; sleep 2; done; cat $F",
            "npm run dev > /tmp/dev.log 2>&1 &",
            "nohup python3 server.py &>/dev/null & echo started",
            "bash -c 'make build & sleep 60'",
        ):
            for background in (False, True):
                with self.subTest(command=command, background=background):
                    decision = background_limit.guard(bash(command, background))["hookSpecificOutput"]
                    self.assertEqual(decision["permissionDecision"], "deny")
                    self.assertIn("run_in_background: true", decision["permissionDecisionReason"])

    def test_parallel_commands_joined_by_wait_and_ampersands_that_do_not_background_are_allowed(self) -> None:
        for command in (
            "timeout 600 pytest a & timeout 600 pytest b & wait",
            "(npm run lint & npm run types & wait)",
            "make 2>&1 | tail; ls &>/dev/null; echo done >&2",
            "git commit -m 'a & b' && echo \"x & y\"",
            "node -e 'spawnSync(\"sh\", [\"-c\", \"sleep 5 & sleep 5\"])'",
            "cat <<'EOF' > notes.md\nrun a & b\nEOF",
            "perl -0pi -e '\ns/x/$&\\n/ or die;\n' f && echo ok",
            "for q in 'a=1' 'b=2&m=3'; do shot --out=m-${q%%&*}.png; done",
        ):
            with self.subTest(command):
                self.assertIsNone(background_limit.guard(bash(command, background=False)))

    def test_an_antigravity_command_backgrounded_by_hand_is_denied(self) -> None:
        def agy(command: str) -> dict:
            return {"conversationId": "c", "toolCall": {"name": "run_command", "args": {"CommandLine": command}}}

        decision = background_limit.guard(agy("(make gate; echo $? > done) & while [ ! -f done ]; do sleep 2; done"))
        self.assertEqual(decision["decision"], "deny")
        self.assertIn("WaitMsBeforeAsync", decision["reason"])
        self.assertIsNone(background_limit.guard(agy("timeout 600 make gate")))

    def test_foreground_commands_and_other_tools_are_left_alone(self) -> None:
        self.assertIsNone(background_limit.guard(bash(HUNG, background=False)))
        self.assertIsNone(background_limit.guard({"tool_name": "Read", "tool_input": {"file_path": "/x"}}))

    def test_the_word_timeout_without_a_duration_is_not_a_limit(self) -> None:
        for command in ("echo timeout; node run.js", "grep -r timeout src", "node --timeout=5 run.js"):
            with self.subTest(command):
                self.assertFalse(background_limit.bounded(command))

    def test_a_stop_with_an_unlimited_command_still_running_is_blocked_once(self) -> None:
        for wording in range(len(STARTS)):
            with self.subTest(wording):
                self.warned.unlink(missing_ok=True)
                data = self.write(*self.started(HUNG, wording=wording))
                output = background_limit.stop_check(data, self.warned)
                self.assertEqual(output["decision"], "block")
                self.assertIn("brna4qfud", output["reason"])
                self.assertIn("timeout <seconds>", output["reason"])
                self.assertIsNone(background_limit.stop_check(data, self.warned))

    def test_a_result_given_as_text_blocks_is_read(self) -> None:
        data = self.write(call("toolu_1", HUNG), result("toolu_1", STARTS[1].format(task="b1"), as_list=True))
        self.assertEqual(background_limit.stop_check(data, self.warned)["decision"], "block")

    def test_a_finished_or_limited_command_does_not_block(self) -> None:
        finished = self.write(*self.started(HUNG), notification("brna4qfud"))
        self.assertIsNone(background_limit.stop_check(finished, self.warned))
        limited = self.write(*self.started("timeout 500 " + HUNG))
        self.assertIsNone(background_limit.stop_check(limited, self.warned))

    def test_a_new_command_blocks_after_an_earlier_one_was_warned(self) -> None:
        first = self.started(HUNG, task="b1")
        background_limit.stop_check(self.write(*first), self.warned)
        second = [call("toolu_2", "pnpm verify:ui"), result("toolu_2", STARTS[0].format(task="b2"))]
        output = background_limit.stop_check(self.write(*first, *second), self.warned)
        self.assertIn("b2", output["reason"])
        self.assertNotIn("b1:", output["reason"])

    def test_a_missing_transcript_does_not_block(self) -> None:
        self.assertIsNone(background_limit.stop_check({"transcript_path": str(self.base / "none.jsonl")}, self.warned))
        self.assertIsNone(background_limit.stop_check({}, self.warned))

    def test_the_hook_events_run_both_checks(self) -> None:
        code, output = self.invoke("guard", bash(HUNG))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["hookSpecificOutput"]["permissionDecision"], "deny")
        data = {**self.write(*self.started(HUNG)), "hook_event_name": "Stop", "cwd": str(self.base)}
        with patch.object(hook_events, "STATE_DIR", self.base / "state"):
            code, output = self.invoke("stop", data)
            self.assertEqual((code, json.loads(output)["decision"]), (0, "block"))
            self.assertEqual(self.invoke("stop", data), (0, ""))

    def invoke(self, event: str, data: dict) -> tuple[int, str]:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), patch("sys.stdin", io.StringIO(json.dumps(data))):
            code = hook_events.main([event])
        return code, stdout.getvalue()


if __name__ == "__main__":
    unittest.main()
