import sys
import unittest
from pathlib import Path

TOOLING = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLING))

from git_guard import REASON, check  # noqa: E402


def call(command, tool="Bash"):
    return check({"tool_name": tool, "tool_input": {"command": command}})


class GitGuardTests(unittest.TestCase):
    def test_discarding_commands_ask(self):
        for command in (
            "git branch -D old",
            "git -C /tmp/x branch -D old",
            "git branch -d -f old",
            "git branch --delete --force old",
            "git worktree remove --force ../wt",
            "git worktree remove -f ../wt",
            "git clean -fd",
            "git reset --hard HEAD~1",
            "git push --force origin main",
            "git push -f",
            "cd x && git branch -D old",
            "bash -c 'git branch -D old'",
            "timeout 60 git reset --hard",
            "timeout -k 5 60 git clean -fd",
            "gtimeout 60 git push --force",
        ):
            result = call(command)
            self.assertIsNotNone(result, command)
            self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "ask", command)

    def test_safe_commands_pass(self):
        for command in (
            "git branch -d merged",
            "git branch",
            "git branch -a",
            "git worktree remove ../wt",
            "git worktree list",
            "git reset HEAD file",
            "git push origin main",
            "git status",
            "echo git branch -D old",
            "grep 'git clean' notes.md",
        ):
            self.assertIsNone(call(command), command)

    def test_other_tools_pass(self):
        self.assertIsNone(call("git branch -D old", tool="Read"))

    def agy_call(self, command, tool="run_command"):
        return check({
            "hookEventName": "PreToolUse",
            "conversationId": "c1",
            "toolCall": {"name": tool, "args": {"CommandLine": command}},
        })

    def test_agy_discarding_commands_force_ask(self):
        for command in (
            "git branch -D old",
            "git worktree remove -f ../wt",
            "git clean -fd",
            "git reset --hard HEAD~1",
            "git push --force origin main",
        ):
            result = self.agy_call(command)
            self.assertEqual(result, {"decision": "force_ask", "reason": REASON}, command)
            self.assertNotIn("hookSpecificOutput", result)

    def test_agy_safe_commands_other_tools_and_malformed_pass(self):
        self.assertIsNone(self.agy_call("git status"))
        self.assertIsNone(self.agy_call("git branch -d merged"))
        self.assertIsNone(self.agy_call("git branch -D old", tool="read_file"))
        self.assertIsNone(check({"conversationId": "c1"}))
        self.assertIsNone(check({"toolCall": {"name": "run_command", "args": "bad"}}))


class GitGuardExpansionTests(unittest.TestCase):
    def test_a_discard_that_bash_expands_in_an_unquoted_heredoc_is_asked(self):
        command = "cat <<EOF\n$(git reset --hard)\nEOF"
        self.assertIsNotNone(check({"tool_name": "Bash", "tool_input": {"command": command}}))

    def test_a_discard_in_a_quoted_heredoc_body_is_text(self):
        command = "cat <<'EOF'\n$(git reset --hard)\nEOF"
        self.assertIsNone(check({"tool_name": "Bash", "tool_input": {"command": command}}))


if __name__ == "__main__":
    unittest.main()
