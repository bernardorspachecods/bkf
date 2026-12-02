import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from harness.engine.checkout import _declared, commit_all, create_tree, main_repo, prepare_tree, remove_tree, uncommitted
from harness.engine.run import RunError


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

    def declare(self, section):
        (self.repo / "bkf.json").write_text(json.dumps({"worktree": section}), encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "declare")

    def declare_as(self, name, section):
        (self.repo / name).write_text(json.dumps({"worktree": section}), encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "declare " + name)

    def test_only_the_old_name_at_head_is_read_strict_and_not(self):
        self.declare_as(".plan-run.json", {"prepare": ["echo built"], "launch": True})
        self.assertEqual(_declared(self.repo, strict=True), (".plan-run.json", [], ["echo built"], True))
        self.assertEqual(_declared(self.repo), (".plan-run.json", [], ["echo built"], True))

    def test_bkf_json_wins_when_both_are_at_head(self):
        self.declare_as(".plan-run.json", {"prepare": ["echo old"]})
        self.declare_as("bkf.json", {"prepare": ["echo new"]})
        self.assertEqual(_declared(self.repo, strict=True), ("bkf.json", [], ["echo new"], False))
        self.assertEqual(_declared(self.repo), ("bkf.json", [], ["echo new"], False))

    def test_bkf_json_alone_is_read(self):
        self.declare_as("bkf.json", {"prepare": ["echo new"]})
        self.assertEqual(_declared(self.repo, strict=True), ("bkf.json", [], ["echo new"], False))

    def test_an_uncommitted_declaration_is_not_read(self):
        (self.repo / "bkf.json").write_text(json.dumps({"worktree": {"prepare": ["echo x"]}}), encoding="utf-8")
        self.assertEqual(_declared(self.repo), (None, [], [], False))
        self.assertEqual(_declared(self.repo, strict=True), (None, [], [], False))

    def test_a_bad_declaration_names_the_file_read(self):
        self.declare_as("bkf.json", {"prepare": ["echo built"], "launch": "yes"})
        with self.assertRaises(RunError) as error:
            _declared(self.repo, strict=True)
        self.assertEqual(str(error.exception), "bkf.json: worktree.launch must be true or false")
        self.declare_as(".plan-run.json", {"copy": "secret.env"})
        self.git_rm("bkf.json")
        with self.assertRaises(RunError) as error:
            _declared(self.repo)
        self.assertEqual(str(error.exception), ".plan-run.json: worktree.copy and worktree.prepare must be lists of strings")

    def test_a_folder_that_is_not_a_repository_reads_nothing_unless_strict(self):
        plain = self.root / "plain"
        plain.mkdir()
        self.assertEqual(_declared(plain), (None, [], [], False))
        with self.assertRaises(RunError):
            _declared(plain, strict=True)

    def git_rm(self, name):
        git(self.repo, "rm", "-q", name)
        git(self.repo, "commit", "-qm", "remove " + name)

    def test_main_repo_is_the_main_checkout_even_inside_a_worktree(self):
        tree = create_tree(self.run_path, self.repo, "plan/x")
        here = os.getcwd()
        try:
            os.chdir(tree)
            self.assertEqual(Path(main_repo()).resolve(), self.repo.resolve())
            os.chdir(self.repo)
            self.assertEqual(Path(main_repo()).resolve(), self.repo.resolve())
        finally:
            os.chdir(here)

    def test_uncommitted_lists_changed_and_untracked_files_but_not_ignored_ones(self):
        self.assertEqual(uncommitted(self.repo), [])
        (self.repo / "a.txt").write_text("changed\n", encoding="utf-8")
        (self.repo / "new.txt").write_text("x\n", encoding="utf-8")
        (self.repo / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
        (self.repo / "ignored.txt").write_text("x\n", encoding="utf-8")
        listed = " ".join(uncommitted(self.repo))
        self.assertIn("a.txt", listed)
        self.assertIn("new.txt", listed)
        self.assertNotIn("ignored.txt", listed)

    def test_a_tree_on_a_branch_is_created_and_removed_with_its_branch(self):
        tree = create_tree(self.run_path, self.repo, "plan/x")
        self.assertEqual(git(tree, "branch", "--show-current").strip(), "plan/x")
        self.assertEqual((self.run_path / "branch").read_text(), "plan/x\n")
        self.assertEqual(remove_tree(self.run_path, self.repo), "plan/x")
        self.assertFalse(tree.exists())
        self.assertIn("plan/x", git(self.repo, "branch", "--list", "--format=%(refname:short)"))
        create_tree(self.run_path, self.repo, "plan/y")
        remove_tree(self.run_path, self.repo, delete_branch=True)
        self.assertNotIn("plan/y", git(self.repo, "branch", "--list", "--format=%(refname:short)"))

    def test_a_detached_tree_is_cut_at_the_commit_given(self):
        head = git(self.repo, "rev-parse", "HEAD").strip()
        tree = create_tree(self.run_path, self.repo, commit=head)
        self.assertEqual(git(tree, "rev-parse", "HEAD").strip(), head)
        self.assertEqual(git(tree, "branch", "--show-current").strip(), "")
        self.assertFalse((self.run_path / "branch").exists())

    def test_a_branch_that_exists_is_refused(self):
        git(self.repo, "branch", "plan/x")
        with self.assertRaises(RunError) as error:
            create_tree(self.run_path, self.repo, "plan/x")
        self.assertIn("cannot create the worktree", str(error.exception))

    def test_removing_a_run_without_a_tree_does_nothing(self):
        self.assertEqual(remove_tree(self.run_path, self.repo, delete_branch=True), "")

    def test_prepare_copies_what_exists_runs_the_commands_and_reports_both(self):
        (self.repo / "secret.env").write_text("S=1\n", encoding="utf-8")
        (self.repo / "data").mkdir()
        (self.repo / "data" / "f.txt").write_text("d\n", encoding="utf-8")
        self.declare({"copy": ["secret.env", "data", "gone.env"], "prepare": ["echo built > built.txt"]})
        tree = create_tree(self.run_path, self.repo, "plan/p")
        notes = prepare_tree(self.run_path, self.repo, tree, 30)
        self.assertEqual((tree / "secret.env").read_text(), "S=1\n")
        self.assertEqual((tree / "data" / "f.txt").read_text(), "d\n")
        self.assertEqual((tree / "built.txt").read_text(), "built\n")
        self.assertEqual(notes, [
            "worktree.copy: secret.env", "worktree.copy: data",
            "worktree.copy: gone.env does not exist in the checkout, skipped",
            "worktree.prepare: 1 command(s) passed"])

    def test_prepare_with_nothing_declared_does_nothing(self):
        tree = create_tree(self.run_path, self.repo, "plan/p")
        self.assertEqual(prepare_tree(self.run_path, self.repo, tree, 30), [])

    def test_launch_runs_only_prepare_and_copies_nothing(self):
        (self.repo / "secret.env").write_text("from checkout\n", encoding="utf-8")
        self.declare({"copy": ["secret.env", "../x"], "prepare": ["echo built > built.txt"], "launch": True})
        tree = create_tree(self.run_path, self.repo, "plan/l")
        (tree / "secret.env").write_text("changed in the tree\n", encoding="utf-8")
        notes = prepare_tree(self.run_path, self.repo, tree, 30, launch=True)
        self.assertEqual(notes, ["worktree.prepare: 1 command(s) passed"])
        self.assertEqual((tree / "secret.env").read_text(), "changed in the tree\n")
        self.assertEqual((tree / "built.txt").read_text(), "built\n")

    def test_launch_does_nothing_unless_the_repository_declares_it_with_commands(self):
        tree = create_tree(self.run_path, self.repo, "plan/l")
        self.assertEqual(prepare_tree(self.run_path, self.repo, tree, 30, launch=True), [])
        self.declare({"prepare": ["echo built > built.txt"], "launch": False})
        self.assertEqual(prepare_tree(self.run_path, self.repo, tree, 30, launch=True), [])
        self.assertFalse((tree / "built.txt").exists())

    def test_before_command_gets_each_command_of_a_launch_before_it_runs(self):
        self.declare({"prepare": ["echo one > one.txt", "echo two > two.txt"], "launch": True})
        tree = create_tree(self.run_path, self.repo, "plan/l")
        seen = []
        prepare_tree(self.run_path, self.repo, tree, 30, launch=True, before_command=seen.append)
        self.assertEqual(seen, ["echo one > one.txt", "echo two > two.txt"])

    def test_without_launch_a_true_launch_changes_nothing(self):
        (self.repo / "secret.env").write_text("from checkout\n", encoding="utf-8")
        self.declare({"copy": ["secret.env"], "prepare": ["echo built > built.txt"], "launch": True})
        tree = create_tree(self.run_path, self.repo, "plan/l")
        (tree / "secret.env").write_text("changed in the tree\n", encoding="utf-8")
        notes = prepare_tree(self.run_path, self.repo, tree, 30)
        self.assertEqual((tree / "secret.env").read_text(), "from checkout\n")
        self.assertEqual((tree / "built.txt").read_text(), "built\n")
        self.assertEqual(notes, ["worktree.copy: secret.env", "worktree.prepare: 1 command(s) passed"])

    def test_a_launch_that_is_not_a_boolean_is_refused_by_every_caller(self):
        for value in (1, 0, "true", None):
            with self.subTest(value=value):
                self.declare({"prepare": ["echo built"], "launch": value})
                tree = create_tree(self.run_path, self.repo, "plan/v")
                with self.assertRaises(RunError) as error:
                    prepare_tree(self.run_path, self.repo, tree, 30)
                self.assertIn("worktree.launch must be true or false", str(error.exception))
                with self.assertRaises(RunError):
                    prepare_tree(self.run_path, self.repo, tree, 30, launch=True)
                remove_tree(self.run_path, self.repo, delete_branch=True)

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
                tree = create_tree(self.run_path, self.repo, "plan/q")
                with self.assertRaises(RunError):
                    prepare_tree(self.run_path, self.repo, tree, 30)
                remove_tree(self.run_path, self.repo, delete_branch=True)

    def test_a_failing_prepare_command_raises_and_keeps_its_log(self):
        self.declare({"prepare": ["echo before", "exit 4"]})
        tree = create_tree(self.run_path, self.repo, "plan/p")
        with self.assertRaises(RunError) as error:
            prepare_tree(self.run_path, self.repo, tree, 30)
        self.assertIn("preparing the worktree failed", str(error.exception))
        self.assertTrue((self.run_path / "prepare" / "gate.md").is_file())

    def test_a_malformed_declaration_is_refused(self):
        self.declare({"copy": "secret.env"})
        tree = create_tree(self.run_path, self.repo, "plan/p")
        with self.assertRaises(RunError):
            prepare_tree(self.run_path, self.repo, tree, 30)

    def test_commit_all_commits_changes_once_and_does_nothing_when_there_are_none(self):
        tree = create_tree(self.run_path, self.repo, "plan/c")
        self.assertFalse(commit_all(tree, "nothing"))
        (tree / "b.txt").write_text("b\n", encoding="utf-8")
        self.assertTrue(commit_all(tree, "plan c: unit"))
        self.assertFalse(commit_all(tree, "again"))
        self.assertEqual(git(tree, "log", "-1", "--format=%s").strip(), "plan c: unit")
        self.assertEqual(git(self.repo, "log", "-1", "--format=%s").strip(), "init")


if __name__ == "__main__":
    unittest.main()
