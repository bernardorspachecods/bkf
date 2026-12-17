from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import bkf_cli
import bkf_launch
import claude_harness

HAND = bkf_launch.bkf_command("hand")
import bkf_store
import session_prepare
import session_tmux
import session_worktree
from session_tmux import TmuxError, Window
from throwaway_tmux import requires_tmux_server

TOOLING = str(Path(__file__).resolve().parents[1])


GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


def make_repo(path: Path) -> None:
    path.mkdir(parents=True)
    env = {**os.environ, **GIT_IDENTITY}
    subprocess.run(["git", "-C", str(path), "init", "-q"], check=True, env=env)
    subprocess.run(["git", "-C", str(path), "commit", "-q", "--allow-empty", "-m", "init"],
                   check=True, env=env)


def declaration(prepare: list[str], launch: bool = True) -> str:
    return json.dumps({"worktree": {"prepare": prepare, "launch": launch}}) + "\n"


def make_declared_repo(path: Path, text: str) -> None:
    make_repo(path)
    (path / "bkf.json").write_text(text, encoding="utf-8")
    env = {**os.environ, **GIT_IDENTITY}
    subprocess.run(["git", "-C", str(path), "add", "bkf.json"], check=True, env=env)
    subprocess.run(["git", "-C", str(path), "commit", "-q", "-m", "declare"], check=True, env=env)


def store_files(store: Path) -> list[Path]:
    if not store.exists():
        return []
    return sorted(path for path in store.rglob("*") if path.is_file() and path.name not in (".lock", "sent-prompts.jsonl"))


