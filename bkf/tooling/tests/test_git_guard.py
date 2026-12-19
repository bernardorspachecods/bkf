import os
import subprocess
import sys
import tempfile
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


class GitGuardWorkInDefaultTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = os.path.realpath(temporary.name)
        self.repo = os.path.join(self.root, "repo")
        self.git(self.root, "init", "-q", "-b", "main", "repo")
        self.commit("first")
        self.git(self.repo, "branch", "merged")
        self.git(self.repo, "worktree", "add", "-q", "../landed", "merged")
        self.git(self.repo, "worktree", "add", "-q", "-b", "open", "../open")
        self.commit("work of its own", self.path("open"))

    def git(self, cwd, *args):
        subprocess.run(
            ["git", "-C", cwd, "-c", "user.name=t", "-c", "user.email=t@t", *args],
            check=True, capture_output=True,
        )

    def path(self, name):
        return os.path.join(self.root, name)

    def commit(self, message, cwd=None):
        self.git(cwd or self.repo, "commit", "-q", "--allow-empty", "-m", message)

    def call(self, command, cwd=None):
        return check({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd or self.repo})

    def test_work_already_in_the_default_branch_passes(self):
        for command in (
            "git branch -D merged",
            "git branch -D merged 2>/dev/null",
            "git branch -D merged > /dev/null",
            "git worktree remove --force ../landed",
            f"git -C {self.repo} worktree remove -f {self.path('landed')}",
            "git worktree remove --force ../landed && git branch -D merged",
            "cd .. && git -C repo branch -D merged",
            "timeout 30 git branch -D merged",
        ):
            self.assertIsNone(self.call(command), command)

    def test_work_not_in_the_default_branch_asks(self):
        for command in (
            "git branch -D open",
            "git branch -D merged open",
            "git branch -D main",
            "git branch -D missing",
            "git branch -D -r origin/merged",
            "git branch -D $BRANCH",
            "git worktree remove --force ../open",
            "git worktree remove --force ../missing",
            "git worktree remove --force $WT",
        ):
            self.assertIsNotNone(self.call(command), command)

    def test_a_worktree_with_uncommitted_files_asks(self):
        with open(os.path.join(self.path("landed"), "draft.txt"), "w") as handle:
            handle.write("not committed")
        self.assertIsNotNone(self.call("git worktree remove --force ../landed"))

    def test_a_directory_the_guard_cannot_follow_asks(self):
        for command in (
            "cd $SOMEWHERE && git branch -D merged",
            "cd ../open | true && git branch -D merged",
            "(cd .. && git -C repo branch -D merged)",
            "bash -c 'git branch -D merged'",
            "echo $(git branch -D merged)",
            "git --git-dir=.git branch -D merged",
        ):
            self.assertIsNotNone(self.call(command), command)

    def test_without_a_known_directory_it_asks(self):
        result = check({"tool_name": "Bash", "tool_input": {"command": "git branch -D merged"}})
        self.assertIsNotNone(result)
        self.assertIsNotNone(self.call("git branch -D merged", cwd="relative/path"))

    def test_other_discards_still_ask_on_merged_work(self):
        for command in ("git clean -fd", "git reset --hard main", "git push --force origin merged"):
            self.assertIsNotNone(self.call(command, cwd=self.path("landed")), command)


if __name__ == "__main__":
    unittest.main()
