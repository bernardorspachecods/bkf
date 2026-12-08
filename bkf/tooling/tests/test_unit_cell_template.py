import json
import os
import pathlib
import stat
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

import unit_cell as cell
import unit_cell_template as template
from unit_diffbase import snapshot_tree
from unit_errors import RunError


class CellTemplateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp.name)
        self.state_dir = self.root / "sbx-state"
        self.state_dir.mkdir()
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        fake_sbx = pathlib.Path(__file__).resolve().parent / "fake_sbx.py"
        sbx_wrapper = self.bin_dir / "sbx"
        sbx_wrapper.write_text(
            f"#!/bin/sh\nexec python3 {fake_sbx} \"$@\"\n",
            encoding="utf-8",
        )
        sbx_wrapper.chmod(sbx_wrapper.stat().st_mode | stat.S_IXUSR)

        self.home = self.root / "home"
        self.home.mkdir()
        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "PATH": f"{self.bin_dir}:{os.environ.get('PATH', '')}",
                "FAKE_SBX_STATE": str(self.state_dir),
                "HOME": str(self.home),
            },
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.addCleanup(self.temp.cleanup)

        self.repo = self.root / "repo"
        self.repo.mkdir()
        self._git(self.repo, "init", "-q")
        (self.repo / "hello.txt").write_text("hello\n", encoding="utf-8")
        self._commit(self.repo, "init")

    def _git(self, repo, *args):
        result = subprocess.run(
            ["git", "-C", str(repo)] + list(args),
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        return result.stdout.strip()

    def _commit(self, repo, message):
        self._git(repo, "add", "-A")
        self._git(
            repo,
            "-c",
            "user.name=Init",
            "-c",
            "user.email=init@example.com",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            message,
        )

    def _declare(self, data, commit=True):
        (self.repo / "bkf.json").write_text(json.dumps(data), encoding="utf-8")
        if commit:
            self._commit(self.repo, "declare")

    def _calls(self):
        calls_file = self.state_dir / "calls.jsonl"
        if not calls_file.is_file():
            return []
        return [
            json.loads(line)
            for line in calls_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def _saves(self):
        return sum(1 for argv in self._calls() if argv[0] == "template" and "save" in argv)

    def _templates(self):
        path = self.state_dir / "templates.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []

    def _cells_left(self):
        meta_dir = self.state_dir / "meta"
        return sorted(path.name for path in meta_dir.glob("*.json")) if meta_dir.is_dir() else []

    def _head_tree(self):
        return self._git(self.repo, "rev-parse", "HEAD^{tree}")

    def test_tag_format_and_slug_of_linked_worktree(self):
        self._declare({"cell": {"version": 1, "key": ["bkf.json"]}})
        tree = self._head_tree()
        config = cell.cell_config(str(self.repo), tree)
        tag = template.template_tag(str(self.repo), tree, config, "codex")
        self.assertRegex(tag, r"^bkf-cell-repo-codex:[0-9a-f]{12}$")

        linked = self.root / "linked"
        self._git(self.repo, "worktree", "add", "-q", "--detach", str(linked))
        self.assertEqual(template.template_tag(str(linked), tree, config, "codex"), tag)

    def test_slug_lowercases_and_replaces_other_characters(self):
        other = self.root / "My_Repo.x"
        other.mkdir()
        self._git(other, "init", "-q")
        (other / "f.txt").write_text("x\n", encoding="utf-8")
        self._git(other, "add", "-A")
        self._git(other, "-c", "user.name=I", "-c", "user.email=i@example.com", "commit", "-q", "-m", "i")
        tree = self._git(other, "rev-parse", "HEAD^{tree}")
        tag = template.template_tag(str(other), tree, {"key": []}, "claude")
        self.assertRegex(tag, r"^bkf-cell-my-repo-x-claude:[0-9a-f]{12}$")

    def test_tag_changes_with_config_kit_and_key_file_only(self):
        self._declare({"cell": {"version": 1, "key": ["lock.txt"]}}, commit=False)
        (self.repo / "lock.txt").write_text("v1\n", encoding="utf-8")
        self._commit(self.repo, "base")
        base_tree = self._head_tree()
        config = cell.cell_config(str(self.repo), base_tree)
        base = template.template_tag(str(self.repo), base_tree, config, "codex")

        other_config = dict(config, cpus=config["cpus"] + 1)
        self.assertNotEqual(template.template_tag(str(self.repo), base_tree, other_config, "codex"), base)
        self.assertNotEqual(template.template_tag(str(self.repo), base_tree, config, "claude"), base)

        (self.repo / "other.txt").write_text("unrelated\n", encoding="utf-8")
        self._commit(self.repo, "change other")
        self.assertEqual(template.template_tag(str(self.repo), self._head_tree(), config, "codex"), base)

        (self.repo / "lock.txt").write_text("v2\n", encoding="utf-8")
        self.assertEqual(template.template_tag(str(self.repo), base_tree, config, "codex"), base)
        self._commit(self.repo, "change key")
        self.assertNotEqual(template.template_tag(str(self.repo), self._head_tree(), config, "codex"), base)

    def test_key_file_missing_has_its_own_tag(self):
        config = {"cpus": 2, "memory": "2g", "setup": [], "key": ["absent.txt"], "agents": ["codex"]}
        tree = self._head_tree()
        missing = template.template_tag(str(self.repo), tree, config, "codex")
        (self.repo / "absent.txt").write_text("", encoding="utf-8")
        self._commit(self.repo, "add empty")
        self.assertNotEqual(template.template_tag(str(self.repo), self._head_tree(), config, "codex"), missing)

    def test_missing_template_is_built_in_order_and_cleaned(self):
        self._declare({"cell": {"version": 1, "setup": ["pwd", "test -f hello.txt && echo pushed-ok", "echo two"]}})
        tree = self._head_tree()
        config = cell.cell_config(str(self.repo), tree)
        log_dir = self.root / "logs" / "build"

        tag = template.ensure_template(str(self.repo), tree, config, "codex", str(log_dir))

        self.assertEqual(tag, template.template_tag(str(self.repo), tree, config, "codex"))
        self.assertTrue(template.template_exists(tag))
        self.assertEqual(len(self._templates()), 1)
        self.assertIn("pushed-ok", (log_dir / "setup-2.log").read_text(encoding="utf-8"))
        self.assertIn("/work", (log_dir / "setup-1.log").read_text(encoding="utf-8"))
        self.assertTrue((log_dir / "setup-3.log").is_file())
        self.assertTrue((log_dir / "setup-clean.log").is_file())

        calls = self._calls()
        names = [argv[0] for argv in calls]
        stop_index = names.index("stop")
        save_index = next(i for i, argv in enumerate(calls) if "save" in argv)
        self.assertLess(stop_index, save_index)
        self.assertIn("save", calls[save_index])
        clean_index = next(i for i, argv in enumerate(calls) if any("rm -rf" in part for part in argv))
        self.assertLess(clean_index, stop_index)
        create = next(argv for argv in calls if argv[0] == "create")
        self.assertNotIn("-t", create)
        self.assertIn("bkf-build-", create[create.index("--name") + 1])
        self.assertEqual(self._cells_left(), [])

    def test_present_template_is_not_rebuilt(self):
        self._declare({"cell": {"version": 1, "setup": ["echo once"]}})
        tree = self._head_tree()
        config = cell.cell_config(str(self.repo), tree)
        template.ensure_template(str(self.repo), tree, config, "codex", str(self.root / "logs1"))
        creates = sum(1 for argv in self._calls() if argv[0] == "create")
        saves = self._saves()

        tag = template.ensure_template(str(self.repo), tree, config, "codex", str(self.root / "logs2"))

        self.assertTrue(template.template_exists(tag))
        self.assertEqual(sum(1 for argv in self._calls() if argv[0] == "create"), creates)
        self.assertEqual(self._saves(), saves)
        self.assertFalse((self.root / "logs2" / "setup-1.log").exists())

    def test_failing_setup_raises_names_log_and_leaves_no_cell(self):
        self._declare({"cell": {"version": 1, "setup": ["echo ok", "echo broken && exit 3"]}})
        tree = self._head_tree()
        config = cell.cell_config(str(self.repo), tree)
        log_dir = self.root / "logs" / "fail"

        with self.assertRaises(RunError) as raised:
            template.ensure_template(str(self.repo), tree, config, "codex", str(log_dir))

        message = str(raised.exception)
        self.assertIn("echo broken && exit 3", message)
        self.assertIn(str(log_dir / "setup-2.log"), message)
        self.assertEqual(self._cells_left(), [])
        self.assertEqual(self._templates(), [])
        self.assertEqual(self._saves(), 0)

    def test_concurrent_callers_build_once(self):
        self._declare({"cell": {"version": 1, "setup": ["sleep 1"]}})
        tree = self._head_tree()
        config = cell.cell_config(str(self.repo), tree)
        results = []
        errors = []

        def worker(index):
            try:
                results.append(
                    template.ensure_template(str(self.repo), tree, config, "codex", str(self.root / f"t{index}"))
                )
            except BaseException as error:  # noqa: BLE001 - reported below
                errors.append(error)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0], results[1])
        self.assertEqual(self._saves(), 1)
        self.assertEqual(len(self._templates()), 1)

    def test_open_cell_prepares_from_base_tree_and_never_copies(self):
        self._declare(
            {
                "cell": {"version": 1},
                "worktree": {"copy": ["secret.env"], "prepare": ["echo prepared > prepared.txt"]},
            }
        )
        base_tree = self._head_tree()
        (self.repo / "bkf.json").write_text(
            json.dumps({"cell": {"version": 1}, "worktree": {"prepare": ["exit 1"]}}),
            encoding="utf-8",
        )
        (self.repo / "hello.txt").write_text("edited\n", encoding="utf-8")
        tree = snapshot_tree(str(self.repo))
        (self.repo / "secret.env").write_text("TOKEN=1\n", encoding="utf-8")
        log_dir = self.root / "logs" / "open"

        with template.open_cell(str(self.repo), tree, base_tree, str(log_dir)) as (c, tag):
            self.assertEqual(tag, template.template_tag(str(self.repo), base_tree, cell.cell_config(str(self.repo), base_tree), "codex"))
            self.assertIn(f"{c.name}.json", self._cells_left())
            meta = json.loads((self.state_dir / "meta" / f"{c.name}.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["template"], tag)
            self.assertEqual(meta["kit"], "codex")
            work = self.state_dir / "cells" / c.name / "home" / "agent" / "work"
            self.assertEqual((work / "hello.txt").read_text(encoding="utf-8"), "edited\n")
            self.assertEqual((work / "prepared.txt").read_text(encoding="utf-8"), "prepared\n")
            self.assertFalse((work / "secret.env").exists())
            self.assertTrue((log_dir / "prepare-1.log").is_file())

        self.assertEqual(self._cells_left(), [])
        self.assertFalse(any(argv[0] == "cp" and "secret.env" in " ".join(argv) for argv in self._calls()))

    def test_open_cell_kit_selection_and_refusal(self):
        self._declare({"cell": {"version": 1, "agents": ["claude", "codex"]}})
        base_tree = self._head_tree()
        tree = snapshot_tree(str(self.repo))
        with template.open_cell(str(self.repo), tree, base_tree, str(self.root / "l1")) as (c, tag):
            meta = json.loads((self.state_dir / "meta" / f"{c.name}.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["kit"], "claude")
            self.assertTrue(tag.startswith("bkf-cell-repo-claude:"))
        with self.assertRaises(RunError):
            with template.open_cell(str(self.repo), tree, base_tree, str(self.root / "l2"), kit="shell"):
                pass
        self.assertEqual(self._cells_left(), [])

    def test_open_cell_removes_cell_on_block_exception(self):
        self._declare({"cell": {"version": 1}})
        base_tree = self._head_tree()
        tree = snapshot_tree(str(self.repo))
        with self.assertRaises(ValueError):
            with template.open_cell(str(self.repo), tree, base_tree, str(self.root / "l3")):
                raise ValueError("boom")
        self.assertEqual(self._cells_left(), [])

    def test_open_cell_prepare_failure_removes_cell_and_names_log(self):
        self._declare({"cell": {"version": 1}, "worktree": {"prepare": ["echo fine", "exit 2"]}})
        base_tree = self._head_tree()
        tree = snapshot_tree(str(self.repo))
        log_dir = self.root / "l4"
        with self.assertRaises(RunError) as raised:
            with template.open_cell(str(self.repo), tree, base_tree, str(log_dir)):
                pass
        self.assertIn(str(log_dir / "prepare-2.log"), str(raised.exception))
        self.assertEqual(self._cells_left(), [])

    def test_open_cell_rejects_bad_prepare_and_missing_cell(self):
        self._declare({"cell": {"version": 1}, "worktree": {"prepare": "echo"}})
        base_tree = self._head_tree()
        tree = snapshot_tree(str(self.repo))
        with self.assertRaises(RunError):
            with template.open_cell(str(self.repo), tree, base_tree, str(self.root / "l5")):
                pass
        self.assertEqual(self._cells_left(), [])

        self._declare({"worktree": {"prepare": []}})
        with self.assertRaises(RunError):
            with template.open_cell(str(self.repo), tree, self._head_tree(), str(self.root / "l6")):
                pass


if __name__ == "__main__":
    unittest.main()
