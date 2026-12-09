import json
import os
import pathlib
import tempfile
import time
import unittest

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
            "--model", "haiku", "--effort", "high", "--permission-mode", "dontAsk", "--allowedTools", "Bash",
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
            "PATH": "/bin", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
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

    def test_the_backend_comes_from_the_name_then_the_environment_then_codex(self):
        saved = os.environ.pop("BKF_UNIT_BACKEND", None)
        try:
            self.assertIs(agent.get_backend(None), agent.CodexBackend)
            os.environ["BKF_UNIT_BACKEND"] = "claude"
            self.assertIs(agent.get_backend(None), agent.ClaudeBackend)
            self.assertIs(agent.get_backend("codex"), agent.CodexBackend)
        finally:
            os.environ.pop("BKF_UNIT_BACKEND", None)
            if saved is not None:
                os.environ["BKF_UNIT_BACKEND"] = saved

    def test_claude_is_a_registered_backend(self):
        self.assertIs(agent.get_backend("claude"), agent.ClaudeBackend)


if __name__ == "__main__":
    unittest.main()
