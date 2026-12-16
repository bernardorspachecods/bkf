import json
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

TOOLING = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLING))

from launch_guard import AGY_REASON, REASON, SPLIT_REASON, check  # noqa: E402
import launch_guard  # noqa: E402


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
            "codex exec -m m -",
            "cd /repo && /abs/bkf unit launch agy brief.md",
            "FOO=1 bkf unit launch agy brief.md",
            "bkf unit launch agy brief.md",
            "bkf unit launch codex brief.md --dir units",
        ):
            with self.subTest(command=command):
                self.assertBlocked(command)

    def test_a_background_call_is_allowed(self):
        for command in (
            "cd /repo && bkf unit launch agy brief.md --dir units",
            "codex exec -m m -",
            "bkf unit launch agy brief.md --dir units",
        ):
            with self.subTest(command=command):
                self.assertAllowed(command, background=True)

    def test_a_wave_launched_in_one_call_with_every_brief_is_allowed(self):
        self.assertAllowed("bkf unit launch agy a.md b.md c.md", background=True)

    def test_the_deny_reason_asks_for_every_brief_of_a_wave_in_one_call(self):
        reason = call("bkf unit launch agy brief.md")["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("every brief of a wave", reason)
        self.assertIn("never one call per brief", reason)
        self.assertIn("every brief of a wave", AGY_REASON)

    def test_asking_a_launcher_for_its_help_is_not_a_launch(self):
        for command in (
            "bkf unit launch --help",
            "bkf unit launch -h 2>&1 | head -30",
            "bkf unit launch agy --help",
            "codex exec --help",
        ):
            with self.subTest(command=command):
                self.assertAllowed(command)

    def test_backgrounding_by_hand_is_blocked_even_with_the_flag(self):
        self.assertBlocked("nohup bkf unit launch agy brief.md >o 2>&1 &", background=True)
        self.assertBlocked("sleep 1; bkf unit launch agy brief.md &", background=True)
        self.assertBlocked("nohup codex exec - < p.md > out &")
        self.assertBlocked("bkf unit launch agy brief.md &", background=True)

    def test_a_redirection_with_an_ampersand_is_not_backgrounding_by_hand(self):
        for command in (
            "bkf unit launch claude brief.md 2>&1",
            "bkf unit launch claude brief.md 2>&1 | tail -5",
            "bkf unit launch claude brief.md >out.log 2>&1",
            "bkf unit launch claude brief.md &> out.log",
            "bkf unit launch claude brief.md &>> out.log",
            "bkf unit launch claude brief.md >& out.log",
            "bkf unit launch claude brief.md 2>&-",
            "bkf unit launch claude brief.md 3>&1 1>&2 2>&3",
        ):
            with self.subTest(command=command):
                self.assertAllowed(command, background=True)
        for command in (
            "bkf unit launch claude brief.md 2>&1 &",
            "bkf unit launch claude brief.md &> out.log &",
            "bkf unit launch claude a.md 2>&1 & bkf unit launch claude b.md",
        ):
            with self.subTest(command=command):
                self.assertBlocked(command, background=True)

    def test_the_loop_that_hid_three_delegations_is_blocked(self):
        for command in (
            "S=/s; for n in a b d; do nohup bkf unit launch agy $S/b-$n.md > $S/r-$n.log 2>&1 & done; sleep 20",
            "while read b; do bkf unit launch agy $b; done < briefs",
            "( bkf unit launch agy a.md & )",
            "bash -c 'bkf unit launch agy a.md' &",
            "bash -c 'nohup bkf unit launch agy a.md &'",
            "xargs -P3 bkf unit launch agy < briefs",
            "for b in a.md b.md; do bkf unit launch agy $b; done",
            "bkf unit launch agy a.md; bkf unit launch agy b.md",
            "bkf unit launch agy a.md && bkf unit launch agy b.md",
        ):
            with self.subTest(command=command):
                self.assertBlocked(command, background=True)

    def test_one_launcher_in_a_compound_or_a_shell_string_is_allowed_in_the_background(self):
        for command in (
            "bash -c 'bkf unit launch agy a.md'",
            "cd /repo && FOO=1 bkf unit launch agy a.md",
            "{ bkf unit launch agy a.md; }",
        ):
            with self.subTest(command=command):
                self.assertAllowed(command, background=True)

    def test_commands_that_only_read_or_mention_the_names_are_allowed(self):
        for command in (
            "grep -rn 'bkf unit launch' .",
            "tail -f /tmp/x.log",
            "echo 'bkf unit launch agy a.md'",
            "codex --help",
            "codex login status",
            "git log --oneline -3",
            "bkf unit begin brief.md --dir units",
            "bkf unit check brief.md --dir units",
            "bkf unit gate brief.md --dir units",
            "bkf unit worktree brief.md --dir units",
            "bkf unit wave brief.md --dir units",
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
            "bkf unit launch agy brief.md\n"
            "codex exec -\n"
            "EOF\n"
            "echo done"
        )
        self.assertAllowed(command)
        self.assertBlocked(command + "\nbkf unit launch agy b.md")

    def test_other_tools_and_bad_input_are_ignored(self):
        self.assertIsNone(call("bkf unit launch agy brief.md", tool="Read"))
        self.assertIsNone(check({"tool_name": "Bash"}))
        self.assertIsNone(check({"tool_name": "Bash", "tool_input": {"command": ""}}))
        self.assertIsNone(check({"tool_name": "Bash", "tool_input": {"command": "echo 'unterminated"}}))

    def run_event(self, data):
        import contextlib
        import io

        import hook_events

        stdout = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            with (
                unittest.mock.patch.object(hook_events, "STATE_DIR", Path(tmp)),
                unittest.mock.patch("sys.stdin", io.StringIO(json.dumps(data))),
                contextlib.redirect_stdout(stdout),
            ):
                status = hook_events.main(["guard"])
        return status, stdout.getvalue()

    def test_the_hook_entry_point_prints_the_deny_payload(self):
        data = {"tool_name": "Bash", "tool_input": {"command": "bkf unit launch agy brief.md"}, "session_id": "t"}
        status, output = self.run_event(data)
        self.assertEqual(status, 0)
        payload = json.loads(output)
        self.assertEqual(payload["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(payload["hookSpecificOutput"]["permissionDecisionReason"], REASON)

    def test_the_hook_entry_point_stays_silent_for_a_background_launch(self):
        data = {
            "tool_name": "Bash",
            "tool_input": {"command": "bkf unit launch agy brief.md", "run_in_background": True},
            "session_id": "t",
        }
        status, output = self.run_event(data)
        self.assertEqual(status, 0)
        self.assertEqual(output.strip(), "")

    def agy_call(self, command, tool="run_command", conversation_id=None, **extra):
        args = {"CommandLine": command, **extra}
        data = {"hookEventName": "PreToolUse", "toolCall": {"name": tool, "args": args}}
        if conversation_id is not None:
            data["conversationId"] = conversation_id
        return check(data)

    def test_agy_allows_async_single_launcher_without_daemon(self):
        for command in (
            "bkf unit launch agy brief.md --dir units",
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

    def _session_call(self, command, state_dir, session_id="s1", background=True):
        data = {
            "tool_name": "Bash",
            "tool_input": {"command": command, "run_in_background": background},
            "session_id": session_id,
        }
        return check(data, state_dir=state_dir)

    def assertSplitBlocked(self, result):
        self.assertIsNotNone(result)
        output = result["hookSpecificOutput"]
        self.assertEqual(output["permissionDecision"], "deny")
        self.assertEqual(output["permissionDecisionReason"], SPLIT_REASON)

    def test_window_allows_first_denies_second_and_third_allows_after_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            with unittest.mock.patch("launch_guard.time.time", return_value=100.0) as clock:
                self.assertIsNone(self._session_call("bkf unit launch agy a.md", state_dir))
                clock.return_value = 100.6
                self.assertSplitBlocked(self._session_call("bkf unit launch agy b.md", state_dir))
                clock.return_value = 101.2
                self.assertSplitBlocked(self._session_call("bkf unit launch agy c.md", state_dir))
                clock.return_value = 105.2
                self.assertIsNone(self._session_call("bkf unit launch agy d.md", state_dir))

    def test_window_is_isolated_per_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            with unittest.mock.patch("launch_guard.time.time", return_value=100.0) as clock:
                self.assertIsNone(self._session_call("bkf unit launch agy a.md", state_dir, session_id="s1"))
                clock.return_value = 100.6
                self.assertIsNone(self._session_call("bkf unit launch agy b.md", state_dir, session_id="s2"))

    def test_codex_exec_within_window_is_allowed_and_does_not_open_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            with unittest.mock.patch("launch_guard.time.time", return_value=100.0) as clock:
                self.assertIsNone(self._session_call("codex exec -m m -", state_dir))
                self.assertEqual(list(state_dir.iterdir()), [])
                clock.return_value = 100.5
                self.assertIsNone(self._session_call("bkf unit launch agy a.md", state_dir))
                clock.return_value = 100.6
                self.assertIsNone(self._session_call("codex exec -m m -", state_dir))

    def test_foreground_launch_is_denied_with_reason_and_does_not_open_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            with unittest.mock.patch("launch_guard.time.time", return_value=100.0):
                result = self._session_call("bkf unit launch agy a.md", state_dir, background=False)
                self.assertEqual(result["hookSpecificOutput"]["permissionDecisionReason"], REASON)
                self.assertEqual(list(state_dir.iterdir()), [])
                self.assertIsNone(self._session_call("bkf unit launch agy b.md", state_dir, background=True))

    def test_agy_split_refusal_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            data = {
                "hookEventName": "PreToolUse",
                "conversationId": "c1",
                "toolCall": {"name": "run_command", "args": {"CommandLine": "bkf unit launch agy a.md", "WaitMsBeforeAsync": 500}},
            }
            with unittest.mock.patch("launch_guard.time.time", return_value=100.0) as clock:
                self.assertIsNone(check(data, state_dir=state_dir))
                clock.return_value = 100.6
                result = check(data, state_dir=state_dir)
                self.assertEqual(result, {"decision": "deny", "reason": SPLIT_REASON})

    def test_missing_or_empty_session_id_is_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            with unittest.mock.patch("launch_guard.time.time", return_value=100.0) as clock:
                self.assertIsNone(self._session_call("bkf unit launch agy a.md", state_dir, session_id=""))
                clock.return_value = 100.2
                self.assertIsNone(self._session_call("bkf unit launch agy b.md", state_dir, session_id=""))
                self.assertEqual(list(state_dir.iterdir()), [])

    def test_unwritable_state_dir_and_unparsable_state_file_are_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            file_path = Path(tmp) / "not-a-dir"
            file_path.write_text("x", encoding="utf-8")
            with unittest.mock.patch("launch_guard.time.time", return_value=100.0):
                self.assertIsNone(self._session_call("bkf unit launch agy a.md", file_path))

            state_dir = Path(tmp) / "state"
            state_dir.mkdir()
            (state_dir / "s1.launch").write_text("not-a-float\n", encoding="utf-8")
            with unittest.mock.patch("launch_guard.time.time", return_value=100.0):
                self.assertIsNone(self._session_call("bkf unit launch agy a.md", state_dir))

    def assertSignatureRefused(self, first, second):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            with unittest.mock.patch("launch_guard.time.time", return_value=100.0) as clock:
                self.assertIsNone(self._session_call(first, state_dir))
                clock.return_value = 100.5
                self.assertSplitBlocked(self._session_call(second, state_dir))

    def assertSignatureAllowed(self, first, second):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            with unittest.mock.patch("launch_guard.time.time", return_value=100.0) as clock:
                self.assertIsNone(self._session_call(first, state_dir))
                clock.return_value = 100.5
                self.assertIsNone(self._session_call(second, state_dir))

    def test_same_agent_model_and_effort_within_window_is_refused(self):
        self.assertSignatureRefused("bkf unit launch claude a.md", "bkf unit launch claude b.md")
        self.assertSignatureRefused(
            "bkf unit launch claude --model sonnet --effort high a.md",
            "bkf unit launch claude --model sonnet --effort high b.md",
        )

    def test_another_model_effort_or_agent_within_window_is_allowed(self):
        self.assertSignatureAllowed(
            "bkf unit launch claude --model opus a.md",
            "bkf unit launch claude --model sonnet b.md",
        )
        self.assertSignatureAllowed(
            "bkf unit launch claude --effort low a.md",
            "bkf unit launch claude --effort high b.md",
        )
        self.assertSignatureAllowed("bkf unit launch claude a.md", "bkf unit launch codex b.md")
        self.assertSignatureAllowed(
            "bkf unit launch claude a.md b.md",
            "bkf unit launch claude --model sonnet --effort high c.md",
        )

    def test_model_before_the_agent_is_read_as_an_option(self):
        self.assertSignatureRefused(
            "bkf unit launch --model sonnet claude a.md",
            "bkf unit launch claude --model sonnet b.md",
        )
        self.assertSignatureAllowed(
            "bkf unit launch --model sonnet claude a.md",
            "bkf unit launch --model opus claude b.md",
        )

    def test_equals_form_is_the_same_as_the_separate_form(self):
        self.assertSignatureRefused("bkf unit launch claude --model=x a.md", "bkf unit launch claude --model x b.md")
        self.assertSignatureRefused("bkf unit launch claude --model x a.md", "bkf unit launch claude --model=x b.md")
        self.assertSignatureAllowed("bkf unit launch claude --model=x a.md", "bkf unit launch claude --model=y b.md")

    def test_dir_unit_and_fresh_do_not_change_the_signature(self):
        self.assertSignatureRefused(
            "bkf unit launch claude --dir units --fresh a.md",
            "bkf unit launch claude --unit=u1 b.md",
        )

    def test_old_numeric_state_file_is_no_previous_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / "s1.launch").write_text("100.0\n", encoding="utf-8")
            with unittest.mock.patch("launch_guard.time.time", return_value=100.5):
                self.assertIsNone(self._session_call("bkf unit launch claude a.md", state_dir))

    def test_state_file_records_time_and_signature(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            with unittest.mock.patch("launch_guard.time.time", return_value=100.0):
                self.assertIsNone(self._session_call("bkf unit launch claude --model=sonnet a.md", state_dir))
            state = json.loads((state_dir / "s1.launch").read_text(encoding="utf-8"))
            self.assertEqual(state, {"time": 100.0, "signature": ["claude", "sonnet", None]})

    def test_non_launch_call_never_touches_state_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            self.assertIsNone(self._session_call("ls", state_dir))
            self.assertEqual(list(state_dir.iterdir()), [])


class LaunchGuardExpansionTests(unittest.TestCase):
    def test_a_launch_that_bash_expands_in_an_unquoted_heredoc_is_seen(self):
        words = [w for w, _ in launch_guard.command_segments("cat <<EOF\n$(bkf launch claude --dir .)\nEOF")]
        self.assertIn(["bkf", "launch", "claude", "--dir", "."], words)

    def test_a_launch_in_a_quoted_heredoc_body_is_text(self):
        words = [w for w, _ in launch_guard.command_segments("cat <<'EOF'\n$(bkf launch claude --dir .)\nEOF")]
        self.assertNotIn(["bkf", "launch", "claude", "--dir", "."], words)


if __name__ == "__main__":
    unittest.main()
