import errno
import json
import os
import pathlib
import re
import subprocess
import tempfile
import time
import unittest
from unittest import mock

import unit_bridge as bridge
import unit_gate
from unit_receipt import receipt_path, receipt_passes


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp.name)
        self.checkout = self.root / "checkout"
        self.checkout.mkdir()
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "Test")
        self.write_package({"db:test": "printf base", "db:prod": "printf prod"})
        self.write_config({"bridge": {"pnpmScripts": ["^db:test$"]}})
        self.base = self.tree()
        self.base_file = self.root / "base"
        self.base_file.write_text(self.base + "\n", encoding="utf-8")
        self.log = self.root / "porteiro.log"
        poll = mock.patch.object(bridge, "_POLL_SECONDS", 0.01)
        poll.start()
        self.addCleanup(poll.stop)
        client_poll = mock.patch.dict(os.environ, {"PORTEIRO_POLL": "0.01"})
        client_poll.start()
        self.addCleanup(client_poll.stop)

    def tearDown(self):
        self.temp.cleanup()

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.checkout)] + list(args),
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ).stdout.decode("utf-8").strip()

    def write_package(self, scripts):
        (self.checkout / "package.json").write_text(
            json.dumps({"scripts": scripts}), encoding="utf-8"
        )

    def write_config(self, value, name="bkf.json"):
        (self.checkout / name).write_text(
            value if isinstance(value, str) else json.dumps(value),
            encoding="utf-8",
        )

    def tree(self):
        self.git("add", "-A")
        return self.git("write-tree")

    def allowed(self, argv, commands=()):
        return bridge.porteiro_allowed(
            self.checkout, self.base_file, list(commands), argv
        )

    def test_gate_command_is_the_only_shell_request_and_keeps_exit_code(self):
        self.assertEqual(
            self.allowed(["bash", "-c", "exit 7"], ["bash -c exit 7"]),
            ("shell", ""),
        )
        self.assertEqual(self.allowed(["echo", "gate-ok"], ["echo gate-ok"]), ("shell", ""))
        self.assertNotEqual(self.allowed(["echo", "gate-no"], ["echo gate-ok"])[0], "shell")

    def test_pnpm_pattern_is_anchored(self):
        self.write_config({"bridge": {"pnpmScripts": ["db:test"]}})
        self.base_file.write_text(self.tree() + "\n", encoding="utf-8")
        self.assertEqual(self.allowed(["pnpm", "db:test"]), ("argv", ""))
        self.assertEqual(
            self.allowed(["pnpm", "db:test:child"]),
            (None, "db:test:child is not in the pnpm scripts that bkf.json allows"),
        )

    def test_charset_guard_precedes_pattern_and_script_lookup(self):
        self.write_config({"bridge": {"pnpmScripts": [".*"]}})
        self.base_file.write_text(self.tree() + "\n", encoding="utf-8")
        self.assertEqual(
            self.allowed(["pnpm", "db:test;touch pwned"]),
            (None, "db:test;touch pwned has characters that are not allowed"),
        )

    def test_pattern_must_compile_alone(self):
        self.write_config({"bridge": {"pnpmScripts": ["^db:test$", "x)|(.*"]}})
        self.base_file.write_text(self.tree() + "\n", encoding="utf-8")
        self.assertEqual(
            self.allowed(["pnpm", "db:test"]),
            (None, "the bkf.json at the unit's base is not usable: only gate commands run"),
        )

    def test_unparseable_or_wrong_shape_config_is_unusable(self):
        for config in ("{not json", {"bridge": {"pnpmScripts": "db:test"}}):
            with self.subTest(config=config):
                self.write_config(config)
                self.base_file.write_text(self.tree() + "\n", encoding="utf-8")
                self.assertEqual(
                    self.allowed(["pnpm", "db:test"]),
                    (None, "the bkf.json at the unit's base is not usable: only gate commands run"),
                )

    def test_an_off_bridge_is_the_same_as_an_absent_one(self):
        self.write_config({"bridge": {"off": "no pnpm scripts here"}})
        self.base_file.write_text(self.tree() + "\n", encoding="utf-8")
        self.assertEqual(
            self.allowed(["pnpm", "db:test"]),
            (None, "the bkf.json at the unit's base is not usable: only gate commands run"),
        )

    def test_a_malformed_off_bridge_is_refused_with_the_bridge_error(self):
        for config in ({"bridge": {"off": "  "}}, {"bridge": {"off": "no", "pnpmScripts": ["^db:test$"]}}):
            with self.subTest(config=config):
                self.write_config(config)
                self.base_file.write_text(self.tree() + "\n", encoding="utf-8")
                with self.assertRaisesRegex(bridge.RunError, "bkf.json: bridge must be"):
                    self.allowed(["pnpm", "db:test"])

    def test_checkout_only_config_is_ignored(self):
        self.git("rm", "--cached", "bkf.json")
        self.base_file.write_text(self.git("write-tree") + "\n", encoding="utf-8")
        self.assertEqual(
            self.allowed(["pnpm", "db:test"]),
            (None, "no bkf.json at the unit's base: only gate commands run"),
        )

    def test_base_tree_can_contain_config_not_in_checkout_index(self):
        base_tree = self.tree()
        self.git("rm", "--cached", "bkf.json")
        self.base_file.write_text(base_tree + "\n", encoding="utf-8")
        self.assertEqual(self.allowed(["pnpm", "db:test"]), ("argv", ""))

    def test_the_old_name_alone_at_the_base_is_treated_as_undeclared(self):
        self.git("rm", "-q", "--cached", "bkf.json")
        (self.checkout / "bkf.json").unlink()
        self.write_config({"bridge": {"pnpmScripts": ["^db:test$"]}}, ".plan-run.json")
        self.base_file.write_text(self.tree() + "\n", encoding="utf-8")
        self.assertEqual(
            self.allowed(["pnpm", "db:test"]),
            (None, "no bkf.json at the unit's base: only gate commands run"),
        )

    def test_bkf_json_wins_over_the_old_name_when_both_are_at_the_base(self):
        self.write_config({"bridge": {"pnpmScripts": ["^db:prod$"]}}, ".plan-run.json")
        self.base_file.write_text(self.tree() + "\n", encoding="utf-8")
        self.assertEqual(self.allowed(["pnpm", "db:test"]), ("argv", ""))
        self.assertEqual(
            self.allowed(["pnpm", "db:prod"]),
            (None, "db:prod is not in the pnpm scripts that bkf.json allows"),
        )

    def test_no_declaration_at_the_base_names_bkf_json(self):
        self.git("rm", "-q", "--cached", "bkf.json")
        (self.checkout / "bkf.json").unlink()
        self.base_file.write_text(self.tree() + "\n", encoding="utf-8")
        self.assertEqual(
            self.allowed(["pnpm", "db:test"]),
            (None, "no bkf.json at the unit's base: only gate commands run"),
        )

    def test_changed_checkout_script_is_refused(self):
        self.write_package({"db:test": "printf changed", "db:prod": "printf prod"})
        self.assertEqual(
            self.allowed(["pnpm", "db:test"]),
            (None, "db:test was changed in this unit"),
        )

    def test_refusal_reasons_match_the_bridge(self):
        self.assertEqual(self.allowed([]), (None, "empty request"))
        self.assertEqual(
            self.allowed(["pnpm"]),
            (None, "not allowed: only the pnpm scripts listed in bkf.json at the unit's base and the gate commands of the brief"),
        )
        self.assertEqual(
            self.allowed(["pnpm", "db:prod"]),
            (None, "db:prod is not in the pnpm scripts that bkf.json allows"),
        )
        self.assertEqual(
            self.allowed(["pnpm", "missing"]),
            (None, "missing is not in the pnpm scripts that bkf.json allows"),
        )
        self.write_config({"bridge": {"pnpmScripts": ["^db:ghost$"]}})
        self.base_file.write_text(self.tree() + "\n", encoding="utf-8")
        self.assertEqual(
            self.allowed(["pnpm", "db:ghost"]),
            (None, "db:ghost is not a script of the unit's base"),
        )
        self.assertEqual(
            self.allowed(["rm", "-rf", "."])[1],
            "not allowed: only the pnpm scripts listed in bkf.json at the unit's base and the gate commands of the brief",
        )

    def test_refusal_of_a_gate_command_variant_names_the_gate_commands(self):
        gate = "pnpm --filter @hub/api test:db"
        mode, reason = self.allowed(["pnpm", "--filter", "@hub/api", "test:db", "--", "one.test.ts"], [gate])
        self.assertIsNone(mode)
        self.assertIn("exactly as written", reason)
        self.assertIn(gate, reason)
        self.assertNotIn("exactly as written", self.allowed(["pnpm", "other"], [gate])[1])

    def test_timeout_returns_142_and_kills_the_process_group(self):
        self.write_config({"bridge": {"pnpmScripts": []}})
        self.base_file.write_text(self.tree() + "\n", encoding="utf-8")
        marker = self.root / "child.pid"
        command = "sleep 1; touch {0}".format(marker)
        gate = "bash -c '{0}'".format(command)
        with mock.patch.dict(os.environ, {"PLAN_PORTEIRO_TIMEOUT": "0.2"}), bridge.porteiro(
            self.checkout, "01-unit", self.base_file, [gate], self.log
        ):
            script = self.checkout / ".plan-porteiro" / "ponte"
            result = subprocess.run(
                [str(script), "bash", "-c", "'{0}'".format(command)],
                capture_output=True,
            )
        self.assertEqual(result.returncode, 142)
        self.assertTrue(result.stdout.endswith(b"ponte: timed out after 0.2s\n"))
        time.sleep(1.1)
        self.assertFalse(marker.exists())

    def test_timeout_stop_does_not_wait_out_the_grace_for_a_command_that_exits_on_sigterm(self):
        request_dir = self.checkout / ".plan-porteiro" / "req"
        response_dir = self.checkout / ".plan-porteiro" / "res"
        request_dir.mkdir(parents=True)
        response_dir.mkdir()
        request = request_dir / "slow-command"
        request.write_bytes(b"\0".join([b"sleep", b"30", b""]))
        with mock.patch.dict(os.environ, {"PLAN_PORTEIRO_TIMEOUT": "0.1"}), \
             mock.patch.object(bridge, "porteiro_allowed", return_value=("argv", "")):
            started = time.monotonic()
            bridge.porteiro_handle(self.checkout, "01-unit", self.base_file, [], request, self.log)
            elapsed = time.monotonic() - started
        self.assertEqual((response_dir / "slow-command.done").read_text(), "142\n")
        self.assertLess(elapsed, 1.0, "the stop waited out the grace: the stopped child was not reaped")

    def test_missing_executable_publishes_failure_response_and_log(self):
        request_dir = self.checkout / ".plan-porteiro" / "req"
        response_dir = self.checkout / ".plan-porteiro" / "res"
        request_dir.mkdir(parents=True)
        response_dir.mkdir()
        request = request_dir / "missing-command"
        request.write_bytes(b"pnpm\0db:test\0")
        with mock.patch.object(bridge, "porteiro_allowed", return_value=("argv", "")):
            with mock.patch.object(
                bridge.subprocess, "Popen",
                side_effect=FileNotFoundError(errno.ENOENT, "No such file or directory", "pnpm"),
            ):
                bridge.porteiro_handle(
                    self.checkout, "01-unit", self.base_file, [], request, self.log
                )
        self.assertEqual((response_dir / "missing-command.done").read_text(), "127\n")
        self.assertIn(b"pnpm", (response_dir / "missing-command.out").read_bytes())
        line = self.log.read_text(encoding="utf-8").splitlines()[0]
        self.assertRegex(line, r"\t01-unit\tALLOWED exit=127 \d+s\tpnpm db:test$")

    def test_real_ponte_protocol_setup_exclusion_log_and_cleanup(self):
        command = "printf protocol-ok"
        expected_script = bridge.porteiro_ponte_script().encode("utf-8")
        gate_failure = "bash -c 'exit 7'"
        with bridge.porteiro(
            self.checkout, "01-unit", self.base_file, [command, gate_failure], self.log
        ):
            folder = self.checkout / ".plan-porteiro"
            script = folder / "ponte"
            self.assertEqual(script.read_bytes(), expected_script)
            self.assertTrue(os.access(str(script), os.X_OK))
            exclude = pathlib.Path(self.git("rev-parse", "--git-path", "info/exclude"))
            if not exclude.is_absolute():
                exclude = self.checkout / exclude
            self.assertEqual(exclude.read_text().splitlines().count(".plan-porteiro/"), 1)
            result = subprocess.run([str(script), "printf", "protocol-ok"], capture_output=True)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"protocol-ok")
            failed = subprocess.run(
                [str(script), "bash", "-c", "'exit 7'"], capture_output=True
            )
            self.assertEqual(failed.returncode, 7)
            self.assertEqual(failed.stdout, b"")
        self.assertFalse((self.checkout / ".plan-porteiro").exists())
        self.assertEqual(exclude.read_text().splitlines().count(".plan-porteiro/"), 1)
        line = self.log.read_text(encoding="utf-8").splitlines()[0]
        self.assertRegex(line, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\t01-unit\tALLOWED exit=0 \d+s\tprintf protocol-ok$")

    def test_a_command_run_for_the_agent_sees_the_delegated_variable(self):
        command = "printenv BKF_DELEGATED"
        with mock.patch.dict(os.environ):
            os.environ.pop("BKF_DELEGATED", None)
            with bridge.porteiro(self.checkout, "01-unit", self.base_file, [command], self.log):
                result = subprocess.run(
                    [str(self.checkout / ".plan-porteiro" / "ponte"), "printenv", "BKF_DELEGATED"],
                    capture_output=True,
                )
        self.assertEqual((result.returncode, result.stdout), (0, b"1\n"))

    def test_output_is_limited_to_last_200000_bytes(self):
        command = "python3 -c 'import sys; sys.stdout.write(\"x\" * 210000)'"
        with bridge.porteiro(self.checkout, "01-unit", self.base_file, [command], self.log):
            result = subprocess.run(
                [str(self.checkout / ".plan-porteiro" / "ponte"), "python3", "-c", "'import sys; sys.stdout.write(\"x\" * 210000)'"],
                capture_output=True,
            )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(len(result.stdout), 200000)

    def ponte(self, *argv):
        return subprocess.run(
            [str(self.checkout / ".plan-porteiro" / "ponte")] + list(argv), capture_output=True
        )

    def commit_base(self):
        self.git("commit", "-q", "-m", "unit base")

    def test_gate_request_runs_the_gate_and_writes_a_green_receipt(self):
        unit = self.root / "unit"
        self.commit_base()
        commands = ["printf gate-ok", "bash -c 'exit 0'"]
        with bridge.porteiro(
            self.checkout, "01-unit", self.base_file, commands, self.log, receipt_dir=unit
        ):
            result = self.ponte("gate")
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertIn(b"Result: all green", result.stdout)
            self.assertIn(b".plan-porteiro/gate.log", result.stdout)
            self.assertLessEqual(len(result.stdout.splitlines()), 5)
            receipt = json.loads(receipt_path(unit).read_text(encoding="utf-8"))
            self.assertEqual(receipt["red"], 0)
            self.assertEqual(receipt["commands"], commands)
            self.assertTrue(receipt_passes(unit, self.checkout, commands))
            self.assertFalse(receipt_passes(unit, self.checkout, commands[:1]))
        line = self.log.read_text(encoding="utf-8").splitlines()[0]
        self.assertRegex(line, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\t01-unit\tALLOWED exit=0 \d+s\tgate$")

    def test_failing_gate_request_exits_one_and_leaves_a_red_receipt(self):
        unit = self.root / "unit"
        self.commit_base()
        commands = ["printf gate-ok", "bash -c 'exit 7'"]
        with bridge.porteiro(
            self.checkout, "01-unit", self.base_file, commands, self.log, receipt_dir=unit
        ):
            result = self.ponte("gate")
            self.assertEqual(result.returncode, 1)
            self.assertIn(b"Result: RED", result.stdout)
            receipt = json.loads(receipt_path(unit).read_text(encoding="utf-8"))
            self.assertEqual(receipt["red"], 1)
            self.assertFalse(receipt_passes(unit, self.checkout, commands))
        line = self.log.read_text(encoding="utf-8").splitlines()[0]
        self.assertRegex(line, r"\t01-unit\tALLOWED exit=1 \d+s\tgate$")

    def test_gate_request_says_the_checkout_changed_while_the_gate_ran(self):
        unit = self.root / "unit"
        self.commit_base()
        commands = ["echo edited > during-gate.txt"]
        with bridge.porteiro(
            self.checkout, "01-unit", self.base_file, commands, self.log, receipt_dir=unit
        ):
            result = self.ponte("gate")
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn(b"Result: RED\nThe checkout changed while the gate ran", result.stdout)
            self.assertFalse(receipt_passes(unit, self.checkout, commands))

    def test_red_gate_answer_is_bounded_and_full_output_is_replaced_in_checkout(self):
        unit = self.root / "unit"
        self.commit_base()
        marker = self.root / "seen"
        commands = ["if [ -e '{0}' ]; then echo replacement-output; else touch '{0}'; i=0; while [ $i -lt 3000 ]; do echo long-output-$i; i=$((i + 1)); done; fi; exit 9".format(marker)]
        log_file = self.checkout / ".plan-porteiro" / "gate.log"
        with bridge.porteiro(
            self.checkout, "01-unit", self.base_file, commands, self.log, receipt_dir=unit
        ):
            result = self.ponte("gate")
            self.assertEqual(result.returncode, 1)
            self.assertLessEqual(len(result.stdout.splitlines()), 44)
            self.assertIn(b"if [ -e", result.stdout)
            self.assertIn(b".plan-porteiro/gate.log", result.stdout)
            self.assertNotIn(b"long-output-0\n", result.stdout)
            saved = log_file.read_text(encoding="utf-8")
            self.assertIn("long-output-0", saved)
            self.assertIn("long-output-2999", saved)
            self.assertIn("exit code: 9", saved)
            second = self.ponte("gate")
            self.assertEqual(second.returncode, 1)
            replaced = log_file.read_text(encoding="utf-8")
            self.assertIn("replacement-output", replaced)
            self.assertNotIn("long-output-2999", replaced)

    def test_gate_request_is_refused_without_a_receipt_folder(self):
        unit = self.root / "unit"
        self.commit_base()
        with bridge.porteiro(
            self.checkout, "01-unit", self.base_file, ["printf gate-ok"], self.log
        ):
            result = self.ponte("gate")
            self.assertEqual(result.returncode, 126)
            self.assertIn(b"gate is not available: this bridge has no receipt folder", result.stdout)
        self.assertFalse(unit.exists())
        line = self.log.read_text(encoding="utf-8").splitlines()[0]
        self.assertIn("REFUSED (gate is not available: this bridge has no receipt folder)", line)

    def test_gate_request_is_refused_with_an_empty_command_list(self):
        unit = self.root / "unit"
        self.commit_base()
        with bridge.porteiro(
            self.checkout, "01-unit", self.base_file, [], self.log, receipt_dir=unit
        ):
            result = self.ponte("gate")
            self.assertEqual(result.returncode, 126)
            self.assertIn(b"gate is not available: the brief has no gate commands", result.stdout)
        self.assertFalse(unit.exists())

    def test_gate_is_only_the_exact_argv_and_other_requests_are_unchanged(self):
        unit = self.root / "unit"
        self.assertEqual(
            bridge.porteiro_allowed(self.checkout, self.base_file, ["printf gate-ok"], ["gate"], unit),
            ("gate", ""),
        )
        self.assertEqual(
            bridge.porteiro_allowed(self.checkout, self.base_file, ["printf gate-ok"], ["gate", "x"], unit)[0],
            None,
        )
        self.assertEqual(
            bridge.porteiro_allowed(self.checkout, self.base_file, ["printf gate-ok"], ["gate"])[0],
            None,
        )

    def test_gate_timeout_is_read_from_plan_gate_timeout(self):
        unit = self.root / "unit"
        self.commit_base()
        with mock.patch.dict(os.environ, {"PLAN_GATE_TIMEOUT": "0.2"}):
            self.assertEqual(bridge._gate_timeout_value(), 0.2)
        with mock.patch.dict(os.environ, {"PLAN_GATE_TIMEOUT": "soon"}):
            self.assertEqual(bridge._gate_timeout_value(), 900.0)
        with mock.patch.dict(os.environ, {"PLAN_GATE_TIMEOUT": "0.2"}), bridge.porteiro(
            self.checkout, "01-unit", self.base_file, ["sleep 5"], self.log, receipt_dir=unit
        ):
            result = self.ponte("gate")
            self.assertEqual(result.returncode, 1)
            self.assertIn(b"exit code 124", result.stdout)
            receipt = json.loads(receipt_path(unit).read_text(encoding="utf-8"))
            self.assertEqual(receipt["red"], 1)

    def test_shell_mode_bkf_check_command_uses_ceiling_not_porteiro_limit(self):
        gate = "sleep 0.5"
        with mock.patch.dict(os.environ, {"PLAN_PORTEIRO_TIMEOUT": "0.1"}), \
             mock.patch.object(unit_gate, "_BKF_CHECK_CEILING", 1.0), \
             mock.patch.object(unit_gate, "is_bkf_check_command", return_value=True), \
             bridge.porteiro(self.checkout, "01-unit", self.base_file, [gate], self.log):
            result = subprocess.run(
                [str(self.checkout / ".plan-porteiro" / "ponte"), "sleep", "0.5"],
                capture_output=True,
            )
        self.assertEqual(result.returncode, 0)
        self.assertNotIn(b"timed out", result.stdout)

    def test_shell_mode_bkf_check_command_times_out_at_ceiling(self):
        gate = "sleep 2"
        with mock.patch.dict(os.environ, {"PLAN_PORTEIRO_TIMEOUT": "0.1"}), \
             mock.patch.object(unit_gate, "_BKF_CHECK_CEILING", 0.3), \
             mock.patch.object(unit_gate, "is_bkf_check_command", return_value=True), \
             bridge.porteiro(self.checkout, "01-unit", self.base_file, [gate], self.log):
            result = subprocess.run(
                [str(self.checkout / ".plan-porteiro" / "ponte"), "sleep", "2"],
                capture_output=True,
            )
        self.assertEqual(result.returncode, 142)
        self.assertTrue(result.stdout.endswith(b"ponte: timed out after 0.3s\n"))

    def test_ponte_gives_up_after_porteiro_wait_seconds(self):
        script = self.root / "ponte"
        script.write_text(bridge.porteiro_ponte_script(), encoding="utf-8")
        environ = {**os.environ, "PORTEIRO_WAIT": "2", "PORTEIRO_POLL": "0.05"}
        started = time.monotonic()
        result = subprocess.run(["bash", str(script), "anything"], capture_output=True, env=environ, timeout=10)
        elapsed = time.monotonic() - started
        self.assertEqual(result.returncode, 124)
        self.assertGreaterEqual(elapsed, 2.0)
        self.assertLess(elapsed, 4.0)

    def test_porteiro_ponte_default_wait_outlasts_ceiling(self):
        script = bridge.porteiro_ponte_script()
        m = re.search(r"\$\{PORTEIRO_WAIT:-(\d+)\}", script)
        self.assertIsNotNone(m, "PORTEIRO_WAIT default not found in ponte script")
        default_wait = int(m.group(1))
        self.assertGreaterEqual(
            default_wait,
            unit_gate._BKF_CHECK_CEILING + 300,
            "ponte default PORTEIRO_WAIT must be at least ceiling + 300s margin",
        )


class VersionTwoBridgeTests(unittest.TestCase):
    CHECK = {
        "version": 2,
        "budgets": {"fast": 60, "full": 120},
        "tests": {"max_files": 5, "kinds": {"unit": {"files": ["*.test.ts"], "run": "true {files}"}}},
        "steps": {"db": {"run": "pnpm test:db", "inputs": ["package.json"], "slow": True}},
    }

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.checkout = self.root / "checkout"
        self.checkout.mkdir()
        self.git("init", "-q")
        (self.checkout / "package.json").write_text(json.dumps({"scripts": {"test:db": "true"}}), encoding="utf-8")
        self.declare(self.CHECK)
        self.git("add", "-A")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-q", "-m", "unit base")
        self.base_file = self.root / "base"
        self.base_file.write_text(self.git("write-tree") + "\n", encoding="utf-8")
        self.log = self.root / "porteiro.log"
        fake = self.root / "bin" / "bkf"
        fake.parent.mkdir()
        fake.write_text('#!/bin/sh\nprintf "%s|" "$@"\n', encoding="utf-8")
        fake.chmod(0o755)
        patch = mock.patch.dict(os.environ, {"PATH": str(fake.parent) + os.pathsep + os.environ["PATH"]})
        patch.start()
        self.addCleanup(patch.stop)

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.checkout), *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    def declare(self, check):
        (self.checkout / "bkf.json").write_text(json.dumps({"check": check}), encoding="utf-8")

    def bridge(self):
        return bridge.porteiro(
            self.checkout, "01-unit", self.base_file, ["bkf check --fast", "bkf check db"], self.log,
            receipt_dir=self.root / "unit",
        )

    def ponte(self, *argv):
        return subprocess.run(
            [str(self.checkout / ".plan-porteiro" / "ponte"), *argv], capture_output=True, text=True
        )

    def test_it_runs_the_gate_and_bkf_test_without_a_shell(self):
        with self.bridge():
            gate = self.ponte("gate")
            tests = self.ponte("bkf", "test", "a.test.ts", "b c.test.ts;x")

        self.assertEqual(gate.returncode, 0, gate.stdout)
        self.assertIn("all green", gate.stdout)
        self.assertEqual((tests.returncode, tests.stdout), (0, "test|a.test.ts|b c.test.ts;x|"))

    def test_it_refuses_every_other_request_and_names_only_its_two(self):
        with self.bridge():
            for argv in (("pnpm", "test:db"), ("bkf", "check", "db"), ("bkf", "check", "--fast"),
                         ("bkf", "test"), ("bkf", "test", "--help"), ("bash", "-c", "true")):
                with self.subTest(argv=argv):
                    result = self.ponte(*argv)

                    self.assertEqual(result.returncode, 126)
                    self.assertIn("Allowed: gate and bkf test FILE....", result.stdout)
                    self.assertNotIn("pnpm scripts", result.stdout)

    def test_bkf_test_is_refused_when_the_tests_declaration_changed(self):
        kinds = {"unit": {"files": ["*.test.ts"], "run": "rm -rf . {files}"}}
        for check in (
            {**self.CHECK, "tests": {"max_files": 5, "kinds": kinds}},
            {**self.CHECK, "tests": {**self.CHECK["tests"], "max_files": 6}},
            {"off": "no checks"},
            {"version": 2},
        ):
            with self.subTest(check=check), self.bridge():
                self.declare(check)

                result = self.ponte("bkf", "test", "a.test.ts")

                self.assertEqual(result.returncode, 126, result.stdout)
                self.assertIn("bkf test cannot run", result.stdout)
                self.declare(self.CHECK)

    def test_an_edit_outside_the_tests_declaration_keeps_bkf_test(self):
        with self.bridge():
            self.declare({**self.CHECK, "steps": {"other": {"run": "true", "inputs": ["package.json"]}}})

            result = self.ponte("bkf", "test", "a.test.ts")

        self.assertEqual(result.returncode, 0, result.stdout)


if __name__ == "__main__":
    unittest.main()
