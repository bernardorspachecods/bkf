import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import prepare_record
from unit_checkout import _declared, add_worktree, prepare_tree, remove_worktree
from unit_errors import RunError


def git(directory, *args):
    return subprocess.run(["git", "-C", str(directory)] + list(args), stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True, check=True).stdout


class CheckoutTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        git(self.repo, "config", "user.email", "t@t")
        git(self.repo, "config", "user.name", "t")
        (self.repo / "a.txt").write_text("a\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "init")
        self.run_path = self.root / "run"
        self.run_path.mkdir()
        state = patch.dict(os.environ, {"BKF_STATE_DIR": str(self.root / "state")})
        state.start()
        self.addCleanup(state.stop)

    def declare(self, section):
        (self.repo / "bkf.json").write_text(json.dumps({"worktree": section}), encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "declare")

    def declare_as(self, name, section):
        (self.repo / name).write_text(json.dumps({"worktree": section}), encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "declare " + name)

    def test_only_the_old_name_at_head_is_treated_as_undeclared(self):
        self.declare_as(".plan-run.json", {"prepare": ["echo built"], "launch": True})
        self.assertEqual(_declared(self.repo, strict=True), (None, [], [], False, []))
        self.assertEqual(_declared(self.repo), (None, [], [], False, []))

    def test_bkf_json_wins_when_both_are_at_head(self):
        self.declare_as(".plan-run.json", {"prepare": ["echo old"]})
        self.declare_as("bkf.json", {"prepare": ["echo new"]})
        self.assertEqual(_declared(self.repo, strict=True), ("bkf.json", [], ["echo new"], True, []))
        self.assertEqual(_declared(self.repo), ("bkf.json", [], ["echo new"], True, []))

    def test_bkf_json_alone_is_read(self):
        self.declare_as("bkf.json", {"prepare": ["echo new"]})
        self.assertEqual(_declared(self.repo, strict=True), ("bkf.json", [], ["echo new"], True, []))

    def test_an_uncommitted_declaration_is_not_read(self):
        (self.repo / "bkf.json").write_text(json.dumps({"worktree": {"prepare": ["echo x"]}}), encoding="utf-8")
        self.assertEqual(_declared(self.repo), (None, [], [], False, []))
        self.assertEqual(_declared(self.repo, strict=True), (None, [], [], False, []))

    def test_a_bad_declaration_names_the_file_read(self):
        self.declare_as("bkf.json", {"prepare": ["echo built"], "launch": "yes"})
        with self.assertRaises(RunError) as error:
            _declared(self.repo, strict=True)
        self.assertEqual(str(error.exception), "bkf.json: worktree.launch must be true or false")

    def test_an_off_worktree_section_gives_the_defaults_of_an_absent_one(self):
        self.declare_as("bkf.json", {"off": "nothing to copy here"})
        self.assertEqual(_declared(self.repo, strict=True), ("bkf.json", [], [], True, []))

    def test_a_malformed_off_worktree_section_names_the_file_and_the_rule(self):
        for section in ({"off": ""}, {"off": "no", "copy": []}):
            with self.subTest(section=section):
                self.declare_as("bkf.json", section)
                with self.assertRaises(RunError) as error:
                    _declared(self.repo, strict=True)
                self.assertEqual(
                    str(error.exception),
                    'bkf.json: worktree must be {"off": "<reason>"} with a non-empty reason',
                )

    def test_a_folder_that_is_not_a_repository_reads_nothing_unless_strict(self):
        plain = self.root / "plain"
        plain.mkdir()
        self.assertEqual(_declared(plain), (None, [], [], False, []))
        with self.assertRaises(RunError):
            _declared(plain, strict=True)

    def git_rm(self, name):
        git(self.repo, "rm", "-q", name)
        git(self.repo, "commit", "-qm", "remove " + name)

    def _add_tree(self):
        tree = self.run_path / "tree"
        add_worktree(self.repo, tree)
        return tree

    def test_prepare_copies_what_exists_runs_the_commands_and_reports_both(self):
        (self.repo / "secret.env").write_text("S=1\n", encoding="utf-8")
        (self.repo / "data").mkdir()
        (self.repo / "data" / "f.txt").write_text("d\n", encoding="utf-8")
        self.declare({"copy": ["secret.env", "data", "gone.env"], "prepare": ["echo built > built.txt"]})
        tree = self._add_tree()
        notes = prepare_tree(self.run_path, self.repo, tree, 30)
        self.assertEqual((tree / "secret.env").read_text(), "S=1\n")
        self.assertEqual((tree / "data" / "f.txt").read_text(), "d\n")
        self.assertEqual((tree / "built.txt").read_text(), "built\n")
        self.assertEqual(notes, [
            "worktree.copy: secret.env", "worktree.copy: data",
            "worktree.copy: gone.env does not exist in the checkout, skipped",
            "worktree.prepare: 1 command(s) passed"])

    def test_prepare_with_nothing_declared_does_nothing(self):
        tree = self._add_tree()
        self.assertEqual(prepare_tree(self.run_path, self.repo, tree, 30), [])

    def test_launch_runs_only_prepare_and_copies_nothing(self):
        (self.repo / "secret.env").write_text("from checkout\n", encoding="utf-8")
        self.declare({"copy": ["secret.env", "../x"], "prepare": ["echo built > built.txt"], "launch": True})
        tree = self._add_tree()
        (tree / "secret.env").write_text("changed in the tree\n", encoding="utf-8")
        notes = prepare_tree(self.run_path, self.repo, tree, 30, launch=True)
        self.assertEqual(notes, ["worktree.prepare: 1 command(s) passed"])
        self.assertEqual((tree / "secret.env").read_text(), "changed in the tree\n")
        self.assertEqual((tree / "built.txt").read_text(), "built\n")

    def test_launch_does_nothing_unless_the_repository_declares_it_with_commands(self):
        tree = self._add_tree()
        self.assertEqual(prepare_tree(self.run_path, self.repo, tree, 30, launch=True), [])
        self.declare({"prepare": ["echo built > built.txt"], "launch": False})
        self.assertEqual(prepare_tree(self.run_path, self.repo, tree, 30, launch=True), [])
        self.assertFalse((tree / "built.txt").exists())

    def test_launch_announces_the_copy_line_and_a_unit_worktree_never_does(self):
        self.declare({"copy": ["secret.env", "data"], "prepare": ["echo built > built.txt"]})
        tree = self._add_tree()
        announced = []
        notes = prepare_tree(self.run_path, self.repo, tree, 30, launch=True, announce=announced.append)
        self.assertEqual(announced, [
            "worktree.copy is applied only by bkf unit worktree, so this folder did not get: secret.env, data"])
        self.assertEqual(notes, ["worktree.prepare: 1 command(s) passed"])
        self.assertFalse((tree / "secret.env").exists())
        unit_tree = self.run_path / "unit-tree"
        add_worktree(self.repo, unit_tree)
        notes = prepare_tree(self.run_path, self.repo, unit_tree, 30, announce=announced.append)
        self.assertEqual(len(announced), 1)
        self.assertEqual(notes, [
            "worktree.copy: secret.env does not exist in the checkout, skipped",
            "worktree.copy: data does not exist in the checkout, skipped",
            "worktree.prepare: 1 command(s) passed"])

    def test_launch_with_copy_only_announces_the_line_and_runs_nothing(self):
        self.declare({"copy": ["secret.env"]})
        tree = self._add_tree()
        announced = []
        self.assertEqual(prepare_tree(self.run_path, self.repo, tree, 30, launch=True, announce=announced.append), [])
        self.assertEqual(len(announced), 1)
        self.assertIn("did not get: secret.env", announced[0])

    def test_before_command_gets_each_command_of_a_launch_before_it_runs(self):
        self.declare({"prepare": ["echo one > one.txt", "echo two > two.txt"], "launch": True})
        tree = self._add_tree()
        seen = []
        prepare_tree(self.run_path, self.repo, tree, 30, launch=True, before_command=seen.append)
        self.assertEqual(seen, ["echo one > one.txt", "echo two > two.txt"])

    def test_without_launch_a_true_launch_changes_nothing(self):
        (self.repo / "secret.env").write_text("from checkout\n", encoding="utf-8")
        self.declare({"copy": ["secret.env"], "prepare": ["echo built > built.txt"], "launch": True})
        tree = self._add_tree()
        (tree / "secret.env").write_text("changed in the tree\n", encoding="utf-8")
        notes = prepare_tree(self.run_path, self.repo, tree, 30)
        self.assertEqual((tree / "secret.env").read_text(), "from checkout\n")
        self.assertEqual((tree / "built.txt").read_text(), "built\n")
        self.assertEqual(notes, ["worktree.copy: secret.env", "worktree.prepare: 1 command(s) passed"])

    def test_a_launch_that_is_not_a_boolean_is_refused_by_every_caller(self):
        for value in (1, 0, "true", None):
            with self.subTest(value=value):
                self.declare({"prepare": ["echo built"], "launch": value})
                tree = self._add_tree()
                with self.assertRaises(RunError) as error:
                    prepare_tree(self.run_path, self.repo, tree, 30)
                self.assertIn("worktree.launch must be true or false", str(error.exception))
                with self.assertRaises(RunError):
                    prepare_tree(self.run_path, self.repo, tree, 30, launch=True)
                remove_worktree(self.repo, tree)

    def test_a_folder_that_is_not_a_repository_declares_nothing_without_launch(self):
        plain = self.root / "plain"
        plain.mkdir()
        tree = self.root / "tree"
        tree.mkdir()
        self.assertEqual(prepare_tree(self.run_path, plain, tree, 30), [])
        with self.assertRaises(RunError):
            prepare_tree(self.run_path, plain, tree, 30, launch=True)

    def test_prepare_refuses_paths_outside_the_repository(self):
        for bad in ("../x", "/etc/passwd", "a/../../x"):
            with self.subTest(bad=bad):
                self.declare({"copy": [bad]})
                tree = self._add_tree()
                with self.assertRaises(RunError):
                    prepare_tree(self.run_path, self.repo, tree, 30)
                remove_worktree(self.repo, tree)

    def test_a_failing_prepare_command_raises_and_keeps_its_log(self):
        self.declare({"prepare": ["echo before", "exit 4"]})
        tree = self._add_tree()
        with self.assertRaises(RunError) as error:
            prepare_tree(self.run_path, self.repo, tree, 30)
        self.assertIn("preparing the worktree failed", str(error.exception))
        self.assertTrue((self.run_path / "prepare" / "gate.md").is_file())

    def test_a_malformed_declaration_is_refused(self):
        self.declare({"copy": "secret.env"})
        tree = self._add_tree()
        with self.assertRaises(RunError):
            prepare_tree(self.run_path, self.repo, tree, 30)

    def _lock(self, text="1\n"):
        (self.repo / "lock.txt").write_text(text, encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "lock")

    def test_inputs_without_prepare_commands_are_refused(self):
        self.declare({"inputs": ["lock.txt"], "copy": ["lock.txt"]})
        with self.assertRaises(RunError) as error:
            _declared(self.repo, strict=True)
        self.assertEqual(
            str(error.exception),
            "bkf.json: worktree.inputs needs worktree.prepare commands, which run again when an input changes",
        )

    def test_inputs_must_be_a_list_of_strings(self):
        self.declare({"prepare": ["echo built"], "inputs": "lock.txt"})
        with self.assertRaises(RunError) as error:
            _declared(self.repo, strict=True)
        self.assertEqual(str(error.exception), "bkf.json: worktree.inputs must be a list of strings")

    def test_prepare_records_the_fingerprint_of_the_inputs_and_finishes(self):
        self._lock()
        self.declare({"prepare": ["echo built > built.txt"], "inputs": ["lock.txt"]})
        tree = self._add_tree()
        prepare_tree(self.run_path, self.repo, tree, 30)
        record = prepare_record.read(tree)
        self.assertTrue(record.finished)
        self.assertEqual(record.files, {"lock.txt": hashlib.sha256(b"1\n").hexdigest()})

    def test_a_failed_preparation_leaves_the_record_not_finished(self):
        self._lock()
        self.declare({"prepare": ["echo one > one.txt", "exit 4"], "inputs": ["lock.txt"]})
        tree = self._add_tree()
        with self.assertRaises(RunError):
            prepare_tree(self.run_path, self.repo, tree, 30)
        self.assertFalse(prepare_record.read(tree).finished)

    def test_no_inputs_means_no_record_and_an_existing_one_is_removed(self):
        self.declare({"prepare": ["echo built > built.txt"]})
        tree = self._add_tree()
        prepare_tree(self.run_path, self.repo, tree, 30)
        self.assertIsNone(prepare_record.read(tree))
        prepare_record.write(tree, {"lock.txt": "x"}, finished=True)
        prepare_tree(self.run_path, self.repo, tree, 30)
        self.assertIsNone(prepare_record.read(tree))

    def test_a_launch_that_is_off_writes_no_record(self):
        self._lock()
        self.declare({"prepare": ["echo built > built.txt"], "inputs": ["lock.txt"], "launch": False})
        tree = self._add_tree()
        self.assertEqual(prepare_tree(self.run_path, self.repo, tree, 30, launch=True), [])
        self.assertIsNone(prepare_record.read(tree))

    def test_an_input_that_matches_no_file_is_named_and_nothing_is_recorded(self):
        self.declare({"prepare": ["echo built > built.txt"], "inputs": ["missing.lock"]})
        tree = self._add_tree()
        with self.assertRaises(RunError) as error:
            prepare_tree(self.run_path, self.repo, tree, 30)
        self.assertEqual(
            str(error.exception),
            "bkf.json: worktree.inputs names missing.lock, which holds no file: fix the path, "
            "or remove it if the preparation no longer reads it",
        )
        self.assertIsNone(prepare_record.read(tree))

    def test_two_trees_named_worktree_in_different_folders_get_different_records(self):
        self._lock()
        self.declare({"prepare": ["echo built > built.txt"], "inputs": ["lock.txt"]})
        trees = []
        for name in ("first", "second"):
            (self.root / name).mkdir()
            trees.append(self.root / name / "worktree")
            add_worktree(self.repo, trees[-1])
            prepare_tree(self.run_path, self.repo, trees[-1], 30)
        self.assertEqual(trees[0].name, trees[1].name)
        self.assertNotEqual(prepare_record.record_path(trees[0]), prepare_record.record_path(trees[1]))
        self.assertTrue(prepare_record.read(trees[0]).finished)
        self.assertTrue(prepare_record.read(trees[1]).finished)


if __name__ == "__main__":
    unittest.main()
