import sys
import unittest
from pathlib import Path

TOOLING = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLING))

from agent_guard import check  # noqa: E402


def agent(tool="Agent", **tool_input):
    return check({"tool_name": tool, "tool_input": tool_input})


class AgentGuardTests(unittest.TestCase):
    def assertRewritten(self, result, tool_input):
        self.assertIsNotNone(result)
        output = result["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PreToolUse")
        self.assertEqual(output["permissionDecision"], "allow")
        self.assertEqual(output["updatedInput"], {**tool_input, "run_in_background": False})

    def test_a_foreground_launch_is_left_alone(self):
        self.assertIsNone(agent(run_in_background=False, prompt="p"))

    def test_a_background_or_missing_flag_is_rewritten_to_foreground(self):
        self.assertRewritten(agent(prompt="p"), {"prompt": "p"})
        self.assertRewritten(agent(run_in_background=True, prompt="p"), {"run_in_background": True, "prompt": "p"})
        self.assertRewritten(agent(run_in_background=None, prompt="p"), {"run_in_background": None, "prompt": "p"})
        self.assertRewritten(agent(run_in_background="false", prompt="p"), {"run_in_background": "false", "prompt": "p"})
        self.assertRewritten(agent(run_in_background=0, prompt="p"), {"run_in_background": 0, "prompt": "p"})

    def test_the_original_tool_input_is_not_mutated(self):
        tool_input = {"prompt": "p", "run_in_background": True}
        result = check({"tool_name": "Agent", "tool_input": tool_input})
        self.assertEqual(tool_input, {"prompt": "p", "run_in_background": True})
        self.assertIsNot(result["hookSpecificOutput"]["updatedInput"], tool_input)

    def test_the_older_task_name_is_rewritten_the_same_way(self):
        self.assertIsNone(agent("Task", run_in_background=False))
        self.assertRewritten(agent("Task"), {})
        self.assertRewritten(agent("Task", run_in_background=True), {"run_in_background": True})

    def test_a_remote_agent_is_allowed(self):
        self.assertIsNone(agent(isolation="remote"))
        self.assertIsNone(agent(isolation="remote", run_in_background=True))

    def test_another_tool_is_ignored(self):
        self.assertIsNone(check({"tool_name": "Bash", "tool_input": {"command": "echo hi"}}))
        self.assertIsNone(check({"tool_name": "Monitor", "tool_input": {"command": "tail -f x"}}))
        self.assertIsNone(check({"tool_name": "Bash"}))

    def test_a_subagent_call_is_rewritten_the_same_way(self):
        data = {"tool_name": "Agent", "tool_input": {"prompt": "p"}, "agent_id": "a1"}
        self.assertRewritten(check(data), {"prompt": "p"})
        data = {"tool_name": "Agent", "tool_input": {"prompt": "p", "run_in_background": False}, "agent_id": "a1"}
        self.assertIsNone(check(data))

    def test_a_call_without_tool_input_is_rewritten_to_foreground_only(self):
        result = check({"tool_name": "Agent"})
        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "allow")
        self.assertEqual(result["hookSpecificOutput"]["updatedInput"], {"run_in_background": False})


if __name__ == "__main__":
    unittest.main()
