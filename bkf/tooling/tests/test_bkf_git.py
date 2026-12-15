from __future__ import annotations

import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bkf_git


GIT_IDENTITY = ["-c", "user.email=test@example.invalid", "-c", "user.name=test", "-c", "commit.gpgsign=false"]


class GitFixture(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git(self.repo, "init", "-q", "-b", "main")
        self.write(self.repo, "seed.txt", "seed")
        self.git(self.repo, "add", "seed.txt")
        self.git(self.repo, "commit", "-q", "-m", "seed")
        gh = patch.object(bkf_git, "_merged_heads", return_value=None)
        self.gh = gh.start()
        self.addCleanup(gh.stop)

    def git(self, cwd: Path, *arguments: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(cwd), *GIT_IDENTITY, *arguments], capture_output=True, text=True, check=True,
        )
        return result.stdout.strip()

    def write(self, cwd: Path, name: str, text: str) -> None:
        path = cwd / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")

    def branch_with_commit(self, branch: str, name: str) -> None:
        self.git(self.repo, "checkout", "-q", "-b", branch, "main")
        self.write(self.repo, name, branch)
        self.git(self.repo, "add", name)
        self.git(self.repo, "commit", "-q", "-m", f"work on {branch}")
        self.git(self.repo, "checkout", "-q", "main")

    def worktree(self, branch: str) -> Path:
        path = self.root / "worktrees" / branch
        self.git(self.repo, "worktree", "add", "-q", str(path), branch)
        return path

    def worktree_on_new_branch(self, branch: str) -> Path:
        path = self.root / "worktrees" / branch
        self.git(self.repo, "worktree", "add", "-q", "-b", branch, str(path), "main")
        return path

    def branches(self) -> set[str]:
        return set(self.git(self.repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").split())

    def run_main(self, function, *arguments: str, directory: Path | None = None) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = function(list(arguments), directory=directory or self.repo)
        return status, output.getvalue()


class PruneTests(GitFixture):
    def test_preview_lists_merged_branch_and_deletes_nothing(self) -> None:
        self.branch_with_commit("done", "done.txt")
        self.git(self.repo, "merge", "-q", "done")
        status, output = self.run_main(bkf_git.prune_main)
        self.assertEqual(status, 0)
        self.assertIn("branch done", output)
        self.assertIn("would delete", output)
        self.assertIn("done", self.branches())

    def test_write_deletes_clean_merged_worktree_and_branch(self) -> None:
        self.branch_with_commit("feature", "feature.txt")
        self.git(self.repo, "merge", "-q", "feature")
        path = self.worktree("feature")
        status, output = self.run_main(bkf_git.prune_main, "--write")
        self.assertEqual(status, 0, output)
        self.assertFalse(path.exists())
        self.assertNotIn("feature", self.branches())
        self.assertIn("main", self.branches())

    def test_fresh_session_branch_without_commits_is_kept(self) -> None:
        self.worktree_on_new_branch("task/fresh")
        status, output = self.run_main(bkf_git.prune_main, "--write")
        self.assertEqual(status, 0, output)
        self.assertIn("kept task/fresh: no commit of its own yet", output)
        self.assertIn("task/fresh", self.branches())
        self.assertTrue((self.root / "worktrees" / "task/fresh").exists())

    def test_unmerged_and_dirty_work_is_kept(self) -> None:
        self.branch_with_commit("unmerged", "u.txt")
        self.branch_with_commit("dirty", "d.txt")
        self.git(self.repo, "merge", "-q", "dirty")
        path = self.worktree("dirty")
        self.write(path, "uncommitted.txt", "x")
        status, output = self.run_main(bkf_git.prune_main, "--write")
        self.assertEqual(status, 0, output)
        self.assertIn("  unmerged", output.split("unknown merge status")[1])
        self.assertIn("kept dirty: uncommitted changes", output)
        self.assertTrue(path.exists())
        self.assertEqual(self.branches() & {"unmerged", "dirty"}, {"unmerged", "dirty"})

    def test_default_current_and_main_checkout_branches_are_never_deleted(self) -> None:
        self.branch_with_commit("here", "h.txt")
        self.git(self.repo, "merge", "-q", "here")
        self.git(self.repo, "checkout", "-q", "--detach")
        linked = self.worktree("here")
        status, output = self.run_main(bkf_git.prune_main, "--write", directory=linked)
        self.assertEqual(status, 0, output)
        self.assertIn("main", self.branches())
        self.assertIn("here", self.branches())
        self.assertIn("checked out in this worktree", output)
        self.assertTrue(linked.exists())

    def test_squash_merge_counts_only_when_gh_returns_the_tip(self) -> None:
        self.branch_with_commit("squashed", "s.txt")
        tip = self.git(self.repo, "rev-parse", "squashed")
        self.write(self.repo, "s.txt", "squashed")
        self.git(self.repo, "add", "s.txt")
        self.git(self.repo, "commit", "-q", "-m", "squash")
        self.gh.return_value = {"0" * 40}
        status, output = self.run_main(bkf_git.prune_main)
        self.assertIn("kept squashed: not merged into main", output)
        self.gh.return_value = {tip}
        status, output = self.run_main(bkf_git.prune_main, "--write")
        self.assertEqual(status, 0, output)
        self.assertNotIn("squashed", self.branches())

    def test_without_gh_the_branch_is_kept_and_listed_as_unknown(self) -> None:
        self.branch_with_commit("maybe", "m.txt")
        self.git(self.repo, "merge", "-q", "maybe")
        self.git(self.repo, "checkout", "-q", "-b", "later", "main")
        self.write(self.repo, "later.txt", "x")
        self.git(self.repo, "add", "later.txt")
        self.git(self.repo, "commit", "-q", "-m", "later")
        self.git(self.repo, "checkout", "-q", "main")
        status, output = self.run_main(bkf_git.prune_main, "--write")
        self.assertEqual(status, 0, output)
        self.assertIn("unknown merge status", output)
        self.assertIn("  later", output.split("unknown merge status")[1])
        self.assertIn("later", self.branches())

    def test_preview_and_write_delete_the_same_set(self) -> None:
        for name in ("a", "b", "c"):
            self.branch_with_commit(name, f"{name}.txt")
            self.git(self.repo, "merge", "-q", name)
        self.branch_with_commit("kept", "k.txt")
        _, preview = self.run_main(bkf_git.prune_main)
        _, written = self.run_main(bkf_git.prune_main, "--write")
        previewed = {line.strip().split()[1] for line in preview.splitlines() if line.strip().startswith("branch ")}
        deleted = {line.strip().split()[1] for line in written.splitlines() if line.strip().startswith("branch ")}
        self.assertEqual(previewed, {"a", "b", "c"})
        self.assertEqual(deleted, previewed)
        self.assertEqual(self.branches(), {"main", "kept"})


if __name__ == "__main__":
    unittest.main()
