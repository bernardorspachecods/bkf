import sys
import unittest
from pathlib import Path

TOOLING = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLING))

from agent_guard import REASON, check  # noqa: E402


def agent(tool="Agent", **tool_input):
    return check({"tool_name": tool, "tool_input": tool_input})


class AgentGuardTests(unittest.TestCase):
    def assertDenied(self, result):
        self.assertIsNotNone(result)
        output = result["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PreToolUse")
        self.assertEqual(output["permissionDecision"], "deny")
        self.assertEqual(output["permissionDecisionReason"], REASON)

    def test_a_foreground_launch_is_the_only_allowed_value(self):
        self.assertIsNone(agent(run_in_background=False, prompt="p"))
        self.assertDenied(agent(prompt="p"))
        self.assertDenied(agent(run_in_background=True, prompt="p"))
        self.assertDenied(agent(run_in_background=None, prompt="p"))
        self.assertDenied(agent(run_in_background="false", prompt="p"))
        self.assertDenied(agent(run_in_background=0, prompt="p"))

    def test_the_older_task_name_is_denied_the_same_way(self):
        self.assertIsNone(agent("Task", run_in_background=False))
        self.assertDenied(agent("Task"))
        self.assertDenied(agent("Task", run_in_background=True))

    def test_a_remote_agent_is_allowed(self):
        self.assertIsNone(agent(isolation="remote"))
        self.assertIsNone(agent(isolation="remote", run_in_background=True))

    def test_another_tool_is_ignored(self):
        self.assertIsNone(check({"tool_name": "Bash", "tool_input": {"command": "echo hi"}}))
        self.assertIsNone(check({"tool_name": "Monitor", "tool_input": {"command": "tail -f x"}}))
        self.assertIsNone(check({"tool_name": "Bash"}))

    def test_a_subagent_call_is_denied_the_same_way(self):
        data = {"tool_name": "Agent", "tool_input": {"prompt": "p"}, "agent_id": "a1"}
        self.assertDenied(check(data))
        data = {"tool_name": "Agent", "tool_input": {"prompt": "p", "run_in_background": False}, "agent_id": "a1"}
        self.assertIsNone(check(data))

    def test_a_call_without_tool_input_is_denied(self):
        self.assertDenied(check({"tool_name": "Agent"}))


if __name__ == "__main__":
    unittest.main()
