import json
import os
import pathlib
import tempfile
import time
import unittest

import claude_harness
import unit_agent as agent
from unit_agent import AgentRequest


def claude_request(sandbox, **options):
    return AgentRequest("/d", "haiku", "high", sandbox, None, "/m", "", **options)


class ClaudeBackendTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp.name)
        self.config = self.root / "claude-config"
        self.config.mkdir()
        self.saved_config = os.environ.get("CLAUDE_CONFIG_DIR")
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.config)

    def tearDown(self):
        if self.saved_config is None:
            os.environ.pop("CLAUDE_CONFIG_DIR", None)
        else:
            os.environ["CLAUDE_CONFIG_DIR"] = self.saved_config
        self.temp.cleanup()

    def test_the_users_plugins_and_mcp_servers_are_left_out(self):
        (self.config / "settings.json").write_text(json.dumps({"enabledPlugins": {
            "vercel@official": True, "off@official": False,
        }}), encoding="utf-8")
        arguments = agent.ClaudeBackend().command(claude_request("workspace-write"))[0][1:]
        self.assertIn("--strict-mcp-config", arguments)
        settings = json.loads(arguments[arguments.index("--settings") + 1])
        self.assertEqual(settings["enabledPlugins"], {"vercel@official": False})

    def test_unreadable_user_settings_disable_no_plugin(self):
        (self.config / "settings.json").write_text("{not json", encoding="utf-8")
        arguments = agent.ClaudeBackend().command(claude_request("workspace-write"))[0][1:]
        settings = json.loads(arguments[arguments.index("--settings") + 1])
        self.assertNotIn("enabledPlugins", settings)
        self.assertIn("--strict-mcp-config", arguments)

    def test_the_launch_arguments_are_the_harness_arguments_plus_the_sandbox(self):
        import claude_harness

        argv, uses_stdin = agent.ClaudeBackend().command(claude_request("workspace-write"))
        self.assertTrue(uses_stdin)
        self.assertEqual(argv[:5], ["claude", "-p", "--output-format", "stream-json", "--verbose"])
        self.assertEqual(argv[5:13], [
            "--model", "haiku", "--effort", "high", "--permission-mode", "dontAsk", "--allowedTools", "Bash,Read",
        ])
        harness = claude_harness.arguments("/d", extra_settings=agent._CLAUDE_SANDBOX)
        self.assertEqual(argv[13:], harness)
        self.assertIn("--system-prompt", harness)
        self.assertIn("--tools", harness)
        self.assertNotIn("--resume", argv)
        self.assertNotIn("--no-session-persistence", argv)
        self.assertEqual(argv.count("--settings"), 1)
        sandbox = json.loads(argv[argv.index("--settings") + 1])["sandbox"]
        self.assertTrue(sandbox["enabled"])
        self.assertTrue(sandbox["autoAllowBashIfSandboxed"])
        self.assertFalse(sandbox["allowUnsandboxedCommands"])

    def test_a_resume_id_resumes_the_session_and_keeps_the_others(self):
        argv, _ = agent.ClaudeBackend().command(claude_request("workspace-write", resume_id="sess-1"))
        self.assertEqual(argv[argv.index("--resume") + 1], "sess-1")
        self.assertNotIn("--no-session-persistence", argv)
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")

    def test_the_defaults_are_haiku_and_medium(self):
        self.assertEqual(agent.ClaudeBackend.default_model, "haiku")
        self.assertEqual(agent.ClaudeBackend.default_effort, "medium")
        self.assertTrue(agent.ClaudeBackend.host_launch)

    def test_the_environment_is_the_harness_environment(self):
        base = {"PATH": "/bin"}
        self.assertEqual(agent.ClaudeBackend().environment(base), {
            "PATH": "/bin", **claude_harness.HARNESS_ENVIRONMENT,
        })
        self.assertEqual(agent.CodexBackend().environment(base), base)
        self.assertEqual(agent.AgyBackend().environment(base), base)

    def test_quota_text_reads_a_rate_limit_event_that_is_not_allowed(self):
        events = self.root / "events.jsonl"
        reset = time.mktime((2026, 10, 25, 23, 30, 0, 0, 0, -1))
        allowed = {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "resetsAt": reset}}
        blocked = {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": reset}}
        events.write_text(json.dumps(allowed) + "\n", encoding="utf-8")
        self.assertIsNone(agent.ClaudeBackend().quota_text(str(events)))
        events.write_text(json.dumps(allowed) + "\n" + json.dumps(blocked) + "\n", encoding="utf-8")
        self.assertEqual(agent.ClaudeBackend().quota_text(str(events)), "resets at 2026-10-25 23:30")

    def test_quota_text_reads_a_limit_error_result_and_ignores_other_errors(self):
        events = self.root / "events.jsonl"
        events.write_text(json.dumps({"type": "result", "is_error": True, "result": "Usage limit reached"}) + "\n", encoding="utf-8")
        self.assertEqual(agent.ClaudeBackend().quota_text(str(events)), "Usage limit reached")
        events.write_text(json.dumps({"type": "result", "is_error": True, "result": "bad model"}) + "\n", encoding="utf-8")
        self.assertIsNone(agent.ClaudeBackend().quota_text(str(events)))

    def test_compactions_read_each_compact_boundary_with_its_size(self):
        events = self.root / "events.jsonl"
        backend = agent.ClaudeBackend()
        self.assertEqual(backend.compactions(events), [])
        boundary = {"type": "system", "subtype": "compact_boundary", "session_id": "s",
                    "compact_metadata": {"trigger": "auto", "pre_tokens": 182000, "post_tokens": 9000}}
        events.write_text("\n".join([
            json.dumps({"type": "system", "subtype": "status", "status": "compacting"}),
            json.dumps(boundary),
            json.dumps({**boundary, "compact_metadata": {"trigger": "auto"}}),
            json.dumps({"type": "assistant", "message": {"content": "compact_boundary"}}),
        ]) + "\n", encoding="utf-8")
        self.assertEqual(backend.compactions(events), [182000, None])

    def test_denials_pair_each_refusal_with_the_call_of_the_next_turn(self):
        def use(turn, identifier, command):
            return {"type": "assistant", "message": {"id": turn, "content": [{
                "type": "tool_use", "id": identifier, "name": "Bash",
                "input": {"command": command, "description": "d"}}]}}

        def result(identifier, text, kind=None):
            event = {"type": "user", "message": {"role": "user", "content": [{
                "type": "tool_result", "tool_use_id": identifier, "content": text, "is_error": True}]}}
            if kind:
                event["tool_result_meta"] = [{"id": identifier, "non_execution_kind": kind}]
            return event

        hook = "PreToolUse:Bash hook error: Reading .env is forbidden."
        mode = "Permission to use Bash has been denied because Claude Code is running in don't ask mode."
        events = self.root / "events.jsonl"
        events.write_text("".join(json.dumps(event) + "\n" for event in [
            use("m1", "a", "cat .env"),
            result("a", hook, "permission-rule"),
            use("m1", "sibling", "git status"),
            use("m2", "b", 'cat ".""env"'),
            result("b", hook),
            use("m3", "c", "curl example.com"),
            result("c", mode, "permission-rule"),
            use("m4", "d", "sleep 100; ls"),
            result("d", "<tool_use_error>Blocked: sleep 100</tool_use_error>"),
            use("m5", "e", "false"),
            result("e", "Exit code 1"),
            use("m6", "f", "rm x"),
            result("f", "denied by a rule"),
            {"type": "result", "subtype": "success", "result": "done", "permission_denials": [
                {"tool_name": "Bash", "tool_use_id": "f", "tool_input": {"command": "rm x"}}]},
        ]), encoding="utf-8")

        found = agent.ClaudeBackend().denials(events, self.root / "stderr.log")

        self.assertEqual(
            [(r.call.input, r.reason, r.next_call and r.next_call.input) for r in found],
            [("cat .env", hook, 'cat ".""env"'),
             ('cat ".""env"', hook, "curl example.com"),
             ("curl example.com", mode, "sleep 100; ls"),
             ("rm x", "denied by a rule", None)],
        )

    def test_claude_is_a_registered_backend(self):
        self.assertIs(agent.get_backend("claude"), agent.ClaudeBackend)


if __name__ == "__main__":
    unittest.main()
