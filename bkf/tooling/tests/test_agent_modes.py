import sys
import unittest
import contextlib
import io
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent_modes
from agent_modes import bash_is_readonly


class GitStash(unittest.TestCase):
    def test_stash_that_moves_changes_is_detected(self):
        for command in [
            "git stash", "git stash -q 2>/dev/null; echo '(not stashing - skip)'", "git stash pop",
            "git stash push -m x", "git -C /repo stash", "ls && git stash apply", "git stash drop", "git stash clear",
            "git stash $(", 
        ]:
            with self.subTest(command=command):
                self.assertIn("git stash is blocked", agent_modes.git_guard_reason(command))

    def test_other_commands_are_not(self):
        for command in [
            "git stash list", "git stash show -p", "git -C r stash list", 'echo "git stash"',
            "git status", "grep stash f", "git log --stat",
        ]:
            with self.subTest(command=command):
                self.assertIsNone(agent_modes.git_guard_reason(command))


class GitRebase(unittest.TestCase):
    def test_rebase_and_rebasing_pull_are_detected(self):
        for command in [
            "git rebase main", "git -C x rebase -i HEAD~2", "git rebase", "git pull --rebase",
            "git pull -r", "git pull -rv origin", "git pull --rebase=merges", "git fetch && git rebase main",
            "git rebase --abort --onto x", "git rebase \"x",
        ]:
            with self.subTest(command=command):
                self.assertIn("bkf merge", agent_modes.git_guard_reason(command))

    def test_abort_quit_and_other_pulls_are_not(self):
        for command in [
            "git rebase --abort", "git rebase --quit", "git pull", "git pull --rebase=false",
            "git pull -Xtheirs", "git pull --no-rebase", "git log --grep rebase",
            "git -c pull.rebase=true pull", 'git commit -m "rebase later"',
            "cat <<'EOF'\ngit rebase main\nEOF", "echo 'git pull --rebase'",
        ]:
            with self.subTest(command=command):
                self.assertIsNone(agent_modes.git_guard_reason(command))

    def test_hook_denies_rebase_in_every_mode(self):
        out = io.StringIO()
        data = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "s-none",
                "tool_input": {"command": "git rebase main"}}
        with contextlib.redirect_stdout(out):
            agent_modes.on_tool(data)
        self.assertIn("deny", out.getvalue())
        self.assertIn("! git rebase", out.getvalue())

    def test_hook_denies_in_every_mode(self):
        data = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "s-none",
                "tool_input": {"command": "git stash"}}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            agent_modes.on_tool(data)
        self.assertIn("deny", out.getvalue())


class HeredocBodies(unittest.TestCase):
    def test_a_heredoc_body_that_mentions_the_guards_is_data(self):
        command = "cat > f <<'EOF'\nthe git guards (stash, git rebase)\ngit rebase main\nEOF"
        self.assertEqual(agent_modes.git_invocations(command), [])
        self.assertIsNone(agent_modes.git_guard_reason(command))

    def test_a_git_rebase_after_the_heredoc_is_still_denied(self):
        command = "cat > f <<'EOF'\nthe git guards (stash, git rebase)\ngit rebase main\nEOF\ngit rebase main"
        self.assertIn("git rebase is blocked", agent_modes.git_guard_reason(command))

    def test_an_unparsed_command_does_not_read_a_heredoc_body(self):
        command = "cat > f <<'EOF'\ngit guards (stash)\nEOF\necho $("
        self.assertIsNone(agent_modes.git_invocations(command))
        self.assertIsNone(agent_modes.git_guard_reason(command))

    def test_a_quoted_or_here_string_marker_does_not_hide_the_next_line(self):
        for command in ('echo "<<X"\ngit rebase main\nX', 'cat <<< "X"\ngit rebase main'):
            with self.subTest(command=command):
                self.assertIn("git rebase is blocked", agent_modes.git_guard_reason(command))

    def test_an_indented_closing_marker_ends_only_a_dash_heredoc(self):
        self.assertEqual(agent_modes.git_invocations("cat <<-'EOF'\n\tgit stash\n\tEOF\ngit status"), [("status", [])])
        self.assertEqual(agent_modes.git_invocations("cat <<'EOF'\n  EOF\ngit status"), [])