def group_gone(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


class FakeWindows:
    def __init__(self, *, needs_attach: bool = False, error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self.needs_attach = needs_attach
        self.error = error

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return Window(session="fake-session", window_id="@7", needs_attach=self.needs_attach)


class FakeSessions:
    def __init__(self, *, server: bool = False, listing: str = "", pane: str | None = "%9") -> None:
        self.calls: list[list[str]] = []
        self.server = server
        self.listing = listing
        self.pane = pane

    def __call__(self, args, stdin=None):
        args = list(args)
        self.calls.append(args)
        if args[0] == "git":
            return session_tmux.Result(0, args[2] + "/.git\n", "")
        tmux_args = args[3:] if args[1] == "-L" else args[1:]
        if tmux_args[0] in ("set-option", "run-shell"):
            return session_tmux.Result(0, "", "")
        if tmux_args[0] == "display-message" and "#{pane_id}" in tmux_args:
            if self.pane is None:
                return session_tmux.Result(1, "", "can't find window")
            return session_tmux.Result(0, self.pane + "\n", "")
        if tmux_args[0] == "has-session" or not self.server:
            return session_tmux.Result(1, "", "no server running")
        return session_tmux.Result(0, self.listing, "")


class LaunchTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(os.path.realpath(directory.name))
        self.store = self.root / "store"
        self.repo = self.root / "repo"
        make_repo(self.repo)
        self.plain = self.root / "plain"
        self.plain.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name in ("claude", "codex", "agy"):
            script = self.bin / name
            script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            script.chmod(0o755)
        self.original_path = os.environ.get("PATH", "")
        environment = patch.dict(os.environ, {
            "BKF_STATE_DIR": str(self.store),
            "PATH": f"{self.bin}{os.pathsep}{self.original_path}",
        })
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("BKF_DELEGATED", "TMUX", "TMUX_PANE", "BKF_TMUX_SOCKET", "AGY_CLI_AUTO_COMPACT_OVERRIDE",
                     "CLAUDECODE"):
            os.environ.pop(name, None)
        self.windows = FakeWindows()
        opener = patch("session_tmux.open_window", self.windows)
        opener.start()
        self.addCleanup(opener.stop)
        self.sessions = FakeSessions()
        sessions = patch("session_tmux.default_runner", self.sessions)
        sessions.start()
        self.addCleanup(sessions.stop)
        self.tempdir = self.root / "tmp"
        self.tempdir.mkdir()
        temp = patch.object(tempfile, "tempdir", str(self.tempdir))
        temp.start()
        self.addCleanup(temp.stop)

    def launch(self, *arguments: str, stdin: str = "") -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr), \
                patch("sys.stdin", io.StringIO(stdin)):
            try:
                status = bkf_cli.main(["launch", *arguments])
            except SystemExit as exc:
                status = exc.code
        return status, stdout.getvalue(), stderr.getvalue()

    def write(self, name: str, text: str) -> str:
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    def command(self) -> str:
        return self.windows.calls[-1]["command"]

    def assertRefused(self, status: int, stderr: str, message: str) -> None:
        self.assertEqual(status, 1)
        self.assertTrue(stderr.startswith("bkf launch: "), stderr)
        self.assertEqual(stderr.count("\n"), 1)
        self.assertIn(message, stderr)
        self.assertEqual(self.windows.calls, [])
        self.assertEqual(store_files(self.store), [])

    def test_claude_command_with_every_option(self) -> None:
        prompt = self.write("p.md", "Hello\n")
        status, _, error = self.launch(
            "claude", "--dir", str(self.plain), "--prompt-file", prompt,
            "--model", "opus", "--effort", "high", "--name", "n", "--permission-mode", "plan",
        )
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(
            self.command(),
            f'{HAND} --name n --permission-mode plan --model opus --effort high "$(cat {shlex.quote(prompt)})"',
        )
        self.assertEqual(store_files(self.store), [])

    def test_claude_command_without_a_prompt(self) -> None:
        self.assertEqual(self.launch("claude", "--dir", str(self.plain))[0], 0)
        self.assertEqual(self.command(), HAND)

    def test_remote_control_is_placed_before_model(self) -> None:
        status, _, error = self.launch("claude", "--dir", str(self.plain),
                                       "--permission-mode", "plan", "--remote-control", "--model", "opus")
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(self.command(), f"{HAND} --permission-mode plan --remote-control --model opus")

    def test_codex_command(self) -> None:
        prompt = self.write("p.md", "Hello\n")
        status, _, _ = self.launch("codex", "--dir", str(self.plain), "--prompt-file", prompt,
                                   "--model", "gpt-x", "--effort", "high")
        self.assertEqual(status, 0)
        effort = shlex.quote('model_reasoning_effort="high"')
        self.assertEqual(self.command(), f'codex -m gpt-x -c {effort} "$(cat {shlex.quote(prompt)})"')

    def test_agy_command_with_every_option(self) -> None:
        prompt = self.write("p.md", "Hello\n")
        status, _, error = self.launch(
            "agy", "--dir", str(self.plain), "--prompt-file", prompt,
            "--remote-control", "--model", "gemini", "--effort", "high",
        )
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(
            self.command(),
            f'agy --remote-control --model gemini --effort high -i="$(cat {shlex.quote(prompt)})"',
        )

    def test_agy_command_without_a_prompt(self) -> None:
        status, _, error = self.launch("agy", "--dir", str(self.plain))
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(self.command(), "agy")

    def test_agy_sets_auto_compact_override_from_context_config_or_caller_env(self) -> None:
        fake_home = self.root / "home"
        context_path = fake_home / ".agent-hooks" / "context.json"
        context_path.parent.mkdir(parents=True)
        context_path.write_text(json.dumps({"warn_percent": 31, "compact_percent": 36}), encoding="utf-8")
        with patch.object(Path, "home", return_value=fake_home):
            status, _, error = self.launch("agy", "--dir", str(self.plain))
            self.assertEqual((status, error), (0, ""))
            self.assertEqual(self.windows.calls[-1]["environment"]["AGY_CLI_AUTO_COMPACT_OVERRIDE"], "36%")

            with patch.dict(os.environ, {"AGY_CLI_AUTO_COMPACT_OVERRIDE": "700K"}):
                status, _, error = self.launch("agy", "--dir", str(self.plain))
                self.assertEqual((status, error), (0, ""))
                self.assertEqual(self.windows.calls[-1]["environment"]["AGY_CLI_AUTO_COMPACT_OVERRIDE"], "700K")

            status, _, error = self.launch("claude", "--dir", str(self.plain))
            self.assertEqual((status, error), (0, ""))
            self.assertNotIn("AGY_CLI_AUTO_COMPACT_OVERRIDE", self.windows.calls[-1]["environment"])

    def test_values_are_shell_quoted(self) -> None:
        self.launch("claude", "--dir", str(self.plain), "--model", "a b;rm", "--name", "x'y")
        self.assertEqual(self.command(), f"{HAND} --name 'x'\"'\"'y' --model 'a b;rm'")

    def test_relative_prompt_path_becomes_absolute(self) -> None:
        self.write("rel.md", "Hi\n")
        cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, cwd)
        self.launch("claude", "--dir", str(self.plain), "--prompt-file", "rel.md")
        self.assertIn(shlex.quote(str(self.root / "rel.md")), self.command())

    def test_claude_only_options_are_usage_errors_for_codex(self) -> None:
        for arguments in (("--name", "n"), ("--permission-mode", "plan"), ("--remote-control",)):
            with self.subTest(arguments=arguments):
                status, _, error = self.launch("codex", "--dir", str(self.plain), *arguments)
                self.assertEqual(status, 2)
                if arguments == ("--remote-control",):
                    self.assertIn("--remote-control works only with claude or agy", error)
        self.assertEqual(self.windows.calls, [])

    def test_claude_only_options_are_usage_errors_for_agy(self) -> None:
        for arguments in (("--name", "n"), ("--permission-mode", "plan")):
            with self.subTest(arguments=arguments):
                status, _, error = self.launch("agy", "--dir", str(self.plain), *arguments)
                self.assertEqual(status, 2)
                self.assertIn(f"{arguments[0]} works only with claude", error)
        self.assertEqual(self.windows.calls, [])

    def test_title_fallbacks(self) -> None:
        long_line = "x" * 100
        cases = [
            (("--title", "Given", "--window", "w", "--name", "n"), "", "Given"),
            (("--window", "w", "--name", "n"), "", "w"),
            (("--name", "n"), "", "n"),
            ((), "\n\n  First line here  \nsecond\n", "First line here"),
            ((), long_line + "\nmore", "x" * 80),
            ((), "", "session"),
        ]
        for extra, prompt, title in cases:
            with self.subTest(title=title):
                args = bkf_launch.build_parser().parse_args(["claude", "--dir", str(self.plain), *extra])
                self.assertEqual(bkf_launch._title(args, prompt), title)

    def test_window_name_is_the_window_then_the_title_then_tmux_default(self) -> None:
        cases = [
            (("--window", "W", "--title", "T"), "W"),
            (("--title", "Given\nover two lines"), "Given over two lines"),
            ((), None),
        ]
        for extra, window in cases:
            with self.subTest(extra=extra):
                status, _, error = self.launch("claude", "--dir", str(self.plain), "--prompt-file", "-", *extra,
                                               stdin="First line\n")
                self.assertEqual((status, error), (0, ""))
                self.assertEqual(self.windows.calls[-1]["window_name"], window)
        self.assertEqual(store_files(self.store), [])

    def test_worktree_new_runs_in_a_worktree_named_by_the_title(self) -> None:
        status, out, error = self.launch("claude", "--dir", str(self.repo), "--title", "Make it",
                                         "--worktree", "new", "--json")
        self.assertEqual((status, error), (0, ""))
        result = json.loads(out)
        path = Path(result["worktree"])
        self.assertEqual(path.parent, self.repo / ".claude" / "worktrees")
        self.assertTrue(path.name.startswith(session_worktree.slug("Make it", "")[:-1]), path.name)
        self.assertEqual(result["branch"], f"task/{path.name}")
        self.assertEqual(self.windows.calls[-1]["directory"], str(path))
        self.assertEqual(self.windows.calls[-1]["window_name"], "Make it")
        self.assertEqual(store_files(self.store), [])

    def test_default_and_explicit_none_run_in_dir(self) -> None:
        self.launch("claude", "--dir", str(self.repo))
        self.assertEqual(self.windows.calls[-1]["directory"], os.path.abspath(self.repo))
        self.launch("claude", "--dir", str(self.repo), "--worktree", "none")
        self.assertEqual(self.windows.calls[-1]["directory"], os.path.abspath(self.repo))
        self.assertFalse((self.repo / ".claude").exists())

    def test_worktree_new_outside_git_is_refused(self) -> None:
        status, _, error = self.launch("claude", "--dir", str(self.plain), "--worktree", "new", "--title", "t")
        self.assertRefused(status, error, "--worktree new needs a git repository")

    def test_worktree_failure_is_refused_without_a_window(self) -> None:
        blocked = self.repo / ".claude" / "worktrees" / session_worktree.slug("Clash", "abcd")
        blocked.mkdir(parents=True)
        with patch("session_worktree.secrets.token_hex", return_value="abcd"):
            status, _, error = self.launch("claude", "--dir", str(self.repo), "--worktree", "new",
                                           "--title", "Clash")
        self.assertEqual(status, 1)
        self.assertIn("the path exists and is not the worktree", error)
        self.assertEqual(error.count("\n"), 1)
        self.assertEqual(self.windows.calls, [])

    def test_refusals_before_the_window(self) -> None:
        empty = self.root / "empty"
        empty.mkdir()
        for agent in ("claude", "agy"):
            with patch.dict(os.environ, {"PATH": f"{empty}:/usr/bin:/bin"}):
                status, _, error = self.launch(agent, "--dir", str(self.plain), "--title", "t")
            self.assertRefused(status, error, f"{agent} is not installed or not on PATH")

        status, _, error = self.launch("claude", "--dir", str(self.root / "missing"), "--title", "t")
        self.assertRefused(status, error, "--dir is not a folder")

        status, _, error = self.launch("claude", "--dir", str(self.plain), "--title", "t",
                                       "--prompt-file", str(self.root / "nope.md"))
        self.assertRefused(status, error, "no prompt file")

    def test_usage_errors_exit_two_and_write_nothing(self) -> None:
        prompt = self.write("u.md", "x")
        cases = [
            ("claude", "--dir", str(self.plain), "--worktree", "later"),
            ("claude", "--dir", str(self.plain), "--handoff"),
            ("claude", "--dir", str(self.plain), "--title", "t", "--prompt-file", prompt, "--worktree", "x"),
            ("claude", "--dir", str(self.plain), "--title", "t", "--size", "abc"),
            ("claude", "--dir", str(self.plain), "--task", "t20260101-000000-abcd"),
            ("claude", "--dir", str(self.plain), "--no-task"),
            ("claude", "--dir", str(self.plain), "--kind", "task"),
            ("--dir", str(self.plain), "--title", "t"),
            ("nope", "--dir", str(self.plain), "--title", "t"),
            ("claude", "--title", "t"),
            ("--session-name", "--dir", str(self.plain), "--model", "m"),
            ("--session-name", "--dir", str(self.plain), "--remote-control"),
            ("--session-name", "--dir", str(self.plain), "--title", "t"),
            ("--session-name", "--dir", str(self.plain), "--worktree", "new"),
        ]
        for arguments in cases:
            with self.subTest(arguments=arguments):
                status, _, _ = self.launch(*arguments)
                self.assertEqual(status, 2)
        self.assertFalse(self.store.exists())
        self.assertEqual(self.windows.calls, [])

    def test_session_name_prints_the_repository_session_and_launches_nothing(self) -> None:
        status, out, error = self.launch("--session-name", "--dir", str(self.repo))
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(out, session_tmux.repo_session_name(bkf_store.repo_identity(self.repo)) + "\n")
        self.assertEqual(self.windows.calls, [])
        self.assertFalse(self.store.exists())

        status, _, error = self.launch("--session-name", "--dir", str(self.root / "missing"))
        self.assertEqual(status, 1)
        self.assertIn("--dir is not a folder", error)

    def test_session_name_prints_the_session_where_the_repository_has_windows(self) -> None:
        legacy = "agentic-agentic-66d44a"
        self.sessions.server = True
        self.sessions.listing = "\n".join([
            "\t".join(["main", "1", "@1", "0", str(self.plain)]),
            "\t".join([legacy, "0", "@5", "2", str(self.repo)]),
        ]) + "\n"
        status, out, error = self.launch("--session-name", "--dir", str(self.repo))
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(out, legacy + "\n")
        self.assertEqual(self.windows.calls, [])
        self.assertIn(["tmux", "list-panes", "-a", "-F", session_tmux.PANE_FORMAT], self.sessions.calls)

    def test_session_name_ignores_a_session_with_a_name_tmux_targets_refuse(self) -> None:
        self.sessions.server = True
        self.sessions.listing = "\t".join(["Agentic", "3", "@5", "0", str(self.repo)]) + "\n"
        status, out, _ = self.launch("--session-name", "--dir", str(self.repo))
        self.assertEqual((status, out),
                         (0, session_tmux.repo_session_name(bkf_store.repo_identity(self.repo)) + "\n"))

    def test_session_name_applies_the_socket_of_the_environment_to_list_panes(self) -> None:
        self.sessions.server = True
        with patch.dict(os.environ, {"BKF_TMUX_SOCKET": "sock-x"}):
            status, _, _ = self.launch("--session-name", "--dir", str(self.repo))
        self.assertEqual(status, 0)
        self.assertIn(["tmux", "-L", "sock-x", "list-panes", "-a", "-F", session_tmux.PANE_FORMAT],
                      self.sessions.calls)

    def test_standard_input_without_a_worktree_goes_to_a_kept_temporary_file(self) -> None:
        status, _, error = self.launch("claude", "--dir", str(self.plain), "--prompt-file", "-",
                                       stdin="Kept text\n")
        self.assertEqual((status, error), (0, ""))
        command = self.command()
        path = command.split("$(cat ", 1)[1][:-2]
        self.assertTrue(path.startswith(str(self.tempdir)), path)
        self.assertEqual(Path(path).read_text(encoding="utf-8"), "Kept text\n")
        self.assertEqual(store_files(self.store), [])

    def test_the_prompt_file_is_used_by_its_path(self) -> None:
        prompt = self.write("first.md", "Do the thing\n")
        self.launch("claude", "--dir", str(self.plain), "--prompt-file", prompt)
        self.assertEqual(self.command(), f'{HAND} "$(cat {shlex.quote(prompt)})"')

    def test_composed_prompt_joins_the_task_text_and_roles_in_a_temporary_file(self) -> None:
        prompt = self.write("c.md", "T\n  body line\n")
        status, _, error = self.launch("claude", "--dir", str(self.plain), "--prompt-file", prompt,
                                       "--mode", "implement", "--title", "T", "--other", "haiku (low)")
        self.assertEqual((status, error), (0, ""))
        path = self.command().split("$(cat ", 1)[1][:-2]
        self.assertTrue(path.startswith(str(self.tempdir)), path)
        self.assertEqual(
            Path(path).read_text(encoding="utf-8"),
            "w: Task: T\n\nbody line\n\nReviewer: haiku (low), independent of this session.\n",
        )

    def test_composition_without_a_title_prefixes_the_first_line(self) -> None:
        status, _, _ = self.launch("codex", "--dir", str(self.plain), "--prompt-file", "-", "--mode", "talk",
                                   "--role", "reviewer", "--other", "claude", stdin="first\nsecond\n")
        self.assertEqual(status, 0)
        path = self.command().split("$(cat ", 1)[1].split(")", 1)[0]
        self.assertEqual(
            Path(path).read_text(encoding="utf-8"),
            "t: first\nsecond\n\nYou are the reviewer. Implementer: claude: "
            "send the implementation to it and review its result.\n",
        )

    def test_no_composition_flags_leave_the_prompt_untouched(self) -> None:
        prompt = self.write("plain.md", "  Keep me  \n")
        self.launch("claude", "--dir", str(self.plain), "--prompt-file", prompt)
        self.assertEqual(self.command(), f'{HAND} "$(cat {shlex.quote(prompt)})"')

    def test_composition_usage_errors_write_nothing(self) -> None:
        cases = [
            ("claude", "--dir", str(self.plain), "--title", "t", "--role", "reviewer"),
            ("claude", "--dir", str(self.plain), "--mode", "review", "--title", "t"),
            ("claude", "--dir", str(self.plain), "--mode", "talk"),
            ("--session-name", "--dir", str(self.plain), "--mode", "talk"),
            ("--session-name", "--dir", str(self.plain), "--role", "reviewer", "--other", "x"),
        ]
        for arguments in cases:
            with self.subTest(arguments=arguments):
                status, _, _ = self.launch(*arguments)
                self.assertEqual(status, 2)
        self.assertEqual(self.windows.calls, [])
        self.assertEqual(store_files(self.store), [])

    def test_delegated_sets_the_environment_and_state_dir_is_passed(self) -> None:
        self.launch("claude", "--dir", str(self.plain), "--delegated")
        environment = self.windows.calls[-1]["environment"]
        self.assertEqual(environment["BKF_DELEGATED"], "1")
        self.assertEqual(environment["BKF_STATE_DIR"], str(self.store))
        self.launch("claude", "--dir", str(self.plain))
        self.assertNotIn("BKF_DELEGATED", self.windows.calls[-1]["environment"])

    def test_size_and_no_attach_reach_the_window(self) -> None:
        self.launch("claude", "--dir", str(self.plain), "--size", "200x50", "--no-attach")
        call = self.windows.calls[-1]
        self.assertEqual((call["size"], call["attach"]), ((200, 50), False))
        self.assertEqual(call["repo"], bkf_store.repo_identity(self.plain))

    def test_plain_output_names_the_attach_command_when_needed(self) -> None:
        self.windows.needs_attach = True
        status, out, _ = self.launch("claude", "--dir", str(self.plain))
        self.assertEqual(status, 0)
        self.assertEqual(out.splitlines(), ["fake-session:@7",
                                            "attach with: tmux attach -t =fake-session"])

    def test_json_output(self) -> None:
        status, out, _ = self.launch("claude", "--dir", str(self.repo), "--title", "j", "--worktree", "new",
                                     "--json")
        self.assertEqual(status, 0)
        result = json.loads(out)
        self.assertEqual(sorted(result), ["branch", "caller_closes", "needs_attach", "pane", "session", "window", "worktree"])
        self.assertEqual((result["session"], result["window"], result["needs_attach"], result["pane"]),
                         ("fake-session", "@7", False, "%9"))
        self.assertTrue(os.path.isdir(result["worktree"]))
        self.assertTrue(result["branch"].startswith("task/"))
        self.assertEqual(json.loads(self.launch("claude", "--dir", str(self.plain), "--json")[1]),
                         {"session": "fake-session", "window": "@7", "pane": "%9", "worktree": None,
                          "branch": None, "needs_attach": False, "caller_closes": None})

    def test_json_pane_is_null_when_the_query_fails_and_the_launch_still_succeeds(self) -> None:
        self.sessions.pane = None
        status, out, error = self.launch("claude", "--dir", str(self.plain), "--json")
        self.assertEqual((status, error), (0, ""))
        self.assertIsNone(json.loads(out)["pane"])
        self.assertEqual(len(self.windows.calls), 1)

    def test_plain_output_does_not_query_the_pane(self) -> None:
        status, out, _ = self.launch("claude", "--dir", str(self.plain))
        self.assertEqual((status, out), (0, "fake-session:@7\n"))
        self.assertFalse(any("#{pane_id}" in call for call in self.sessions.calls))

    def test_pane_of_window_reads_the_pane_or_none_on_failure(self) -> None:
        def runner(answer):
            def run(args, stdin=None):
                self.assertEqual(list(args)[-3:], ["-t", "@7", "#{pane_id}"])
                return answer
            return run
        self.assertEqual(session_tmux.pane_of_window("@7", runner=runner(session_tmux.Result(0, "%4\n", ""))),
                         "%4")
        self.assertIsNone(session_tmux.pane_of_window("@7", runner=runner(session_tmux.Result(1, "", "no"))))
        self.assertIsNone(session_tmux.pane_of_window("@7", runner=runner(session_tmux.Result(0, "\n", ""))))

    def test_inside_tmux_the_prompt_gets_no_reply_line_unless_asked(self) -> None:
        prompt = self.write("user.md", "Do the thing\n")
        with patch.dict(os.environ, {"TMUX": "/tmp/s,1,0", "TMUX_PANE": "%7"}):
            status, _, error = self.launch("claude", "--dir", str(self.plain), "--prompt-file", prompt)
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(self.command(), f'{HAND} "$(cat {shlex.quote(prompt)})"')

    def test_reply_to_caller_cannot_go_with_handoff(self) -> None:
        status, _, error = self.launch("claude", "--dir", str(self.plain), "--handoff", "--model", "opus",
                                       "--reply-to-caller")
        self.assertEqual(status, 2)
        self.assertIn("--reply-to-caller cannot go with --handoff", error)

    def test_inside_tmux_reply_to_caller_adds_the_reply_line_in_a_new_file(self) -> None:
        prompt = self.write("user.md", "Do the thing\n\n")
        with patch.dict(os.environ, {"TMUX": "/tmp/s,1,0", "TMUX_PANE": "%7"}):
            status, _, error = self.launch("claude", "--dir", str(self.plain), "--prompt-file", prompt,
                                           "--reply-to-caller")
        self.assertEqual((status, error), (0, ""))
        path = self.command().split("$(cat ", 1)[1][:-2]
        self.assertTrue(path.startswith(str(self.tempdir)), path)
        self.assertEqual(
            Path(path).read_text(encoding="utf-8"),
            "Do the thing\n\nReply to the session that opened this one with: "
            "bkf send --to %7 - (the text on standard input)\n",
        )
        self.assertEqual(Path(prompt).read_text(encoding="utf-8"), "Do the thing\n\n")

    def test_inside_tmux_the_reply_line_follows_the_composed_prompt(self) -> None:
        with patch.dict(os.environ, {"TMUX": "/tmp/s,1,0", "TMUX_PANE": "%7"}):
            status, _, error = self.launch("claude", "--dir", str(self.plain), "--mode", "implement",
                                           "--title", "T", "--other", "haiku (low)", "--reply-to-caller")
        self.assertEqual((status, error), (0, ""))
        path = self.command().split("$(cat ", 1)[1][:-2]
        self.assertEqual(
            Path(path).read_text(encoding="utf-8"),
            "w: Task: T\n\nReviewer: haiku (low), independent of this session.\n\n"
            "Reply to the session that opened this one with: "
            "bkf send --to %7 - (the text on standard input)\n",
        )

    def test_inside_tmux_without_a_prompt_adds_no_line(self) -> None:
        with patch.dict(os.environ, {"TMUX": "/tmp/s,1,0", "TMUX_PANE": "%7"}):
            status, _, _ = self.launch("claude", "--dir", str(self.plain), "--reply-to-caller")
        self.assertEqual(status, 0)
        self.assertEqual(self.command(), HAND)

    def test_inside_tmux_the_title_is_computed_without_the_reply_line(self) -> None:
        prompt = self.write("titled.md", "Plain title\nsecond line\n")
        with patch.dict(os.environ, {"TMUX": "/tmp/s,1,0", "TMUX_PANE": "%7"}):
            status, out, error = self.launch("claude", "--dir", str(self.repo), "--prompt-file", prompt,
                                             "--worktree", "new", "--json", "--reply-to-caller")
        self.assertEqual((status, error), (0, ""))
        branch = json.loads(out)["branch"]
        self.assertIn("plain-title", branch)
        self.assertNotIn("reply", branch)
        self.assertEqual(Path(prompt).read_text(encoding="utf-8"), "Plain title\nsecond line\n")

    def run_shells(self) -> list[list[str]]:
        return [call for call in self.sessions.calls if "run-shell" in call]

    def test_handoff_from_an_agent_session_closes_its_pane_and_drops_the_reply_line(self) -> None:
        prompt = self.write("next.md", "Continue the task\n")
        with patch.dict(os.environ, {"TMUX": "/tmp/s,1,0", "TMUX_PANE": "%7", "CLAUDECODE": "1"}):
            status, out, error = self.launch("claude", "--dir", str(self.plain), "--prompt-file", prompt,
                                             "--handoff", "--model", "opus")
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(self.run_shells(), [["tmux", "run-shell", "-b", "-d", "3", "-C", "kill-pane -t %7"]])
        self.assertIn("handoff: this session closes in 3 s", out)
        self.assertIn("end your turn now, without a message", out)
        self.assertEqual(self.command(), f'{HAND} --model opus "$(cat {shlex.quote(prompt)})"')

    def test_handoff_outside_an_agent_session_closes_nothing_and_says_to_stop(self) -> None:
        for environment in ({"TMUX": "/tmp/s,1,0", "TMUX_PANE": "%7"}, {"CLAUDECODE": "1"}):
            with self.subTest(environment=environment), patch.dict(os.environ, environment):
                self.sessions.calls.clear()
                status, out, error = self.launch("claude", "--dir", str(self.plain), "--handoff", "--model", "opus")
                self.assertEqual((status, error), (0, ""))
                self.assertEqual(self.run_shells(), [])
                self.assertIn("this session cannot close itself", out)
                self.assertIn("end your turn now, without a message", out)

    def test_handoff_json_reports_whether_the_caller_closes(self) -> None:
        with patch.dict(os.environ, {"TMUX": "/tmp/s,1,0", "TMUX_PANE": "%7", "CLAUDECODE": "1"}):
            status, out, _ = self.launch("claude", "--dir", str(self.plain), "--handoff", "--model", "opus", "--json")
        self.assertEqual(status, 0)
        self.assertIs(json.loads(out)["caller_closes"], True)
        status, out, _ = self.launch("claude", "--dir", str(self.plain), "--json")
        self.assertIsNone(json.loads(out)["caller_closes"])

    def test_handoff_without_a_model_says_to_ask_the_user(self) -> None:
        status, _, error = self.launch("claude", "--dir", str(self.plain), "--handoff")
        self.assertEqual(status, 2)
        self.assertIn("--handoff needs --model", error)
        self.assertIn("ask the user", error)

    def test_handoff_from_a_main_checkout_gets_a_worktree(self) -> None:
        status, out, error = self.launch("claude", "--dir", str(self.repo), "--title", "Next step",
                                         "--handoff", "--model", "opus", "--json")
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(Path(json.loads(out)["worktree"]).parent, self.repo / ".claude" / "worktrees")

    def test_handoff_from_a_linked_worktree_or_a_plain_folder_stays_there(self) -> None:
        linked = self.root / "linked"
        subprocess.run(["git", "-C", str(self.repo), "worktree", "add", "-q", "-b", "side", str(linked)], check=True)
        for folder in (linked, self.plain):
            with self.subTest(folder=folder):
                status, out, error = self.launch("claude", "--dir", str(folder), "--title", "Next",
                                                 "--handoff", "--model", "opus", "--json")
                self.assertEqual((status, error), (0, ""))
                self.assertIsNone(json.loads(out)["worktree"])
                self.assertEqual(self.windows.calls[-1]["directory"], os.path.abspath(folder))

    def test_explicit_none_keeps_a_handoff_in_the_main_checkout(self) -> None:
        status, out, _ = self.launch("claude", "--dir", str(self.repo), "--title", "Next", "--handoff",
                                     "--model", "opus", "--worktree", "none", "--json")
        self.assertEqual(status, 0)
        self.assertIsNone(json.loads(out)["worktree"])

    def test_without_handoff_the_caller_is_never_closed(self) -> None:
        with patch.dict(os.environ, {"TMUX": "/tmp/s,1,0", "TMUX_PANE": "%7", "CLAUDECODE": "1"}):
            status, out, _ = self.launch("claude", "--dir", str(self.plain))
        self.assertEqual(status, 0)
        self.assertEqual(self.run_shells(), [])
        self.assertNotIn("handoff", out)

    def test_bkf_help_lists_launch(self) -> None:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            self.assertEqual(bkf_cli.main(["help"]), 0)
        self.assertIn("launch", stdout.getvalue())

    def test_window_failure_prints_one_line_and_exits_one(self) -> None:
        self.windows.error = TmuxError("tmux new-window failed: no server running")
        status, out, error = self.launch("claude", "--dir", str(self.repo), "--title", "f")
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertEqual(error, "bkf launch: tmux new-window failed: no server running\n")
        self.assertEqual(store_files(self.store), [])

    def test_a_declared_directory_prepares_in_its_window_before_the_agent(self) -> None:
        repo = self.root / "declared"
        make_declared_repo(repo, declaration(["true"]))
        prompt = self.write("p.md", "Hello\n")
        status, _, error = self.launch("claude", "--dir", str(repo), "--prompt-file", prompt)
        self.assertEqual((status, error), (0, ""))
        notice = shlex.quote(str(session_prepare.notice_path(self.store, repo)))
        copy = shlex.quote(prompt)
        cli = shlex.quote(str(Path(bkf_launch.__file__).resolve().with_name("bkf_cli.py")))
        directory = shlex.quote(str(repo))
        prepare = f"{shlex.quote(sys.executable)} {cli} prepare --dir {directory}"
        self.assertEqual(
            self.command(),
            f"trap : INT; {prepare}; "
            f'if [ -f {notice} ]; then {HAND} "$(cat {copy})\n\n$(cat {notice})"; '
            f'else {HAND} "$(cat {copy})"; fi',
        )
        self.assertEqual(store_files(self.store), [session_prepare.notice_path(self.store, repo)])

    def test_the_pending_notice_is_written_before_the_window_opens(self) -> None:
        repo = self.root / "declared"
        make_declared_repo(repo, declaration(["true"]))
        seen: list[list[Path]] = []
        opened = self.windows

        def opener(**kwargs):
            seen.append(store_files(self.store))
            return opened(**kwargs)

        with patch("session_tmux.open_window", opener):
            status, _, error = self.launch("claude", "--dir", str(repo))
        self.assertEqual((status, error), (0, ""))
        notice = session_prepare.notice_path(self.store, repo)
        self.assertEqual(seen, [[notice]])
        self.assertIn("What happened: the preparation did not finish.\n",
                      notice.read_text(encoding="utf-8"))

    def test_a_pending_notice_that_cannot_be_written_fails_the_launch(self) -> None:
        repo = self.root / "declared"
        make_declared_repo(repo, declaration(["true"]))
        with patch.object(session_prepare, "write_pending_notice", side_effect=OSError("disk full")):
            status, _, error = self.launch("claude", "--dir", str(repo))
        self.assertEqual((status, error), (1, "bkf launch: disk full\n"))
        self.assertEqual(self.windows.calls, [])

    def test_the_preparation_timeout_reaches_the_window_only_with_a_preparation(self) -> None:
        declared = self.root / "declared"
        make_declared_repo(declared, declaration(["true"]))
        with patch.dict(os.environ, {session_prepare.TIMEOUT_VARIABLE: "7"}):
            self.launch("claude", "--dir", str(declared))
            self.assertEqual(self.windows.calls[-1]["environment"][session_prepare.TIMEOUT_VARIABLE], "7")
            self.launch("claude", "--dir", str(self.repo))
            self.assertNotIn(session_prepare.TIMEOUT_VARIABLE, self.windows.calls[-1]["environment"])

    def test_without_a_preparation_the_command_is_the_one_of_today(self) -> None:
        declared = self.root / "declared"
        make_declared_repo(declared, declaration(["true"]))
        launch_off = self.root / "launch-off"
        make_declared_repo(launch_off, declaration(["true"], launch=False))
        no_launch = self.root / "no-launch"
        no_launch_text = {"worktree": {"prepare": ["true"], "copy": ["p.md"], "launch": False}}
        make_declared_repo(no_launch, json.dumps(no_launch_text) + "\n")
        prompt = self.write("p.md", "Hello\n")
        cases = [
            ("repository without a declaration", self.repo, []),
            ("new worktree without a declaration", self.repo, ["--worktree", "new", "--title", "w"]),
            ("declaration with launch false", launch_off, []),
            ("prepare and copy but no launch", no_launch, []),
            ("folder outside git", self.plain, []),
        ]
        for name, directory, options in cases:
            with self.subTest(name):
                status, _, error = self.launch("claude", "--dir", str(directory), "--prompt-file", prompt,
                                               *options)
                self.assertEqual((status, error), (0, ""))
                self.assertEqual(self.command(), f'{HAND} "$(cat {shlex.quote(prompt)})"')
                self.assertEqual(store_files(self.store), [])

    def test_copy_only_without_a_launch_key_is_prepared_so_its_copy_line_is_printed(self) -> None:
        copy_only = self.root / "copy-only"
        make_declared_repo(copy_only, json.dumps({"worktree": {"copy": ["p.md"]}}) + "\n")
        status, _, error = self.launch("claude", "--dir", str(copy_only))
        self.assertEqual((status, error), (0, ""))
        self.assertIn(f"prepare --dir {shlex.quote(str(copy_only))}; ", self.command())
        self.assertEqual(store_files(self.store), [session_prepare.notice_path(self.store, copy_only)])

    def test_no_prepare_without_a_prompt_or_declaration_writes_nothing(self) -> None:
        status, _, error = self.launch("claude", "--dir", str(self.repo))
        self.assertEqual((status, error), (0, ""))
        self.assertEqual(self.command(), HAND)
        self.assertEqual(store_files(self.store), [])

    def test_a_worktree_of_a_declared_repository_prepares_in_the_worktree(self) -> None:
        declared = self.root / "declared"
        make_declared_repo(declared, declaration(["true"]))
        status, out, error = self.launch("claude", "--dir", str(declared), "--title", "Auto",
                                         "--worktree", "new", "--json")
        self.assertEqual((status, error), (0, ""))
        worktree = json.loads(out)["worktree"]
        self.assertTrue(os.path.isdir(worktree))
        command = self.command()
        self.assertTrue(command.startswith(f"trap : INT; {shlex.quote(sys.executable)} "), command)
        self.assertIn(f"prepare --dir {shlex.quote(worktree)}; ", command)
        self.assertEqual(store_files(self.store), [session_prepare.notice_path(self.store, worktree)])

    def test_a_subdirectory_of_a_declared_repository_prepares_in_that_subdirectory(self) -> None:
        declared = self.root / "declared"
        make_declared_repo(declared, declaration(["true"]))
        sub = declared / "sub"
        sub.mkdir()
        status, _, error = self.launch("claude", "--dir", str(sub))
        self.assertEqual((status, error), (0, ""))
        self.assertIn(f"prepare --dir {shlex.quote(str(sub))}; ", self.command())

    def test_a_plain_directory_without_a_declaration_does_not_prepare(self) -> None:
        for name, directory in (("undeclared", self.repo), ("outside-git", self.plain)):
            with self.subTest(name):
                status, _, error = self.launch("claude", "--dir", str(directory))
                self.assertEqual((status, error), (0, ""))
                self.assertNotIn("trap", self.command())
                self.assertFalse(session_prepare.notice_path(self.store, directory).exists())

    def test_a_notice_joins_the_first_message_in_the_window_shell(self) -> None:
        def command(*arguments: str, prompt: str | None = None) -> str:
            args = bkf_launch.build_parser().parse_args(list(arguments))
            return bkf_launch._command(args, prompt, notice="/s/prepare-notice.md")

        self.assertEqual(
            command("codex", "--dir", "/d", prompt="/s/p.md"),
            'if [ -f /s/prepare-notice.md ]; then codex "$(cat /s/p.md)\n\n$(cat /s/prepare-notice.md)"; '
            'else codex "$(cat /s/p.md)"; fi',
        )
        self.assertEqual(
            command("claude", "--dir", "/d"),
            f'if [ -f /s/prepare-notice.md ]; then {HAND} "$(cat /s/prepare-notice.md)"; '
            f"else {HAND}; fi",
        )
        self.assertEqual(
            command("agy", "--dir", "/d", prompt="/s/p.md"),
            'if [ -f /s/prepare-notice.md ]; then agy -i="$(cat /s/p.md)\n\n$(cat /s/prepare-notice.md)"; '
            'else agy -i="$(cat /s/p.md)"; fi',
        )
        self.assertEqual(
            command("agy", "--dir", "/d"),
            'if [ -f /s/prepare-notice.md ]; then agy -i="$(cat /s/prepare-notice.md)"; '
            "else agy; fi",
        )


