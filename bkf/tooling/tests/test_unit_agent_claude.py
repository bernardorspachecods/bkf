import json
import os
import pathlib
import subprocess
import tempfile
import time
import unittest

import claude_harness
import unit_agent as agent
from unit_agent import AgentRequest


def claude_request(sandbox, directory, **options):
    return AgentRequest(str(directory), "haiku", "high", sandbox, None, "/m", "", **options)


GIT_ENVIRONMENT = {
    **os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_EDITOR": "true",
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
}


def git(*arguments, check=True):
    return subprocess.run(["git", *arguments], check=check, capture_output=True, env=GIT_ENVIRONMENT)


def denied_writes(argv):
    return json.loads(argv[argv.index("--settings") + 1])["sandbox"]["filesystem"]["denyWrite"]


def sandbox_writes(argv):
    return json.loads(argv[argv.index("--settings") + 1])["sandbox"]["filesystem"]["allowWrite"]


class ClaudeBackendTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp.name)
        self.config = self.root / "claude-config"
        self.config.mkdir()
        self.saved_config = os.environ.get("CLAUDE_CONFIG_DIR")
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.config)
        self.checkout = self.root / "checkout"
        git("init", "-q", str(self.checkout))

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
        arguments = agent.ClaudeBackend().command(claude_request("workspace-write", self.checkout))[0][1:]
        self.assertIn("--strict-mcp-config", arguments)
        settings = json.loads(arguments[arguments.index("--settings") + 1])
        self.assertEqual(settings["enabledPlugins"], {"vercel@official": False})

    def test_unreadable_user_settings_disable_no_plugin(self):
        (self.config / "settings.json").write_text("{not json", encoding="utf-8")
        arguments = agent.ClaudeBackend().command(claude_request("workspace-write", self.checkout))[0][1:]
        settings = json.loads(arguments[arguments.index("--settings") + 1])
        self.assertNotIn("enabledPlugins", settings)
        self.assertIn("--strict-mcp-config", arguments)

    def test_the_launch_arguments_are_the_harness_arguments_plus_the_sandbox(self):
        import claude_harness

        argv, uses_stdin = agent.ClaudeBackend().command(claude_request("workspace-write", self.checkout))
        self.assertTrue(uses_stdin)
        self.assertEqual(argv[:5], ["claude", "-p", "--output-format", "stream-json", "--verbose"])
        self.assertEqual(argv[5:13], [
            "--model", "haiku", "--effort", "high", "--permission-mode", "dontAsk", "--allowedTools", "Bash,Read",
        ])
        harness = claude_harness.arguments(str(self.checkout), extra_settings=agent.claude_sandbox(self.checkout))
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

    def test_a_plain_checkout_denies_its_git_state_and_leaves_its_objects_writable(self):
        argv, _ = agent.ClaudeBackend().command(claude_request("workspace-write", self.checkout))
        denied = denied_writes(argv)
        common = os.path.realpath(self.checkout / ".git")
        for name in ("HEAD", "HEAD.lock", "index", "index.lock", "refs", "packed-refs", "logs", "config", "hooks"):
            self.assertIn(os.path.join(common, name), denied)
        self.assertNotIn(common, denied)
        self.assertNotIn(os.path.join(common, "objects"), denied)

    def test_a_worktree_checkout_denies_its_own_git_dir_and_the_common_state(self):
        git("-C", str(self.checkout), "commit", "-q", "--allow-empty", "-m", "base")
        tree = self.root / "unit" / "worktree"
        git("-C", str(self.checkout), "worktree", "add", "-q", "--detach", str(tree))
        argv, _ = agent.ClaudeBackend().command(claude_request("workspace-write", tree))
        denied = denied_writes(argv)
        common = os.path.realpath(self.checkout / ".git")
        self.assertIn(os.path.join(common, "worktrees", "worktree"), denied)
        for name in ("worktrees", "HEAD", "refs", "packed-refs", "logs", "config"):
            self.assertIn(os.path.join(common, name), denied)
        self.assertNotIn(common, denied)
        self.assertNotIn(os.path.join(common, "objects"), denied)

    def test_every_entry_git_creates_after_the_launch_is_denied_except_objects(self):
        repo, folder = str(self.checkout), self.checkout / ".git"
        denied = set(agent.git_state_paths(self.checkout))
        found = set()

        def run(*arguments, check=True):
            git("-C", repo, *arguments, check=check)
            found.update(os.listdir(folder))

        (self.checkout / "f").write_text("base\n")
        run("add", "f")
        run("commit", "-q", "-m", "base")
        run("tag", "-a", "-m", "t", "v1")
        run("notes", "add", "-m", "n")
        for branch in ("one", "two"):
            run("checkout", "-q", "-b", branch, "v1")
            (self.checkout / "f").write_text(branch + "\n")
            run("commit", "-q", "-am", branch)
        (self.checkout / "f").write_text("dirty\n")
        run("stash", "-q")
        run("merge", "one", check=False)
        run("merge", "--abort")
        run("cherry-pick", "one", check=False)
        run("cherry-pick", "--abort")
        run("rebase", "one", check=False)
        run("rebase", "--abort")
        run("bisect", "start", "two", "v1")
        run("bisect", "reset")
        run("worktree", "add", "-q", "--detach", str(self.root / "other"))
        run("pack-refs", "--all")
        run("gc", "-q")
        happened = {"MERGE_HEAD", "CHERRY_PICK_HEAD", "rebase-merge", "REBASE_HEAD", "BISECT_LOG", "packed-refs",
                    "worktrees", "ORIG_HEAD"}
        self.assertLessEqual(happened, found)
        common = os.path.realpath(folder)
        missing = sorted(name for name in found - {"objects"} if os.path.join(common, name) not in denied)
        self.assertEqual(missing, [], "add these names to unit_agent.GIT_STATE_NAMES")

    def test_a_launch_outside_a_git_checkout_is_refused(self):
        with self.assertRaisesRegex(agent.RunError, "git directories of"):
            agent.ClaudeBackend().command(claude_request("workspace-write", self.root / "plain"))

    def test_the_homelab_queue_is_writable_only_on_a_homelab_machine(self):
        home = self.root / "home"
        (home / ".homelab").mkdir(parents=True)
        saved = os.environ.get("HOME")
        os.environ["HOME"] = str(home)
        try:
            argv, _ = agent.ClaudeBackend().command(claude_request("workspace-write", self.checkout))
            self.assertEqual(sandbox_writes(argv), [])
            (home / ".homelab" / "machine").write_text("devlab\n")
            argv, _ = agent.ClaudeBackend().command(claude_request("workspace-write", self.checkout))
            self.assertEqual(sandbox_writes(argv), [os.path.realpath(home / ".homelab" / "queue")])
            self.assertTrue(os.path.isabs(sandbox_writes(argv)[0]))
        finally:
            if saved is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = saved

    def test_a_resume_id_resumes_the_session_and_keeps_the_others(self):
        argv, _ = agent.ClaudeBackend().command(claude_request("workspace-write", self.checkout, resume_id="sess-1"))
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
        self.assertNotIn("BKF_SANDBOXED", agent.ClaudeBackend().environment({}))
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