class ReadonlyBash(unittest.TestCase):
    def check(self, commands, expected):
        for command in commands:
            with self.subTest(command=command):
                self.assertIs(bash_is_readonly(command), expected)

    def test_exploration_is_allowed(self):
        self.check([
            "ls -la",
            "cd /a/b && cat MAP.md | head -40; echo ----; ls ../x | head",
            "grep -rn foo . 2>/dev/null",
            "rg foo > /dev/null",
            "ls nope 2>&1 | head",
            "cat $(git rev-parse --show-toplevel)/MAP.md",
            "git -C /repo log --oneline | head",
            "git status && git diff HEAD~1",
            "git branch", "git branch -a", "git stash list", "git config --get user.name",
            "git worktree list", "git remote -v",
            "gh pr view 12", "gh issue list",
            "gh api repos/o/r/contents/f.md --jq .content | base64 -d",
            "gh api -X GET /x", "gh api --method GET /x", "gh api /x -H 'Accept: a' --paginate",
            "bkf validate .", "bkf inventory .", "bkf search foo",
            "sed -n 1,20p f", "awk '{print $1}' f", "test -f x && echo yes",
            "find . -name '*.py'", "sort f | uniq -c",
            "cat <<'EOF'\nhello\nEOF",
            "psql \"$DATABASE_URL\" -c 'SELECT 1'", "psql -Atc 'select * from audit_log limit 5;'",
            "psql --command='SHOW search_path' db", "psql db -c '\\d audit_log'", "psql db -c '\\df+'",
            "psql db -c 'EXPLAIN SELECT 1' | head",
            "psql db -c \"select pg_get_functiondef('f'::regproc)\"",
        ], True)

    def test_writes_are_blocked(self):
        self.check([
            "echo hi > f.txt", "echo hi >> f.txt", "cat a | tee b", "ls &> out",
            "rm -rf x", "mv a b", "cp a b", "mkdir d", "touch f", "chmod +x f",
            "git commit -m a", "git add .", "git push", "git checkout main",
            "git branch newbranch", "git branch -D old", "git tag v1", "git stash",
            "git stash pop", "git config user.name x", "git remote add o url",
            "git worktree add ../w", "git reset --hard",
            "gh pr create", "gh pr merge 1", "gh api -X POST /x",
            "gh api --method=DELETE /x", "gh api -XPATCH /x", "gh api /x -f a=b", "gh api /x -F a=b",
            "gh api /x --input body.json", "gh api graphql -f query=q",
            "bkf inventory . --write", "bkf hooks install --write",
            "sed -i s/a/b/ f", "find . -delete", "find . -exec rm {} +",
            "sort -o out in", "awk 'BEGIN{system(\"rm x\")}'", "awk '{print > \"f\"}' in",
            "cat $(rm -rf x)", "cd x && rm y", "python3 script.py", "npm install",
            "ls; rm x", "ls && touch x", "ls | xargs rm",
            "psql db", "psql db -f script.sql", "psql db -c 'DELETE FROM t'", "psql db -c 'select 1; drop table t'",
            "psql db -c 'WITH x AS (DELETE FROM t RETURNING *) SELECT * FROM x'",
            "psql db -c 'select * into t2 from t'", "psql db -c 'EXPLAIN ANALYZE DELETE FROM t'",
            "psql db -c 'select nextval(\"s\")'", "psql db -c '\\! rm x'", "psql db -c '\\copy t to f'",
            "psql db -c 'select 1' -o out.txt", "psql db -c 'select 1' -L log", "psql db < script.sql",
        ], False)

    def test_quoted_shell_syntax_is_not_split_or_treated_as_a_redirect(self):
        self.check([
            'grep -E "a|b" file',
            "rg 'foo|bar' .",
            'echo "a > b"',
            "echo 'x; rm y'",
            'grep "x" file | head',
            "echo '$(rm x)'",
            'cat "my file.md"',
        ], True)

    def test_unquoted_shell_syntax_and_unsafe_substitutions_are_blocked(self):
        self.check([
            "ls; rm x",
            'grep "x" file | rm y',
            "echo a > b",
            'echo "a" > b',
            'echo "$(rm x)"',
            'echo "`rm x`"',
            "cat <(rm x)",
            'echo "abc',
            "ls && touch x",
            "cat a | tee b",
        ], False)


