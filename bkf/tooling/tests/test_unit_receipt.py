import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from unit_cell import cell_config
from unit_cell_template import template_tag
from unit_diffbase import snapshot_tree, write_base
from unit_errors import RunError
from unit_receipt import (
    forget_receipt,
    receipt_gate_file,
    receipt_passes,
    receipt_path,
    run_unit_gate,
    write_receipt,
)


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.checkout = self.root / "checkout"
        self.checkout.mkdir()
        self.unit = self.root / "unit"
        self.unit.mkdir()
        git_env = os.environ.copy()
        git_env["GIT_CONFIG_NOSYSTEM"] = "1"
        git_env["GIT_CONFIG_GLOBAL"] = os.devnull
        environment = patch.dict(os.environ, git_env)
        environment.start()
        self.addCleanup(environment.stop)
        self.git("init", "-q")
        self.git("config", "user.name", "Unit Test")
        self.git("config", "user.email", "unit@example.invalid")
        (self.checkout / "tracked.txt").write_text("base\n")
        self.git("add", ".")
        self.git("commit", "-qm", "initial")

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.checkout)] + list(args),
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ).stdout.strip()

    def record_green(self, commands=("true",)):
        data = write_receipt(self.unit, str(self.checkout), list(commands), 5)
        self.assertEqual(data["red"], 0)
        return data

    def test_paths_are_inside_the_unit_receipt_folder(self):
        self.assertEqual(receipt_path(self.unit), self.unit / "receipt" / "receipt.json")
        self.assertEqual(receipt_gate_file(self.unit), self.unit / "receipt" / "gate" / "gate.md")

    def test_write_receipt_writes_gate_logs_where_receipt_gate_file_points(self):
        self.record_green()
        self.assertTrue(receipt_gate_file(self.unit).is_file())
        self.assertIn("Result: all green (1 commands).", receipt_gate_file(self.unit).read_text())

    def test_green_receipt_passes(self):
        self.record_green(("true", "true"))
        self.assertTrue(receipt_passes(self.unit, str(self.checkout), ["true", "true"]))

    def test_receipt_tree_is_taken_after_the_gate(self):
        self.record_green(("echo made > generated.txt",))
        self.assertTrue((self.checkout / "generated.txt").is_file())
        self.assertTrue(receipt_passes(self.unit, str(self.checkout), ["echo made > generated.txt"]))

    def test_edited_tree_fails(self):
        self.record_green()
        (self.checkout / "tracked.txt").write_text("edited\n")
        self.assertFalse(receipt_passes(self.unit, str(self.checkout), ["true"]))

    def test_new_untracked_file_fails(self):
        self.record_green()
        (self.checkout / "new.txt").write_text("new\n")
        self.assertFalse(receipt_passes(self.unit, str(self.checkout), ["true"]))

    def test_different_commands_fail(self):
        self.record_green(("true", "true"))
        self.assertFalse(receipt_passes(self.unit, str(self.checkout), ["true", "echo other"]))
        self.assertFalse(receipt_passes(self.unit, str(self.checkout), ["true"]))

    def test_red_receipt_fails(self):
        data = write_receipt(self.unit, str(self.checkout), ["false"], 5)
        self.assertEqual(data["red"], 1)
        self.assertEqual(json.loads(receipt_path(self.unit).read_text())["red"], 1)
        self.assertFalse(receipt_passes(self.unit, str(self.checkout), ["false"]))

    def test_missing_receipt_fails(self):
        self.assertFalse(receipt_passes(self.unit, str(self.checkout), ["true"]))

    def test_unreadable_json_fails(self):
        self.record_green()
        for content in ("{not json", "[]", '"green"'):
            with self.subTest(content=content):
                receipt_path(self.unit).write_text(content, encoding="utf-8")
                self.assertFalse(receipt_passes(self.unit, str(self.checkout), ["true"]))

    def test_receipt_without_integer_red_fails(self):
        self.record_green()
        receipt = json.loads(receipt_path(self.unit).read_text())
        for red in (None, 0.0, False):
            with self.subTest(red=red):
                receipt["red"] = red
                receipt_path(self.unit).write_text(json.dumps(receipt), encoding="utf-8")
                self.assertFalse(receipt_passes(self.unit, str(self.checkout), ["true"]))

    def test_forget_receipt_removes_it_and_tolerates_none(self):
        self.record_green()
        forget_receipt(self.unit)
        self.assertFalse(receipt_path(self.unit).exists())
        forget_receipt(self.unit)

    def test_write_receipt_removes_old_receipt_before_running_and_leaves_a_red_one(self):
        self.record_green()
        self.assertTrue(receipt_path(self.unit).is_file())
        gone = "test ! -e {0}".format(shlex.quote(str(receipt_path(self.unit))))
        data = write_receipt(self.unit, str(self.checkout), [gone, "false"], 5)
        self.assertEqual(data["red"], 1)
        receipt = json.loads(receipt_path(self.unit).read_text())
        self.assertEqual(receipt["red"], 1)
        self.assertEqual(receipt["commands"], [gone, "false"])
        self.assertFalse(receipt_passes(self.unit, str(self.checkout), [gone, "false"]))


class CellReceiptTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.state_dir = self.root / "sbx-state"
        self.state_dir.mkdir()
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        fake_sbx = Path(__file__).resolve().parent / "fake_sbx.py"
        wrapper = self.bin_dir / "sbx"
        wrapper.write_text('#!/bin/sh\nexec "{0}" "{1}" "$@"\n'.format(sys.executable, fake_sbx), encoding="utf-8")
        wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
        git_env = {
            "PATH": "{0}{1}{2}".format(self.bin_dir, os.pathsep, os.environ.get("PATH", "")),
            "FAKE_SBX_STATE": str(self.state_dir),
            "HOME": str(self.root / "home"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }
        (self.root / "home").mkdir()
        environment = patch.dict(os.environ, git_env)
        environment.start()
        self.addCleanup(environment.stop)

        self.checkout = self.root / "checkout"
        self.checkout.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Unit Test")
        self.git("config", "user.email", "unit@example.invalid")
        (self.checkout / "tracked.txt").write_text("base\n")
        self.unit = self.root / "unit"
        self.unit.mkdir()
        self.declare({"cell": {"version": 1, "key": []}})

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.checkout)] + list(args),
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ).stdout.strip()

    def declare(self, data):
        (self.checkout / "bkf.json").write_text(json.dumps(data), encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "declare")
        base = self.git("rev-parse", "HEAD^{tree}")
        write_base(self.unit, base)
        self.register_template(base)

    def register_template(self, base):
        config = cell_config(str(self.checkout), base)
        repository, tag = template_tag(str(self.checkout), base, config, "codex").split(":", 1)
        entries = [{"repository": "docker.io/library/" + repository, "tag": tag}]
        (self.state_dir / "templates.json").write_text(json.dumps(entries), encoding="utf-8")

    def calls(self):
        path = self.state_dir / "calls.jsonl"
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def cells_left(self):
        meta = self.state_dir / "meta"
        return sorted(path.name for path in meta.glob("*.json")) if meta.is_dir() else []

    def test_gate_runs_in_the_cell_and_not_on_the_host(self):
        command = "echo made > cell-marker.txt"
        data = write_receipt(self.unit, str(self.checkout), [command], 30)
        self.assertEqual(data["red"], 0)
        self.assertFalse((self.checkout / "cell-marker.txt").exists())
        self.assertTrue(any(command in argv for argv in self.calls() if argv[:1] == ["exec"]))
        self.assertTrue(receipt_passes(self.unit, str(self.checkout), [command]))
        receipt = json.loads(receipt_path(self.unit).read_text(encoding="utf-8"))
        self.assertEqual(receipt["tree"], snapshot_tree(str(self.checkout)))
        self.assertTrue((self.unit / "receipt" / "gate" / "gate.md").is_file())
        self.assertTrue((self.unit / "receipt" / "gate" / "gate.json").is_file())
        self.assertEqual(self.cells_left(), [])

    def test_red_command_in_the_cell_makes_the_receipt_red(self):
        data = write_receipt(self.unit, str(self.checkout), ["false"], 30)
        self.assertEqual(data["red"], 1)
        self.assertEqual(json.loads(receipt_path(self.unit).read_text(encoding="utf-8"))["red"], 1)
        self.assertFalse(receipt_passes(self.unit, str(self.checkout), ["false"]))
        self.assertEqual(self.cells_left(), [])

    def test_cell_holds_the_uncommitted_edits(self):
        (self.checkout / "tracked.txt").write_text("edited\n")
        data = run_unit_gate(self.unit, str(self.checkout), 30, str(self.root / "out"),
                             ["grep -qx edited tracked.txt"])
        self.assertEqual(data["red"], 0)
        self.assertEqual(self.cells_left(), [])

    def test_gate_md_names_the_cell_and_template(self):
        write_receipt(self.unit, str(self.checkout), ["true"], 30)
        text = receipt_gate_file(self.unit).read_text(encoding="utf-8")
        self.assertIn("cell bkf-gate-", text)
        self.assertIn("from template bkf-cell-checkout-codex:", text)
        self.assertIn("Result: all green (1 commands).", text)

    def test_timed_out_command_in_the_cell_is_marked_timed_out(self):
        data = run_unit_gate(self.unit, str(self.checkout), 1, str(self.root / "out"), ["sleep 30"])
        self.assertEqual(data["red"], 1)
        self.assertEqual(data["commands"][0]["exit_code"], 124)
        self.assertTrue(data["commands"][0]["timed_out"])

    def test_prepare_failure_raises_run_error_with_the_log(self):
        self.declare({"cell": {"version": 1, "key": []}, "worktree": {"prepare": ["false"]}})
        with self.assertRaises(RunError) as raised:
            run_unit_gate(self.unit, str(self.checkout), 30, str(self.root / "out"), ["true"])
        self.assertIn("worktree.prepare command 1 failed", str(raised.exception))
        self.assertIn("prepare-1.log", str(raised.exception))
        self.assertEqual(self.cells_left(), [])


if __name__ == "__main__":
    unittest.main()
