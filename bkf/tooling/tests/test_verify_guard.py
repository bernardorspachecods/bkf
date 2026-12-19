from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_plan
import hook_events
import verify_guard


def call(command: str, **extra: object) -> dict:
    return {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command, **extra}}


class WaitingTests(unittest.TestCase):
    def assert_refused(self, *commands: str) -> None:
        for command in commands:
            with self.subTest(command=command):
                output = verify_guard.check(call(command))
                self.assertIsNotNone(output)
                decision = output["hookSpecificOutput"]
                self.assertEqual(decision["permissionDecision"], "deny")
                self.assertIn("run_in_background: true", decision["permissionDecisionReason"])

    def assert_allowed(self, *commands: str) -> None:
        for command in commands:
            with self.subTest(command=command):
                self.assertIsNone(verify_guard.check(call(command)))

    def test_long_sleeps_are_refused_in_every_form(self) -> None:
        self.assert_refused(
            "sleep 240; tail x", "sleep 2m", "sleep 31", "sleep 0.5h", "sleep 1d", "sleep 20 20", "sleep infinity",
            "cd x && sleep 60 && ls", "(sleep 60)", "echo $(sleep 60)", "sleep 60 > log 2>&1", "nohup sleep 60 &",
            "while true; do sleep 60; done", "bash -c 'sleep 60'", "zsh -lc \"bash -c 'sleep 60'\"",
            "timeout 600 sleep 240", "gtimeout -k 5 -s INT 600 sleep 240", "timeout 600 zsh -c 'sleep 240'",
            "echo 240 | xargs sleep 240", "find . -maxdepth 0 -exec sleep 240 \\;",
        )

    def test_short_sleeps_and_text_about_sleeping_are_allowed(self) -> None:
        self.assert_allowed(
            "sleep 5", "sleep 10 10", "sleep 30", "sleep 2s", "sleep 0.5; ls", "timeout 600 sleep 5", "sleep \"$DELAY\"",
            "echo 'sleep 240'", "rg 'sleep 240' .", "cat > x.sh <<'EOF'\nsleep 240\nEOF",
        )

    def test_loops_that_read_the_load_average_are_refused(self) -> None:
        self.assert_refused(
            "until [ \"$(uptime | awk '{print $1}')\" -lt 14 ]; do sleep 30; done",
            "for i in $(seq 50); do l=$(sysctl -n vm.loadavg); sleep 5; done",
            "until [ $(uptime | awk '{print $1}') -lt 14 ]; do sleep 30; done",
            "while (( $(sysctl vm.loadavg | awk '{print int($3)}') > 14 )); do sleep 5; done",
            "for ((i = 0; i < 9; i++)); do cat /proc/loadavg; sleep 5; done",
            "while [ \"`/usr/bin/uptime`\" ]; do sleep 5; done",
            "while true; do\n  uptime\n  sleep 10\ndone",
            "for a in 1 2; do for b in 1; do :; done; uptime; done",
            "timeout 900 bash -c 'until uptime | grep -q x; do sleep 10; done'",
        )

    def test_other_loops_and_load_reads_outside_a_loop_are_allowed(self) -> None:
        self.assert_allowed(
            "until curl -s localhost:3000; do sleep 1; done", "uptime", "cat /proc/loadavg; sysctl -n vm.loadavg",
            "echo 'wait for it'; uptime; echo done", "# for now\nuptime\n# done", "for f in a b; do echo $f; done; uptime",
            "for s in a b; do curl -s $s | jq .uptime; done", "for h in uptime-kuma; do echo $h; done",
            "git commit -m 'while uptime; do done'",
        )

    def test_only_bash_calls_are_judged(self) -> None:
        self.assertIsNone(verify_guard.check({"tool_name": "Read", "tool_input": {"file_path": "/x"}}))
        self.assertIsNone(verify_guard.check({"toolCall": {"name": "run_command", "args": {"CommandLine": "sleep 240"}}}))

    def test_the_guard_hook_denies_a_long_sleep(self) -> None:
        output = io.StringIO()
        with patch("sys.stdin", io.StringIO(json.dumps(call("sleep 240")))), contextlib.redirect_stdout(output):
            self.assertEqual(hook_events.main(["guard"]), 0)
        self.assertEqual(json.loads(output.getvalue())["hookSpecificOutput"]["permissionDecision"], "deny")


