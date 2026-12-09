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
        for sandbox in ("workspace-write", "read-only"):
            arguments = agent.ClaudeBackend().command(claude_request(sandbox))[0][1:]
            self.assertIn("--strict-mcp-config", arguments)
            settings = json.loads(arguments[arguments.index("--settings") + 1])
            self.assertEqual(settings["enabledPlugins"], {"vercel@official": False})
            self.assertEqual("sandbox" in settings, sandbox == "workspace-write")

    def test_unreadable_user_settings_disable_no_plugin(self):
        (self.config / "settings.json").write_text("{not json", encoding="utf-8")
        arguments = agent.ClaudeBackend().command(claude_request("read-only"))[0][1:]
        self.assertNotIn("--settings", arguments)
        self.assertIn("--strict-mcp-config", arguments)

    def test_workspace_write_allows_writes_under_the_directory_and_a_sandboxed_bash(self):
        arguments = agent.ClaudeBackend().command(claude_request("workspace-write"))[0][1:]
        self.assertEqual(arguments[:3], ["-p", "--output-format", "stream-json"])
        self.assertIn("--no-session-persistence", arguments)
        self.assertEqual(arguments[arguments.index("--permission-mode") + 1], "dontAsk")
        allowed = arguments[arguments.index("--allowedTools") + 1].split(",")
        self.assertIn("Write(./**)", allowed)
        self.assertIn("Edit(./**)", allowed)
        self.assertIn("Bash", allowed)
        self.assertNotIn("Write", allowed)
        sandbox = json.loads(arguments[arguments.index("--settings") + 1])["sandbox"]
        self.assertTrue(sandbox["enabled"])
        self.assertFalse(sandbox["allowUnsandboxedCommands"])

    def test_persist_keeps_the_session_instead_of_no_session_persistence(self):
        arguments = agent.ClaudeBackend().command(claude_request("workspace-write", persist=True))[0][1:]
        self.assertNotIn("--no-session-persistence", arguments)
        self.assertNotIn("--resume", arguments)

    def test_read_only_allows_no_write_and_no_bash(self):
        arguments = agent.ClaudeBackend().command(claude_request("read-only"))[0][1:]
        self.assertEqual(arguments[arguments.index("--allowedTools") + 1], "Read,Glob,Grep")
        self.assertNotIn("--settings", arguments)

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
