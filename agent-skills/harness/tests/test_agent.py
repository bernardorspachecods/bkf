import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from harness import agent
from harness.engine.run import RunError
from hermetic import pin_backend
from harness.receipt import receipt_path

HARNESS_DIR = pathlib.Path(__file__).resolve().parents[1]


class AgentCliTests(unittest.TestCase):
    def setUp(self):
        pin_backend(self)
        self.temp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp.name)
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self.arg_log = self.root / "arguments.json"
        self.input_log = self.root / "input.bin"
        self.fake_codex = self.bin_dir / "codex"
        self.fake_codex.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, signal, sys\n"
            "arguments = sys.argv[1:]\n"
            "with open(os.environ['ARG_LOG'], 'w') as output:\n"
            "    json.dump(arguments, output)\n"
            "with open(os.environ['INPUT_LOG'], 'wb') as output:\n"
            "    output.write(sys.stdin.buffer.read())\n"
            "if os.environ.get('BRIDGE_VISIBLE'):\n"
            "    with open(os.environ['BRIDGE_VISIBLE'], 'w') as output:\n"
            "        output.write(str(os.path.isdir(os.path.join(os.environ['WORKDIR'], '.plan-porteiro'))))\n"
            "import time\n"
            "end = time.monotonic() + float(os.environ.get('FAKE_SLEEP', '0'))\n"
            "while time.monotonic() < end:\n"
            "    time.sleep(0.1)\n"
            "    if os.environ.get('FAKE_TICK'):\n"
            "        sys.stdout.write('{\\\"type\\\":\\\"tick\\\"}\\n'); sys.stdout.flush()\n"
            "if os.environ.get('PONTE_GATE_OUT'):\n"
            "    import subprocess\n"
            "    done = subprocess.run([os.path.join(os.environ['WORKDIR'], '.plan-porteiro', 'ponte'), 'gate'], capture_output=True)\n"
            "    with open(os.environ['PONTE_GATE_OUT'], 'wb') as output:\n"
            "        output.write(done.stdout + b'exit=' + str(done.returncode).encode())\n"
            "with open(arguments[arguments.index('-o') + 1], 'w') as output:\n"
            "    output.write('last message')\n"
            "sys.stdout.write('{\\\"type\\\":\\\"event\\\"}\\n')\n"
            "sys.stderr.write('fake stderr\\n')\n"
            "if os.environ.get('KILL_SIGNAL'):\n"
            "    os.kill(os.getpid(), int(os.environ['KILL_SIGNAL']))\n"
            "sys.exit(int(os.environ.get('FAKE_EXIT', '0')))\n",
            encoding="utf-8",
        )
        self.fake_codex.chmod(0o755)
        self.guide = self.root / "guide.md"
        self.guide.write_text(
            "# Guide\n\n- Keep the directive.\n<!-- inject: rule.md -->\n",
            encoding="utf-8",
        )
        self.rule = self.root / "rule.md"
        self.rule.write_text("# Injected\n\n- Follow this directive.\n", encoding="utf-8")
        self.prompt = self.root / "prompt.md"
        self.prompt.write_text(
            "# Prompt\n\nDo the work.\n\n"
            "Open and follow the role guide: {0} (read-only).\n".format(self.guide),
            encoding="utf-8",
        )
        self.prefix = self.root / "run"
        self.env = os.environ.copy()
        self.env["PYTHONPATH"] = str(HARNESS_DIR)
        self.env["PATH"] = str(self.bin_dir) + os.pathsep + self.env.get("PATH", "")
        self.env["ARG_LOG"] = str(self.arg_log)
        self.env["INPUT_LOG"] = str(self.input_log)
        self.env["WORKDIR"] = str(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def run_agent(self, *extra, backend="codex", env=None):
        arguments = [
            sys.executable,
            "-m",
            "harness",
            "agent",
            "run",
            "--dir",
            str(self.root),
            "--prompt",
            str(self.prompt),
            "--out-prefix",
            str(self.prefix),
            "--model",
            "gpt-test",
            "--effort",
            "high",
        ]
        if backend is not None:
            arguments.extend(["--backend", backend])
        arguments.extend(extra)
        return subprocess.run(
            arguments,
            cwd=str(HARNESS_DIR),
            env=env or self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def recorded_arguments(self):
        return json.loads(self.arg_log.read_text(encoding="utf-8"))

    def assert_outputs_created(self):
        self.assertTrue(pathlib.Path(str(self.prefix) + ".events.jsonl").is_file())
        self.assertTrue(pathlib.Path(str(self.prefix) + ".stderr.log").is_file())
        self.assertTrue(pathlib.Path(str(self.prefix) + ".last-message.md").is_file())

    def test_codex_arguments_without_tier(self):
        result = self.run_agent()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.recorded_arguments(),
            [
                "exec",
                "--skip-git-repo-check",
                "-C",
                str(self.root),
                "-m",
                "gpt-test",
                "-c",
                'model_reasoning_effort="high"',
                "-s",
                "workspace-write",
                "--json",
                "-o",
                str(self.prefix) + ".last-message.md",
                "-",
            ],
        )

    def test_codex_arguments_with_tier_and_non_default_sandbox(self):
        result = self.run_agent("--tier", "fast", "--sandbox", "read-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.recorded_arguments(),
            [
                "exec",
                "-c",
                'service_tier="fast"',
                "--skip-git-repo-check",
                "-C",
                str(self.root),
                "-m",
                "gpt-test",
                "-c",
                'model_reasoning_effort="high"',
                "-s",
                "read-only",
                "--json",
                "-o",
                str(self.prefix) + ".last-message.md",
                "-",
            ],
        )

    def test_prompt_is_injected_before_being_sent_on_stdin_and_outputs_are_named(self):
        result = self.run_agent()
        self.assertEqual(result.returncode, 0, result.stderr)
        received = self.input_log.read_bytes()
        self.assertIn(b"- Follow this directive.", received)
        self.assertIn(b"<!-- rules injected by the script -->", received)
        self.assertEqual(received, self.prompt.read_bytes())
        self.assert_outputs_created()
        self.assertEqual(
            pathlib.Path(str(self.prefix) + ".events.jsonl").read_bytes(),
            b'{"type":"event"}\n',
        )
        self.assertEqual(
            pathlib.Path(str(self.prefix) + ".stderr.log").read_bytes(), b"fake stderr\n"
        )
        self.assertEqual(
            pathlib.Path(str(self.prefix) + ".last-message.md").read_text(encoding="utf-8"),
            "last message",
        )

    def test_agent_bridge_is_present_only_during_backend_run(self):
        subprocess.run(["git", "-C", str(self.root), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.email", "test@example.com"], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.name", "Test"], check=True)
        (self.root / "bkf.json").write_text(
            json.dumps({"bridge": {"pnpmScripts": []}}), encoding="utf-8"
        )
        (self.root / "package.json").write_text(json.dumps({"scripts": {}}), encoding="utf-8")
        subprocess.run(["git", "-C", str(self.root), "add", "-A"], check=True)
        tree = subprocess.run(
            ["git", "-C", str(self.root), "write-tree"], check=True,
            stdout=subprocess.PIPE, text=True,
        ).stdout.strip()
        base_file = self.root / "base"
        base_file.write_text(tree + "\n", encoding="utf-8")
        visible = self.root / "bridge-visible"
        self.env["BRIDGE_VISIBLE"] = str(visible)
        result = self.run_agent(
            "--bridge-base-file", str(base_file), "--bridge-log", str(self.root / "porteiro.log"),
            "--bridge-unit", "test-unit",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(visible.read_text(), "True")
        self.assertFalse((self.root / ".plan-porteiro").exists())

    def test_agent_without_bridge_flags_keeps_bridge_absent(self):
        visible = self.root / "bridge-visible"
        self.env["BRIDGE_VISIBLE"] = str(visible)
        result = self.run_agent()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(visible.read_text(), "False")

    def test_agent_ponte_gate_runs_the_brief_gate_and_writes_the_receipt(self):
        subprocess.run(["git", "-C", str(self.root), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.email", "test@example.com"], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.name", "Test"], check=True)
        (self.root / "bkf.json").write_text(json.dumps({"bridge": {"pnpmScripts": []}}), encoding="utf-8")
        (self.root / "package.json").write_text(json.dumps({"scripts": {}}), encoding="utf-8")
        subprocess.run(["git", "-C", str(self.root), "add", "-A"], check=True)
        tree = subprocess.run(
            ["git", "-C", str(self.root), "write-tree"], check=True,
            stdout=subprocess.PIPE, text=True,
        ).stdout.strip()
        base_file = self.root / "base"
        base_file.write_text(tree + "\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.root), "commit", "-q", "-m", "unit base"], check=True)
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        brief = pathlib.Path(outside.name) / "brief.md"
        brief.write_text("# Unit\n\n```gate\nprintf gate-ok\n```\n", encoding="utf-8")
        unit = pathlib.Path(outside.name) / "unit"
        gate_output = pathlib.Path(outside.name) / "ponte-gate.out"
        self.env["PONTE_GATE_OUT"] = str(gate_output)
        result = self.run_agent(
            "--bridge-base-file", str(base_file), "--bridge-log", str(self.root / "porteiro.log"),
            "--bridge-unit", "test-unit", "--bridge-receipt-dir", str(unit), "--bridge-gate-brief", str(brief),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = gate_output.read_bytes()
        self.assertTrue(output.endswith(b"exit=0"), output)
        self.assertIn(b"Result: all green (1 commands).", output)
        receipt = json.loads(receipt_path(unit).read_text(encoding="utf-8"))
        self.assertEqual(receipt["red"], 0)
        self.assertEqual(receipt["commands"], ["printf gate-ok"])
        line = (self.root / "porteiro.log").read_text(encoding="utf-8").splitlines()[0]
        self.assertRegex(line, r"\ttest-unit\tALLOWED exit=0 \d+s\tgate$")

    def test_bridge_receipt_and_gate_brief_require_the_base_file(self):
        result = self.run_agent("--bridge-receipt-dir", str(self.root / "unit"))
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"--bridge-receipt-dir and --bridge-gate-brief require --bridge-base-file", result.stderr)

    def test_unreadable_bridge_gate_brief_exits_two_without_starting_the_agent(self):
        base_file = self.root / "base"
        base_file.write_text("unused\n", encoding="utf-8")
        visible = self.root / "bridge-visible"
        self.env["BRIDGE_VISIBLE"] = str(visible)
        result = self.run_agent(
            "--bridge-base-file", str(base_file), "--bridge-log", str(self.root / "porteiro.log"),
            "--bridge-unit", "test-unit", "--bridge-gate-brief", str(self.root / "missing-brief.md"),
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"missing-brief.md", result.stderr)
        self.assertFalse(visible.exists())

    def run_in_process(self, **environment):
        patched = dict(self.env)
        patched.update(environment)
        with mock.patch.dict(os.environ, patched, clear=True):
            return agent.run_agent(
                str(self.root), str(self.prompt), str(self.prefix), "gpt-test", "high", backend="codex"
            )

    def spawn_kwargs(self, in_thread):
        calls = []
        real_popen = subprocess.Popen

        def recording_popen(*args, **kwargs):
            calls.append(kwargs)
            return real_popen(*args, **kwargs)

        with mock.patch.object(agent.subprocess, "Popen", recording_popen):
            if in_thread:
                results = []
                worker = threading.Thread(target=lambda: results.append(self.run_in_process()))
                worker.start()
                worker.join()
                self.assertEqual(results, [0])
            else:
                self.assertEqual(self.run_in_process(), 0)
        return calls[0]

    def test_agent_that_writes_nothing_for_the_stall_timeout_is_ended(self):
        started = time.monotonic()
        result = self.run_in_process(FAKE_SLEEP="30", HARNESS_AGENT_STALL_TIMEOUT="1")
        self.assertEqual(result, agent.STALLED_EXIT)
        self.assertLess(time.monotonic() - started, 15)

    def test_agent_that_keeps_writing_is_not_ended_by_the_stall_timeout(self):
        result = self.run_in_process(FAKE_SLEEP="3", FAKE_TICK="1", HARNESS_AGENT_STALL_TIMEOUT="1")
        self.assertEqual(result, 0)

    def test_zero_stall_timeout_waits_for_the_agent(self):
        result = self.run_in_process(FAKE_SLEEP="2", HARNESS_AGENT_STALL_TIMEOUT="0")
        self.assertEqual(result, 0)

    def test_agent_is_marked_as_delegated_in_its_environment(self):
        for in_thread in (False, True):
            self.assertEqual(self.spawn_kwargs(in_thread)["env"]["BKF_DELEGATED"], "1")

    def test_agent_does_not_inherit_the_callers_window(self):
        with mock.patch.dict(os.environ, {"TMUX": "/tmp/tmux-1/default,1,0", "TMUX_PANE": "%3"}):
            for in_thread in (False, True):
                environment = self.spawn_kwargs(in_thread)["env"]
                self.assertNotIn("TMUX", environment)
                self.assertNotIn("TMUX_PANE", environment)

    def test_main_thread_masks_signals_while_the_agent_registers(self):
        self.assertIn("preexec_fn", self.spawn_kwargs(in_thread=False))

    def test_worker_thread_does_not_use_preexec_fn(self):
        self.assertNotIn("preexec_fn", self.spawn_kwargs(in_thread=True))

    def test_agent_started_in_a_worker_thread_ends_when_the_run_is_stopping(self):
        results = []
        agent.stopping.set()
        try:
            worker = threading.Thread(
                target=lambda: results.append(self.run_in_process(FAKE_SLEEP="30"))
            )
            worker.start()
            worker.join(timeout=10)
        finally:
            agent.stopping.clear()
        self.assertFalse(worker.is_alive())
        self.assertEqual(results, [128 + signal.SIGTERM])

    def test_exit_status_is_propagated(self):
        environment = self.env.copy()
        environment["FAKE_EXIT"] = "23"
        result = self.run_agent(env=environment)
        self.assertEqual(result.returncode, 23)

    def test_signal_death_maps_to_shell_status(self):
        environment = self.env.copy()
        environment["KILL_SIGNAL"] = str(signal.SIGTERM)
        result = self.run_agent(env=environment)
        self.assertEqual(result.returncode, 128 + signal.SIGTERM)

    def test_failed_injection_does_not_start_agent(self):
        self.guide.write_text("<!-- inject: missing.md -->\n", encoding="utf-8")
        result = self.run_agent()
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"does not exist", result.stderr)
        self.assertFalse(self.arg_log.exists())
        self.assertFalse(self.input_log.exists())

    def test_injection_filesystem_error_exits_one_without_starting_agent(self):
        self.prompt.unlink()
        result = self.run_agent()
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"No such file", result.stderr)
        self.assertFalse(self.arg_log.exists())
        self.assertFalse(self.input_log.exists())

    def test_unknown_backend_exits_two_without_starting_agent(self):
        result = self.run_agent(backend="gemini")
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"backend not implemented: gemini", result.stderr)
        self.assertFalse(self.arg_log.exists())

    def test_backend_quota_text_matches_bash_extraction(self):
        backend = agent.CodexBackend()
        events = self.root / "quota.events.jsonl"
        cases = (
            ('{"message":"You\'ve hit your usage limit. try again at 2026-10-23 10:00 UTC"}\n',
             "2026-10-23 10:00 UTC"),
            ('{"message":"You’ve hit your usage limit. try again at tomorrow \\"later\\""}\n',
             'tomorrow \\"later\\"'),
            ('{"message":"You’ve hit your usage limit. Please wait"}\n',
             "You’ve hit your usage limit. Please wait"),
        )
        for content, expected in cases:
            with self.subTest(content=content):
                events.write_text(content, encoding="utf-8")
                self.assertEqual(backend.quota_text(str(events)), expected)

    def test_backend_quota_text_ignores_the_phrase_inside_other_events(self):
        backend = agent.CodexBackend()
        with tempfile.TemporaryDirectory() as directory:
            events = pathlib.Path(directory) / "events.jsonl"
            quoted = {"type": "item.completed", "item": {"aggregated_output": "You've hit your usage limit. try again at tomorrow"}}
            failed = {"type": "turn.failed", "error": {"message": "You've hit your usage limit. try again at 5:44 PM."}}
            events.write_text(json.dumps(quoted) + "\n" + json.dumps(failed) + "\n", encoding="utf-8")
            self.assertEqual(backend.quota_text(str(events)), "5:44 PM.")
            events.write_text(json.dumps(quoted) + "\n", encoding="utf-8")
            self.assertIsNone(backend.quota_text(str(events)))

    def test_backend_quota_text_uses_first_matching_line_and_returns_none_without_match(self):
        backend = agent.CodexBackend()
        events = self.root / "quota.events.jsonl"
        events.write_text(
            '{"message":"hit your usage limit; try again at first"}\n'
            '{"message":"hit your usage limit; try again at second"}\n',
            encoding="utf-8",
        )
        self.assertEqual(backend.quota_text(str(events)), "first")
        events.write_text('{"message":"other event"}\n', encoding="utf-8")
        self.assertIsNone(backend.quota_text(str(events)))

    def test_get_backend_returns_registered_class_or_none(self):
        self.assertIs(agent.get_backend("agy"), agent.AgyBackend)
        self.assertIs(agent.get_backend("codex"), agent.CodexBackend)
        self.assertIs(agent.get_backend("claude"), agent.ClaudeBackend)
        self.assertIsNone(agent.get_backend("unknown"))

    def test_agent_run_refuses_agy_backend(self):
        result = self.run_agent(backend="agy")
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"backend not implemented: agy", result.stderr)
        self.assertFalse(self.arg_log.exists())


