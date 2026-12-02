from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import bkf_store
from session_worktree import WorktreeError, prepare, slug


GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
}
KEY = "a3f1"


def git(cwd: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(cwd), *arguments], capture_output=True, text=True, check=True,
        env={**os.environ, **GIT_IDENTITY},
    )
    return result.stdout.strip()


class WorktreeTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "file.txt").write_text("one\n", encoding="utf-8")
        git(self.repo, "add", "file.txt")
        git(self.repo, "commit", "-q", "-m", "first")

    def worktree_path(self, title: str = "First task") -> Path:
        return self.repo / ".claude" / "worktrees" / slug(title, KEY)

    def exclude_lines(self) -> list[str]:
        path = Path(git(self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "info" / "exclude"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def test_creates_from_head_on_the_named_branch(self) -> None:
        prepared = prepare(str(self.repo), "Ecrã de início!", key=KEY)
        path = self.worktree_path("Ecrã de início!")
        self.assertEqual(prepared.path, str(path))
        self.assertEqual(prepared.branch, f"task/ecra-de-inicio-{KEY}")
        self.assertTrue(prepared.created)
        self.assertEqual(git(path, "rev-parse", "HEAD"), git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual(git(path, "rev-parse", "--abbrev-ref", "HEAD"), prepared.branch)

    def test_key_defaults_to_four_hex_characters(self) -> None:
        prepared = prepare(str(self.repo), "Default key")
        suffix = prepared.branch.rsplit("-", 1)[1]
        self.assertEqual(len(suffix), 4)
        self.assertEqual(set(suffix) - set("0123456789abcdef"), set())
        self.assertEqual(prepared.path, str(self.repo / ".claude" / "worktrees" / f"default-key-{suffix}"))

    def test_base_option_starts_the_branch_from_the_revision(self) -> None:
        git(self.repo, "branch", "side")
        side = git(self.repo, "rev-parse", "side")
        (self.repo / "file.txt").write_text("two\n", encoding="utf-8")
        git(self.repo, "commit", "-q", "-am", "second")
        prepared = prepare(str(self.repo), "First task", key=KEY, base="side")
        self.assertEqual(git(Path(prepared.path), "rev-parse", "HEAD"), side)

    def test_unknown_base_is_refused_and_nothing_is_created(self) -> None:
        with self.assertRaisesRegex(WorktreeError, "unknown base revision: nope"):
            prepare(str(self.repo), "First task", key=KEY, base="nope")
        self.assertFalse(self.worktree_path().exists())

    def test_linked_worktree_path_resolves_to_the_main_checkout(self) -> None:
        linked = self.root / "linked"
        git(self.repo, "worktree", "add", "-q", "-b", "other", str(linked))
        prepared = prepare(bkf_store.repo_identity(linked), "Linked", key=KEY)
        self.assertTrue(prepared.path.startswith(str(self.repo / ".claude" / "worktrees")), prepared.path)

    def test_reuses_its_own_worktree(self) -> None:
        first = prepare(str(self.repo), "First task", key=KEY)
        second = prepare(str(self.repo), "First task", key=KEY)
        self.assertTrue(first.created)
        self.assertFalse(second.created)
        self.assertEqual((first.path, first.branch), (second.path, second.branch))

    def test_refuses_a_path_that_holds_another_branch(self) -> None:
        path = self.worktree_path()
        path.parent.mkdir(parents=True)
        git(self.repo, "worktree", "add", "-q", "-b", "other", str(path))
        with self.assertRaisesRegex(WorktreeError, rf"{path}.*a worktree on other"):
            prepare(str(self.repo), "First task", key=KEY)

    def test_refuses_a_plain_folder_at_the_path(self) -> None:
        path = self.worktree_path()
        path.mkdir(parents=True)
        with self.assertRaisesRegex(WorktreeError, rf"{path}.*a folder that is not a worktree"):
            prepare(str(self.repo), "First task", key=KEY)

    def test_existing_branch_without_worktree_is_checked_out_and_base_is_ignored(self) -> None:
        name = slug("First task", KEY)
        old = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "branch", f"task/{name}")
        (self.repo / "file.txt").write_text("two\n", encoding="utf-8")
        git(self.repo, "commit", "-q", "-am", "second")
        prepared = prepare(str(self.repo), "First task", key=KEY, base="HEAD")
        self.assertTrue(prepared.created)
        self.assertEqual(git(Path(prepared.path), "rev-parse", "HEAD"), old)

    def test_exclude_line_is_added_once(self) -> None:
        prepare(str(self.repo), "First task", key=KEY)
        prepare(str(self.repo), "First task", key=KEY)
        self.assertEqual(self.exclude_lines().count("/.claude/worktrees/"), 1)

    def test_exclude_line_is_not_added_when_already_ignored(self) -> None:
        (self.repo / ".gitignore").write_text(".claude/\n", encoding="utf-8")
        prepare(str(self.repo), "First task", key=KEY)
        self.assertNotIn("/.claude/worktrees/", self.exclude_lines())

    def test_non_git_repository_is_refused(self) -> None:
        plain = self.root / "plain"
        plain.mkdir()
        with self.assertRaisesRegex(WorktreeError, f"not a git repository: {plain}"):
            prepare(str(plain), "First task", key=KEY)

    def test_slug_folds_accents_and_symbols(self) -> None:
        self.assertEqual(slug("Ecrã de início!", KEY), "ecra-de-inicio-a3f1")

    def test_slug_of_symbols_only_is_task(self) -> None:
        self.assertEqual(slug("!!! ???", KEY), "task-a3f1")

    def test_slug_cuts_a_long_title_at_thirty_characters(self) -> None:
        self.assertEqual(slug("a" * 50, KEY), "a" * 30 + "-a3f1")

    def test_slug_trims_a_dash_left_by_the_cut(self) -> None:
        title = "abcdefghijklmnopqrstuvwxyzabc de"
        self.assertEqual(slug(title, KEY), "abcdefghijklmnopqrstuvwxyzabc-a3f1")

    def test_slug_suffix_is_the_last_four_characters_of_the_key(self) -> None:
        self.assertEqual(slug("Title", "zz" + KEY), "title-a3f1")


if __name__ == "__main__":
    unittest.main()