class FailureOutput(unittest.TestCase):
    def test_invalid_input_is_reported_and_does_not_raise(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(agent_modes.sys, "stdin", io.StringIO("not json")):
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                agent_modes.main()
        output = json.loads(stdout.getvalue())
        self.assertIn("systemMessage", output)
        self.assertIn("modes failed", output["systemMessage"])
        self.assertIn(output["systemMessage"], stderr.getvalue())


class PromptModes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        patcher = patch.object(agent_modes, "STATE_DIR", self.state)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_hook(self, data):
        stdout = io.StringIO()
        with patch.object(agent_modes.sys, "stdin", io.StringIO(json.dumps(data))):
            with contextlib.redirect_stdout(stdout):
                agent_modes.main()
        return stdout.getvalue()

    def prompt(self, value):
        return self.run_hook({"hook_event_name": "UserPromptSubmit", "session_id": "s", "prompt": value})

    def test_w_injects_implement_and_stores_mode(self):
        output = self.prompt("w: build it")
        self.assertIn("MODE: IMPLEMENT", output)
        self.assertIn("'w:'", output)
        self.assertEqual(json.loads(agent_modes.state_file("s").read_text())["mode"], "w")

    def test_t_injects_talk_and_blocks_mutating_tool(self):
        output = self.prompt("t: discuss this")
        self.assertIn("MODE: TALK / BRAINSTORM", output)
        self.assertEqual(json.loads(agent_modes.state_file("s").read_text())["mode"], "t")
        blocked = self.run_hook({"hook_event_name": "PreToolUse", "session_id": "s", "tool_name": "Write"})
        decision = json.loads(blocked)
        self.assertEqual(decision["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_g_is_an_ordinary_prompt_with_no_mode(self):
        self.prompt("t: discuss this")
        output = self.prompt("g: fix the typo")
        self.assertEqual(output, "")
        self.assertNotIn("WORKTREE", self.prompt("G: again"))
        self.assertFalse(agent_modes.state_file("s").exists())
        allowed = self.run_hook({"hook_event_name": "PreToolUse", "session_id": "s", "tool_name": "Write"})
        self.assertEqual(allowed, "")

    def test_uppercase_prefixes_work(self):
        self.assertIn("MODE: IMPLEMENT", self.prompt("W: implement"))
        self.assertEqual(json.loads(agent_modes.state_file("s").read_text())["mode"], "w")
        self.assertIn("MODE: TALK / BRAINSTORM", self.prompt("T: talk"))
        self.assertEqual(json.loads(agent_modes.state_file("s").read_text())["mode"], "t")

    def test_i_and_n_are_free_and_clear_saved_mode(self):
        for prefix in ("i:", "n:"):
            with self.subTest(prefix=prefix):
                path = agent_modes.state_file("s")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('{"mode":"t"}')
                self.assertEqual(self.prompt(prefix + " idea or implement"), "")
                self.assertFalse(path.exists())

    def test_other_prompt_text_does_not_match(self):
        for prompt in ("wait: x", "Tell me"):
            with self.subTest(prompt=prompt):
                path = agent_modes.state_file("s")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('{"mode":"t"}')
                self.assertEqual(self.prompt(prompt), "")
                self.assertFalse(path.exists())


class AntigravityModes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        patcher = patch.object(agent_modes, "STATE_DIR", self.state)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_hook(self, data):
        stdout = io.StringIO()
        with patch.object(agent_modes.sys, "stdin", io.StringIO(json.dumps(data))):
            with contextlib.redirect_stdout(stdout):
                agent_modes.main()
        raw = stdout.getvalue()
        return json.loads(raw) if raw.strip() else None

    def pre_invocation(self, prompt, turn=10, conversation_id="agy-conv"):
        payload = {
            "hookEventName": "PreInvocation",
            "conversationId": conversation_id,
            "lastUserInput": prompt,
        }
        if turn is not None:
            payload["initialNumSteps"] = turn
        return self.run_hook(payload)

    def pre_tool_use(self, name, args=None, conversation_id="agy-conv"):
        return self.run_hook({
            "hookEventName": "PreToolUse",
            "conversationId": conversation_id,
            "toolCall": {"name": name, "args": args or {}},
        })

    def test_prefixes_inject_steps_and_save_mode_with_turn(self):
        for prefix, mode in [("w: build it", "w"), ("t: discuss this", "t")]:
            with self.subTest(mode=mode):
                out = self.pre_invocation(prefix, turn=10, conversation_id=f"c-{mode}")
                self.assertEqual(out, {
                    "injectSteps": [{"systemMessage": {"systemMessage": agent_modes.INSTRUCTIONS[mode]}}]
                })
                saved = json.loads(agent_modes.state_file(f"c-{mode}").read_text())
                self.assertEqual(saved, {"mode": mode, "turn": 10})

    def test_per_turn_dedupe_and_new_turn_clearing(self):
        first = self.pre_invocation("t: discuss this", turn=10)
        self.assertIn("injectSteps", first)

        second = self.pre_invocation("t: discuss this", turn=10)
        self.assertEqual(second, {})
        self.assertEqual(json.loads(agent_modes.state_file("agy-conv").read_text()), {"mode": "t", "turn": 10})

        third = self.pre_invocation("unprefixed follow-up", turn=10)
        self.assertEqual(third, {})
        self.assertEqual(json.loads(agent_modes.state_file("agy-conv").read_text()), {"mode": "t", "turn": 10})

        fourth = self.pre_invocation("now implement it", turn=11)
        self.assertEqual(fourth, {})
        self.assertEqual(json.loads(agent_modes.state_file("agy-conv").read_text()), {"mode": None, "turn": 11})

    def test_unprefixed_without_turn_unlinks_state_and_handles_non_string_prompt(self):
        self.pre_invocation("t: talk", turn=5)
        self.assertTrue(agent_modes.state_file("agy-conv").exists())

        out = self.pre_invocation(None, turn=None)
        self.assertEqual(out, {})
        self.assertFalse(agent_modes.state_file("agy-conv").exists())

    def test_bool_initial_num_steps_is_not_treated_as_int(self):
        self.pre_invocation("t: talk", turn=1)
        out = self.pre_invocation("w: override", turn=True)
        self.assertIn("injectSteps", out)
        saved = json.loads(agent_modes.state_file("agy-conv").read_text())
        self.assertEqual(saved, {"mode": "w", "turn": None})

    def test_git_stash_denied_in_every_mode(self):
        out = self.pre_tool_use("run_command", {"CommandLine": "git stash"})
        self.assertEqual(out.get("decision"), "deny")
        self.assertIn("git stash", out.get("reason", ""))
        self.assertNotIn("hookSpecificOutput", out)

    def test_git_rebase_denied_in_every_mode(self):
        self.pre_invocation("w: build it", turn=1)
        out = self.pre_tool_use("run_command", {"CommandLine": "git pull --rebase"})
        self.assertEqual(out.get("decision"), "deny")
        self.assertIn("bkf merge", out.get("reason", ""))
        self.assertNotIn("hookSpecificOutput", out)

    def test_talk_mode_blocks_mutating_tools_and_commands(self):
        self.pre_invocation("t: brainstorm", turn=1)
        for tool_name in (
            "write_file",
            "edit_file",
            "write_to_file",
            "replace_file_content",
            "multi_replace_file_content",
        ):
            with self.subTest(tool=tool_name):
                out = self.pre_tool_use(tool_name, {"TargetFile": "x.py"})
                self.assertEqual(out.get("decision"), "deny")
                self.assertIn("Talk mode", out.get("reason", ""))
                self.assertNotIn("hookSpecificOutput", out)

        cmd_out = self.pre_tool_use("run_command", {"CommandLine": "rm -rf x"})
        self.assertEqual(cmd_out.get("decision"), "deny")
        self.assertNotIn("hookSpecificOutput", cmd_out)

    def test_talk_mode_allows_readonly_tools_and_commands_with_empty_stdout(self):
        self.pre_invocation("t: brainstorm", turn=1)
        self.assertIsNone(self.pre_tool_use("read_file", {"Path": "a.py"}))
        self.assertIsNone(self.pre_tool_use("run_command", {"CommandLine": "git status"}))

    def test_implement_mode_allows_mutating_tools_with_empty_stdout(self):
        self.pre_invocation("w: build it", turn=1)
        self.assertIsNone(self.pre_tool_use("write_file", {"Path": "a.py"}))
        self.assertIsNone(self.pre_tool_use("run_command", {"CommandLine": "rm -f tmp.txt"}))


class BashExpansions(unittest.TestCase):
    """bash runs $(...) and backticks outside single quotes and in unquoted heredoc bodies, so the guards read those."""

    def test_unquoted_heredoc_expansions_are_checked_by_the_git_guard(self):
        for command in ("cat <<EOF\n$(git rebase main)\nEOF", "cat <<EOF\n`git rebase main`\nEOF",
                        "cat <<EOF\nit's `git rebase main`\nEOF"):
            with self.subTest(command):
                self.assertIn("git rebase is blocked", agent_modes.git_guard_reason(command))

    def test_quoted_heredoc_bodies_and_single_quotes_are_text(self):
        for command in ("cat <<'EOF'\n$(git rebase main)\nEOF", "cat <<'EOF'\n`git rebase main`\nEOF",
                        "echo '$(git rebase main)'", "printf '%s' 'run `git rebase main` later'"):
            with self.subTest(command):
                self.assertIsNone(agent_modes.git_guard_reason(command))

    def test_an_unquoted_heredoc_expansion_is_not_read_only(self):
        self.assertFalse(bash_is_readonly("cat <<EOF\n`rm -f x`\nEOF"))
        self.assertTrue(bash_is_readonly("cat <<'EOF'\n`rm -f x`\nEOF"))
        self.assertTrue(bash_is_readonly("echo '`rm -f x`'"))

    def test_expansions_lists_what_bash_runs(self):
        self.assertEqual(agent_modes.expansions("echo $(a b) `c d`"), ["a b", "c d"])
        self.assertEqual(agent_modes.expansions("echo '$(a b)'"), [])
        self.assertEqual(agent_modes.expansions("cat <<EOF\n`x`\nEOF"), ["x"])
        self.assertEqual(agent_modes.expansions("cat <<'EOF'\n`x`\nEOF"), [])


if __name__ == "__main__":
    unittest.main()