STEPS = {
    "api": "node scripts/build-packages.mjs && pnpm --filter @hub/api test",
    "web": "node scripts/build-packages.mjs && pnpm --filter @hub/web test",
    "bd": 'node scripts/bd/em-fila.mjs bash -c "npm run bd:reset && npm run bd:check"',
    "jogo-manual": "node scripts/bd/em-fila.mjs npm run jogo:manual",
    "leitor": "cd ui && node ../scripts/bd/em-fila.mjs npm run test:leitor",
    "scripts": "node scripts/testes.mjs --test 'scripts/**/*.test.mjs'",
    "shared": 'cd packages/shared && flutter analyze && flutter test --concurrency="$(../../scripts/cores.sh)"',
    "site": "cd site && { [ -d node_modules ] || npm ci; } && npm run --silent check",
    "piped": "pnpm --silent check:quick 2>&1 | tail -20",
}
KINDS = {"unit": "node --import tsx scripts/unit-runner.mjs {files}"}

REFUSED = (
    "pnpm test", "npx vitest run", "timeout 900 pnpm exec vitest run x", "node --test x.test.mjs",
    "cd ui && npm run test:leitor -- --grep a", "npm run jogo:manual",
    'node scripts/bd/em-fila.mjs bash -c "npm run bd:reset && npm run jogo:manual"',
    "node scripts/testes.mjs --test a", "python3 -m unittest discover", "flutter test",
)
ALLOWED = (
    "node scripts/build-packages.mjs", "npm run bd:reset", "pnpm build", "pnpm lint", "flutter analyze", "pnpm dev",
    "bkf test a.test.ts", "bkf check db", 'homelab run -- zsh -c "pnpm test"', "git status",
)


def declaration(version: int) -> str:
    section: dict = {"version": version, "steps": {name: {"run": run, "inputs": ["."]} for name, run in STEPS.items()}}
    if version == 2:
        section["budgets"] = {"fast": 60, "full": 600}
        section["tests"] = {"max_files": 5,
                            "kinds": {name: {"files": ["**/*.test.ts"], "run": run} for name, run in KINDS.items()}}
        section["steps"].update({f"{name}-tests": {"kind": name, "inputs": ["."]} for name in KINDS})
    return json.dumps({"check": section})