@requires_tmux_server
class RealTmuxLaunchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.socket = f"bkf-launch-test-{uuid.uuid4().hex[:10]}"
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(os.path.realpath(directory.name))
        self.repo = self.root / "repo"
        make_repo(self.repo)
        self.store = self.root / "store"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.record = self.root / "record.json"
        for name in ("claude", "codex", "agy"):
            script = self.bin / name
            script.write_text(
                "#!" + sys.executable + "\n"
                "import json, os, sys\n"
                "with open(" + repr(str(self.record)) + ", 'w') as handle:\n"
                "    json.dump({'argv': sys.argv[1:], 'cwd': os.getcwd(), "
                "'pane': os.environ.get('TMUX_PANE')}, handle)\n",
                encoding="utf-8",
            )
            script.chmod(0o755)
        environment = patch.dict(os.environ, {
            "BKF_TMUX_SOCKET": self.socket,
            "BKF_STATE_DIR": str(self.store),
            "PATH": f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}",
        })
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("TMUX", "TMUX_PANE"):
            os.environ.pop(name, None)
        self.addCleanup(subprocess.run, ["tmux", "-L", self.socket, "kill-server"],
                        capture_output=True, check=False)

    @requires_tmux_server
    def test_close_pane_later_kills_the_pane_after_the_delay(self) -> None:
        tmux = ["tmux", "-L", self.socket]
        subprocess.run([*tmux, "new-session", "-d", "-s", "caller", "sleep 600"], check=True)
        subprocess.run([*tmux, "new-window", "-d", "-t", "caller", "sleep 600"], check=True)
        pane = subprocess.run([*tmux, "list-panes", "-t", "caller:0", "-F", "#{pane_id}"], check=True,
                              capture_output=True, text=True).stdout.strip()
        session_tmux.close_pane_later(pane, delay=1, environ=os.environ)
        panes = lambda: subprocess.run([*tmux, "list-panes", "-a", "-F", "#{pane_id}"],
                                       capture_output=True, text=True).stdout.split()
        self.assertIn(pane, panes())
        for _ in range(50):
            if pane not in panes():
                break
            time.sleep(0.1)
        self.assertNotIn(pane, panes())
        self.assertEqual(len(panes()), 1)

    def launch_json(self, *arguments: str) -> dict:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            status = bkf_cli.main(["launch", *arguments, "--no-attach", "--json"])
        self.assertEqual(status, 0, stderr.getvalue())
        return json.loads(stdout.getvalue())

    def wait_for_record(self) -> dict:
        for _ in range(150):
            if self.record.exists() and self.record.stat().st_size:
                return json.loads(self.record.read_text(encoding="utf-8"))
            time.sleep(0.1)
        self.fail("the fake agent did not run")

    def prompt_arguments(self, agent: str, record: dict) -> list[str]:
        argv = record["argv"]
        if agent != "claude":
            return argv
        harness = claude_harness.arguments(Path(record["cwd"]))
        self.assertEqual(argv[:len(harness)], harness)
        return argv[len(harness):]

    def test_worktree_new_runs_in_its_worktree_and_plain_runs_in_dir(self) -> None:
        prompt = self.root / "prompt.md"
        text = "line one\n'quoted' $HOME `tick` \"double\"\nlast line\n"
        prompt.write_text(text, encoding="utf-8")

        result = self.launch_json("claude", "--dir", str(self.repo), "--prompt-file", str(prompt),
                                  "--worktree", "new", "--title", "Real run")
        record = self.wait_for_record()
        self.assertEqual(self.prompt_arguments("claude", record), [text.rstrip("\n")])
        self.assertEqual(record["cwd"], result["worktree"])
        self.assertTrue(result["worktree"].startswith(str(self.repo)))
        self.assertEqual(result["pane"], self.pane_of(result["window"]))

        self.record.unlink()
        second = self.launch_json("codex", "--dir", str(self.repo), "--prompt-file", str(prompt))
        record = self.wait_for_record()
        self.assertEqual(record["argv"], [text.rstrip("\n")])
        self.assertEqual(record["cwd"], str(self.repo))
        self.assertIsNone(second["worktree"])
        self.assertEqual(second["pane"], self.pane_of(second["window"]))
        self.assertEqual(store_files(self.store), [])

    def pane_of(self, window_id: str) -> str:
        return subprocess.run(["tmux", "-L", self.socket, "display-message", "-p", "-t", window_id, "#{pane_id}"],
                              capture_output=True, text=True, check=True).stdout.strip()

    def declared_repo(self, text: str) -> Path:
        path = self.root / f"declared-{uuid.uuid4().hex[:8]}"
        make_declared_repo(path, text)
        return path

    def tmux(self, *arguments: str) -> None:
        subprocess.run(["tmux", "-L", self.socket, *arguments], check=True, capture_output=True, text=True)

    def remaining(self, pattern: str) -> bool:
        return subprocess.run(["pgrep", "-f", pattern], capture_output=True).returncode == 0

    def wait_until(self, condition, seconds: float = 20) -> None:
        deadline = time.monotonic() + seconds
        while not condition():
            if time.monotonic() > deadline:
                self.fail("the condition did not hold in time")
            time.sleep(0.05)

    def test_the_agent_opens_after_every_outcome_with_its_first_message(self) -> None:
        prompt = "line one\n'quoted' $HOME `tick` \"double\"\nlast line\n"
        for agent in ("claude", "codex", "agy"):
            for text in (prompt, None):
                for outcome in ("success", "failure", "timeout", "interrupt"):
                    with self.subTest(agent=agent, prompt=text is not None, outcome=outcome):
                        self.run_outcome(agent, text, outcome)

    def run_outcome(self, agent: str, prompt: str | None, outcome: str) -> None:
        started = self.root / f"started-{uuid.uuid4().hex[:8]}"
        repo = self.declared_repo({
            "success": declaration(["true"]),
            "failure": "{not json\n",
            "timeout": declaration(['sleep 30 # `tick` $HOME "quoted"']),
            "interrupt": declaration([f"touch {started}; sleep 30"]),
        }[outcome])
        arguments = [agent, "--dir", str(repo), "--title", f"{agent} {outcome}"]
        if prompt is not None:
            path = self.root / f"prompt-{uuid.uuid4().hex[:8]}.md"
            path.write_text(prompt, encoding="utf-8")
            arguments += ["--prompt-file", str(path)]
        self.record.unlink(missing_ok=True)
        with patch.dict(os.environ, {"BKF_PREPARE_TIMEOUT": "1"} if outcome == "timeout" else {}):
            result = self.launch_json(*arguments)
        if outcome == "interrupt":
            self.wait_until(started.exists)
            subprocess.run(["tmux", "-L", self.socket, "send-keys", "-t", self.pane_of(result["window"]), "C-c"],
                           check=True, capture_output=True)
        record = self.wait_for_record()
        notice = session_prepare.notice_path(self.store, repo)
        argv = self.prompt_arguments(agent, record)
        parts = [] if prompt is None else [prompt.rstrip("\n")]
        if outcome == "success":
            self.assertFalse(notice.exists())
        else:
            reason = {
                "failure": "What happened: bkf.json is not valid JSON with a `worktree` object.",
                "timeout": 'What happened: "sleep 30 # `tick` $HOME "quoted"" timed out after 1 seconds.',
                "interrupt": "What happened: interrupted with Ctrl-C.",
            }[outcome]
            text = notice.read_text(encoding="utf-8")
            self.assertIn(reason, text)
            parts.append(text.rstrip("\n"))
        expected = [("-i=" if agent == "agy" else "") + "\n\n".join(parts)] if parts else []
        self.assertEqual(argv, expected, f"{agent} {outcome}")

    def test_a_slow_preparation_keeps_the_agent_unstarted(self) -> None:
        started = self.root / "slow-started"
        repo = self.declared_repo(declaration([f"touch {started}; sleep 30"]))
        self.launch_json("claude", "--dir", str(repo), "--title", "Slow")
        self.assertFalse(self.record.exists(), "the launch returned before the agent could start")
        self.wait_until(started.exists)
        self.assertFalse(self.record.exists(), "the agent does not start while the preparation runs")

    def test_a_window_killed_during_the_preparation_leaves_the_notice_and_no_command(self) -> None:
        started = self.root / "killed-started"
        repo = self.declared_repo(declaration([f"echo $$ > {started}; sleep 137"]))
        result = self.launch_json("claude", "--dir", str(repo), "--title", "Killed")
        self.wait_until(lambda: started.exists() and started.read_text(encoding="utf-8").strip() != "")
        group = int(started.read_text(encoding="utf-8"))
        self.tmux("kill-window", "-t", result["window"])
        self.wait_until(lambda: group_gone(group) and not self.remaining(f"prepare --dir {repo}"))
        notice = session_prepare.notice_path(self.store, repo)
        self.assertIn("What happened: the preparation did not finish.", notice.read_text(encoding="utf-8"))
        self.assertFalse(self.record.exists())


if __name__ == "__main__":
    unittest.main()