class BackendRegistryTests(unittest.TestCase):
    def test_backend_metadata(self):
        self.assertEqual(
            (
                agent.AgyBackend.executable,
                agent.AgyBackend.default_model,
                agent.AgyBackend.default_effort,
                agent.AgyBackend.kit,
                agent.AgyBackend.host_launch,
                agent.AgyBackend.cell_last_message,
            ),
            ("agy", "gemini-4-hydrogen-medium", "medium", None, True, None),
        )
        self.assertEqual(
            (
                agent.CodexBackend.executable,
                agent.CodexBackend.default_model,
                agent.CodexBackend.default_effort,
                agent.CodexBackend.kit,
                agent.CodexBackend.host_launch,
                agent.CodexBackend.cell_last_message,
            ),
            ("codex", "gpt-6-luna", "high", "codex", True, "/home/agent/last-message.md"),
        )
        self.assertEqual(
            (
                agent.ClaudeBackend.executable,
                agent.ClaudeBackend.default_model,
                agent.ClaudeBackend.default_effort,
                agent.ClaudeBackend.kit,
                agent.ClaudeBackend.host_launch,
                agent.ClaudeBackend.cell_last_message,
            ),
            ("claude", "claude-haiku-5-5", "medium", "claude", False, None),
        )

    def test_launch_commands(self):
        agy_cmd, agy_stdin = agent.AgyBackend().launch_command(
            "/work", "m-agy", "low", None, "/tmp/last.md", "do work"
        )
        self.assertFalse(agy_stdin)
        self.assertEqual(
            agy_cmd,
            [
                "agy",
                "--output-format",
                "stream-json",
                "--disable-slash-commands",
                "--model",
                "m-agy",
                "--effort",
                "low",
                "--sandbox",
                "--dangerously-skip-permissions",
                "--print=do work",
            ],
        )

        codex_cmd, codex_stdin = agent.CodexBackend().launch_command(
            "/work", "m-codex", "high", "fast", "/tmp/last.md", "do work"
        )
        self.assertTrue(codex_stdin)
        self.assertEqual(
            codex_cmd,
            [
                "codex",
                "exec",
                "-c",
                'service_tier="fast"',
                "--skip-git-repo-check",
                "-C",
                "/work",
                "-m",
                "m-codex",
                "-c",
                'model_reasoning_effort="high"',
                "-s",
                "workspace-write",
                "--json",
                "-o",
                "/tmp/last.md",
                "-",
            ],
        )

        codex_no_tier, _ = agent.CodexBackend().launch_command(
            "/work", "m-codex", "high", None, "/tmp/last.md", "do work"
        )
        self.assertNotIn("-c", codex_no_tier[:3])

        with self.assertRaises(RunError) as error:
            agent.ClaudeBackend().launch_command("/work", "m-claude", "medium", None, "/tmp/last.md", "do work")
        self.assertEqual(str(error.exception), "claude runs only in a cell")

    def test_cell_commands(self):
        with self.assertRaises(NotImplementedError):
            agent.AgyBackend().cell_command("m-agy", "medium", None)

        self.assertEqual(
            agent.CodexBackend().cell_command("m-codex", "high", "fast"),
            [
                "codex",
                "exec",
                "-c",
                'service_tier="fast"',
                "--skip-git-repo-check",
                "-C",
                "/home/agent/work",
                "-m",
                "m-codex",
                "-c",
                'model_reasoning_effort="high"',
                "-s",
                "danger-full-access",
                "--json",
                "-o",
                "/home/agent/last-message.md",
                "-",
            ],
        )
        self.assertEqual(
            agent.CodexBackend().cell_command("m-codex", "high", None),
            [
                "codex",
                "exec",
                "--skip-git-repo-check",
                "-C",
                "/home/agent/work",
                "-m",
                "m-codex",
                "-c",
                'model_reasoning_effort="high"',
                "-s",
                "danger-full-access",
                "--json",
                "-o",
                "/home/agent/last-message.md",
                "-",
            ],
        )
        self.assertEqual(
            agent.ClaudeBackend().cell_command("m-claude", "medium", "fast"),
            [
                "claude",
                "-p",
                "--output-format",
                "stream-json",
                "--verbose",
                "--no-session-persistence",
                "--model",
                "m-claude",
                "--effort",
                "medium",
                "--dangerously-skip-permissions",
            ],
        )

    def test_agy_finish_extracts_last_success_response(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            events = root / "events.jsonl"
            last_message = root / "last-message.md"
            agent.AgyBackend().finish(events, last_message)
            self.assertFalse(last_message.exists())

            events.write_text(
                "\n".join([
                    "{not json",
                    json.dumps({"event": "result", "result": {"status": "ERROR", "response": "bad"}}),
                ]) + "\n",
                encoding="utf-8",
            )
            agent.AgyBackend().finish(events, last_message)
            self.assertFalse(last_message.exists())

            events.write_text(
                "\n".join([
                    json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "first"}}),
                    json.dumps({"event": "result", "result": {"status": "ERROR", "response": "ignored"}}),
                    json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "final"}}),
                ]) + "\n",
                encoding="utf-8",
            )
            agent.AgyBackend().finish(str(events), str(last_message))
            self.assertEqual(last_message.read_text(encoding="utf-8"), "final")

if __name__ == "__main__":
    unittest.main()