class TestsByHandTests(unittest.TestCase):
    def repository(self, text: str | None, git: bool = True) -> str:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        if git:
            subprocess.run(["git", "init", "-q", str(root)], check=True)
        if text is not None:
            (root / "bkf.json").write_text(text, encoding="utf-8")
        (root / "ui").mkdir()
        return str(root)

    def judge(self, command: str, cwd: str) -> str | None:
        output = verify_guard.check({**call(command), "cwd": cwd})
        if output is None:
            return None
        self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")
        return output["hookSpecificOutput"]["permissionDecisionReason"]

    def assert_refused(self, cwd: str, *commands: str) -> None:
        for command in commands:
            with self.subTest(command=command):
                reason = self.judge(command, cwd)
                self.assertIsNotNone(reason)
                for named in ("bkf test FILE...", "bkf check --fast", "bkf check STEP"):
                    self.assertIn(named, reason)

    def assert_allowed(self, cwd: str, *commands: str) -> None:
        for command in commands:
            with self.subTest(command=command):
                self.assertIsNone(self.judge(command, cwd))

    def test_a_version_2_repository_refuses_suites_and_keeps_the_rest(self) -> None:
        root = self.repository(declaration(2))
        self.assert_refused(root, *REFUSED)
        self.assert_refused(f"{root}/ui", *REFUSED)
        self.assert_allowed(root, *ALLOWED)

    def test_every_runner_of_the_list_is_refused(self) -> None:
        self.assert_refused(
            self.repository(declaration(2)),
            "vitest", "./node_modules/.bin/vitest run", "pnpm vitest run", "yarn vitest", "node --test",
            "node --import tsx --test a.test.ts", "playwright test", "pnpm exec playwright test", "npm t",
            "npm test", "npm run test:db", "yarn test", "yarn test:db", "yarn workspace web test", "pnpm test:db",
            "pnpm -r test", "pnpm -r --filter '!@hub/web' --no-bail test", "pnpm --filter=@hub/api run test",
            "npm --prefix ui run test", "npm -w ui test", "flutter test --concurrency=4", "dart test", "deno test -A",
            "swift test --package-path x", "xcodebuild -scheme App test", "xcodebuild test-without-building",
            "python -m unittest", "python3.12 -B -m pytest", "pytest -q tests",
        )

    def test_runners_are_found_inside_wrappers_and_shell_code(self) -> None:
        self.assert_refused(
            self.repository(declaration(2)),
            "gtimeout -k 5 600 pytest", "timeout 900 npx --yes vitest@3 run", "pnpm dlx vitest", "yarn exec vitest",
            "npm exec -- vitest", "pnpm --filter @hub/api exec vitest", "env CI=1 nohup pytest", "uv run pytest",
            "bash -c 'pytest'", "zsh -lc \"bash -c 'cd ui && pnpm test'\"", "bash -c 'pytest tests/bkf'",
            "eval 'pytest'", "echo $(pytest -q)", "(cd ui && npm test) 2>&1 | tail", "if true; then pytest; fi",
            "ls\npytest", "node scripts/bd/em-fila.mjs npm run test:anything",
            "node scripts/test-run.mjs -- pnpm -r test", "node scripts/bd/em-fila.mjs npx vitest",
        )

    def test_runners_are_found_behind_xargs_find_and_bunx(self) -> None:
        root = self.repository(declaration(2))
        self.assert_refused(
            root, "ls src/*.test.ts | xargs pnpm exec vitest run", "git ls-files '*.test.ts' | xargs -0 -n 5 npx vitest run",
            "xargs -I {} -P 4 node --test {} < files.txt", "find . -name '*.test.ts' -exec npx vitest run {} +",
            "find src -name '*.test.mjs' -execdir node --test {} \\;", "bunx vitest run", "bunx --bun vitest",
            "find . -name x -exec rm {} \\; -exec node --test {} \\;",
            "find . -name x -exec rm {} \\; -o -name '*.py' -exec pytest {} +", "ls | xargs npm run jogo:manual",
        )
        self.assert_allowed(
            root, "ls | xargs grep -l vitest", "find . -name '*.test.ts' -exec grep -l it.only {} +",
            "find . -name __pycache__ -exec rm -rf {} +", "printf x | xargs", "bunx prettier --check .",
            "git ls-files '*.ts' | xargs pnpm exec prettier --write",
        )

    def test_a_declared_script_is_the_same_script_however_it_is_called(self) -> None:
        root = self.repository(declaration(2))
        self.assert_refused(
            root, "pnpm jogo:manual", "pnpm --silent run check", "npm run --silent check:quick -- --x",
            "node ./scripts/testes.mjs", f"node {root}/scripts/testes.mjs", "node --import tsx scripts/unit-runner.mjs a",
            "node scripts/bd/em-fila.mjs npm run jogo:manual", "bash -c 'npm run bd:check'",
        )
        self.assert_allowed(
            root, "npm ci", "pnpm install", "npm run bd:check:other", "node scripts/bd/em-fila.mjs npm run bd:reset",
            'node scripts/bd/em-fila.mjs bash -c "npm run bd:reset"', "node -e 'x' scripts/testes.mjs",
        )

    def test_a_declared_file_run_by_python_or_a_shell_is_the_step_with_its_arguments(self) -> None:
        tool = '"$(uv tool dir)/bkf-tooling/bin/python3"'
        section = {
            "version": 2, "budgets": {"fast": 60, "full": 600},
            "steps": {
                "tooling-tests": {"run": f"PYTHONPATH=bkf/tooling {tool} bkf/tooling/tests/changed_tests.py",
                                  "inputs": ["."]},
                "documents": {"run": "python3 bkf/tooling/bkf_cli.py validate . && "
                                     "python3 bkf/tooling/bkf_cli.py skills --check", "inputs": ["."]},
                "e2e": {"run": "bash agent-skills/tests/e2e-agent-cli.sh", "inputs": ["."]},
                "unit-kind": {"kind": "tooling", "inputs": ["."]},
            },
            "tests": {"max_files": 5, "kinds": {"tooling": {
                "files": ["bkf/tooling/tests/test_*.py"], "dir": "bkf/tooling/tests",
                "run": "PYTHONPATH=.. python3 changed_tests.py --workers 4 {files}"}}},
        }
        root = self.repository(json.dumps({"check": section}))
        (Path(root) / "bkf" / "tooling" / "tests").mkdir(parents=True)
        self.assert_refused(
            root, "python3 bkf/tooling/tests/changed_tests.py", "python bkf/tooling/tests/changed_tests.py -v",
            "PYTHONPATH=bkf/tooling uv run python3 -B bkf/tooling/tests/changed_tests.py",
            f"{tool} {root}/bkf/tooling/tests/changed_tests.py", "python3 ./bkf/tooling/tests/changed_tests.py",
            "python3 bkf/tooling/bkf_cli.py skills --check", "bash agent-skills/tests/e2e-agent-cli.sh",
            "sh -e agent-skills/tests/e2e-agent-cli.sh x", "zsh -c 'bash agent-skills/tests/e2e-agent-cli.sh'",
            "timeout 600 python3 bkf/tooling/tests/changed_tests.py",
        )
        self.assert_refused(f"{root}/bkf/tooling/tests", "python3 changed_tests.py",
                            "python3 changed_tests.py --workers 4 test_a.py")
        self.assertIn("belongs to step `tooling-tests`", self.judge("python3 bkf/tooling/tests/changed_tests.py", root))
        self.assertIn("step `unit-kind`",
                      self.judge("python3 changed_tests.py --workers 4 test_a.py", f"{root}/bkf/tooling/tests"))
        self.assert_allowed(
            root, "python3 bkf/tooling/bkf_cli.py validate .", "python3 bkf/tooling/bkf_cli.py skills",
            "python3 bkf/tooling/bkf_cli.py search check", "python3 -c 'print(1)' bkf/tooling/tests/changed_tests.py",
            "python3 -m json.tool bkf.json", "bash agent-skills/tests/other.sh", "python3 changed_tests.py",
            "bash -lc 'echo agent-skills/tests/e2e-agent-cli.sh'",
        )

    def test_commands_that_only_mention_or_ask_about_tests_are_allowed(self) -> None:
        self.assert_allowed(
            self.repository(declaration(2)),
            "command -v vitest", "which pytest", "pytest --version", "npx vitest --help", "pnpm add -D vitest",
            "playwright install", "xcodebuild -scheme test build", "python3 -c 'import unittest'",
            "python3 bkf_cli.py test a", "git commit -m 'pnpm test'", "rg 'pytest|vitest' .",
            "cat > x.sh <<'EOF'\npnpm test\nEOF", "timeout 9 bkf check api", "homelab run -- pnpm test",
            "bkf test $(git ls-files '*.test.ts')",
        )

    def test_the_message_names_the_step_of_a_declared_command(self) -> None:
        root = self.repository(declaration(2))
        for command, named in (
            ("npm run jogo:manual", "belongs to step `jogo-manual`."),
            ("pnpm --filter @hub/api test", "belongs to step `api`."),
            ("pnpm test", "belongs to step `api`, step `web`."),
            ("node scripts/unit-runner.mjs a.test.ts", "belongs to step `unit-tests`."),
        ):
            with self.subTest(command=command):
                self.assertIn(named, self.judge(command, root))
        self.assertNotIn("belongs to", self.judge("pytest", root))

    def test_other_folders_let_every_refused_command_pass(self) -> None:
        for name, cwd in (
            ("version 1", self.repository(declaration(1))),
            ("invalid bkf.json", self.repository(json.dumps({"check": {"version": 2}}))),
            ("unreadable bkf.json", self.repository("{")),
            ("no bkf.json", self.repository(None)),
            ("outside git", self.repository(declaration(2), git=False)),
        ):
            with self.subTest(folder=name):
                self.assert_allowed(cwd, *REFUSED)

    def test_one_git_call_and_one_declaration_read_at_most_per_bash_call(self) -> None:
        root = self.repository(declaration(2))
        for command, calls in (("pnpm build && pnpm dev && bash -c 'pnpm lint; pytest'", 1), ("git status && ls", 0)):
            with self.subTest(command=command), \
                    patch.object(verify_guard.subprocess, "run", wraps=subprocess.run) as git, \
                    patch.object(check_plan, "declared", wraps=check_plan.declared) as read:
                self.judge(command, root)
                self.assertEqual((git.call_count, read.call_count), (calls, calls))


if __name__ == "__main__":
    unittest.main()
