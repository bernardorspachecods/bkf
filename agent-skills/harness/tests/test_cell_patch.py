import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.cell_patch import apply_patch
from harness.engine.run import RunError


class CellPatchTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.target = self.root / "target"
        self.clone = self.root / "clone"
        self.target.mkdir()
        self.git_env = os.environ.copy()
        self.git_env["GIT_CONFIG_NOSYSTEM"] = "1"
        self.git_env["GIT_CONFIG_GLOBAL"] = os.devnull
        self.environment_patch = patch.dict(os.environ, self.git_env)
        self.environment_patch.start()

        self._git(self.target, "init", "-q")
        self._git(self.target, "config", "user.name", "Harness Test")
        self._git(self.target, "config", "user.email", "harness@example.invalid")
        (self.target / "tracked.txt").write_text("base\n", encoding="utf-8")
        (self.target / "deleted.txt").write_text("delete me\n", encoding="utf-8")
        (self.target / "rename_me.txt").write_text("line1\nline2\nline3\n", encoding="utf-8")
        (self.target / "sub").mkdir()
        (self.target / "sub" / "ok.txt").write_text("sub\n", encoding="utf-8")
        os.symlink("tracked.txt", self.target / "existing_link")
        self._git(self.target, "add", "-A")
        self._git(self.target, "commit", "-qm", "initial")

        subprocess.run(
            ["git", "clone", "-q", str(self.target), str(self.clone)],
            check=True,
            env=self.git_env,
        )
        self._git(self.clone, "config", "user.name", "Harness Test")
        self._git(self.clone, "config", "user.email", "harness@example.invalid")
        self.base_commit = self._git(self.clone, "rev-parse", "HEAD").decode("ascii").strip()

    def tearDown(self):
        self.environment_patch.stop()
        self.temp_dir.cleanup()

    def _git(self, repo: Path, *args: str, input_bytes: bytes | None = None) -> bytes:
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True,
            input=input_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self.git_env,
        ).stdout

    def _make_clone_patch(self) -> bytes:
        self._git(self.clone, "add", "-A")
        return self._git(self.clone, "diff", "--cached", "--binary", self.base_commit)

    def _snapshot(self, repo: Path) -> tuple[bytes, dict[str, tuple[str, bytes | str]]]:
        status = self._git(repo, "status", "--porcelain")
        entries: dict[str, tuple[str, bytes | str]] = {}
        for dirpath, dirnames, filenames in os.walk(repo):
            dirnames[:] = sorted(d for d in dirnames if d != ".git")
            for name in sorted(filenames):
                full = Path(dirpath) / name
                rel = full.relative_to(repo).as_posix()
                if full.is_symlink():
                    entries[rel] = ("link", os.readlink(full))
                else:
                    entries[rel] = ("file", full.read_bytes())
        return status, entries

    def _assert_refused_unchanged(self, patch_bytes: bytes, expected_fragments: list[str]) -> None:
        before = self._snapshot(self.target)
        with self.assertRaises(RunError) as ctx:
            apply_patch(str(self.target), patch_bytes)
        message = str(ctx.exception)
        for fragment in expected_fragments:
            self.assertIn(fragment, message)
        after = self._snapshot(self.target)
        self.assertEqual(after, before)

    def test_empty_and_whitespace_patch_returns_empty_and_changes_nothing(self):
        before = self._snapshot(self.target)
        self.assertEqual(apply_patch(str(self.target), b""), [])
        self.assertEqual(apply_patch(str(self.target), b"   \n\t\r\n  "), [])
        self.assertEqual(self._snapshot(self.target), before)

    def test_applies_edit_new_delete_rename_binary_and_unicode_space_name(self):
        (self.clone / "tracked.txt").write_text("edited\n", encoding="utf-8")
        (self.clone / "new.txt").write_text("brand new\n", encoding="utf-8")
        (self.clone / "deleted.txt").unlink()
        (self.clone / "rename_me.txt").rename(self.clone / "renamed.txt")
        (self.clone / "binary.bin").write_bytes(b"\x00\x01\x02\xff\xfe\xfd")
        (self.clone / "spécial name.txt").write_text("unicode\n", encoding="utf-8")

        patch_bytes = self._make_clone_patch()
        touched = apply_patch(str(self.target), patch_bytes)

        self.assertEqual(
            touched,
            [
                "binary.bin",
                "deleted.txt",
                "new.txt",
                "rename_me.txt",
                "renamed.txt",
                "spécial name.txt",
                "tracked.txt",
            ],
        )
        self.assertEqual((self.target / "tracked.txt").read_text(encoding="utf-8"), "edited\n")
        self.assertEqual((self.target / "new.txt").read_text(encoding="utf-8"), "brand new\n")
        self.assertFalse((self.target / "deleted.txt").exists())
        self.assertFalse((self.target / "rename_me.txt").exists())
        self.assertEqual((self.target / "renamed.txt").read_text(encoding="utf-8"), "line1\nline2\nline3\n")
        self.assertEqual((self.target / "binary.bin").read_bytes(), b"\x00\x01\x02\xff\xfe\xfd")
        self.assertEqual((self.target / "spécial name.txt").read_text(encoding="utf-8"), "unicode\n")
        self.assertEqual(self._git(self.target, "diff", "--cached"), b"")

    def test_refuses_new_dot_git_hook(self):
        blob = self._git(self.clone, "hash-object", "-w", "--stdin", input_bytes=b"#!/bin/sh\necho pwn\n").strip()
        hooks_tree = self._git(self.clone, "mktree", input_bytes=b"100755 blob " + blob + b"\tpost-checkout\n").strip()
        git_tree = self._git(self.clone, "mktree", input_bytes=b"040000 tree " + hooks_tree + b"\thooks\n").strip()
        base_tree = self._git(self.clone, "rev-parse", "HEAD^{tree}").strip()
        new_tree = self._git(self.clone, "mktree", input_bytes=b"040000 tree " + git_tree + b"\t.git\n").strip()
        patch_bytes = self._git(self.clone, "diff", "--binary", base_tree.decode(), new_tree.decode())

        self._assert_refused_unchanged(patch_bytes, [".git/hooks/post-checkout", ".git"])
        self.assertFalse((self.target / ".git" / "hooks" / "post-checkout").exists())

    def test_refuses_change_to_sub_dot_git_config(self):
        blob1 = self._git(self.clone, "hash-object", "-w", "--stdin", input_bytes=b"[core]\n").strip()
        blob2 = self._git(self.clone, "hash-object", "-w", "--stdin", input_bytes=b"[core]\n\tfsmonitor = evil\n").strip()
        git_tree1 = self._git(self.clone, "mktree", input_bytes=b"100644 blob " + blob1 + b"\tconfig\n").strip()
        git_tree2 = self._git(self.clone, "mktree", input_bytes=b"100644 blob " + blob2 + b"\tconfig\n").strip()
        sub_tree1 = self._git(self.clone, "mktree", input_bytes=b"040000 tree " + git_tree1 + b"\t.git\n").strip()
        sub_tree2 = self._git(self.clone, "mktree", input_bytes=b"040000 tree " + git_tree2 + b"\t.git\n").strip()
        root_tree1 = self._git(self.clone, "mktree", input_bytes=b"040000 tree " + sub_tree1 + b"\tsub\n").strip()
        root_tree2 = self._git(self.clone, "mktree", input_bytes=b"040000 tree " + sub_tree2 + b"\tsub\n").strip()
        patch_bytes = self._git(self.clone, "diff", "--binary", root_tree1.decode(), root_tree2.decode())

        self._assert_refused_unchanged(patch_bytes, ["sub/.git/config", ".git"])

    def test_refuses_case_insensitive_dot_git_path(self):
        blob = self._git(self.clone, "hash-object", "-w", "--stdin", input_bytes=b"#!/bin/sh\n").strip()
        hooks_tree = self._git(self.clone, "mktree", input_bytes=b"100755 blob " + blob + b"\tx\n").strip()
        git_tree = self._git(self.clone, "mktree", input_bytes=b"040000 tree " + hooks_tree + b"\thooks\n").strip()
        base_tree = self._git(self.clone, "rev-parse", "HEAD^{tree}").strip()
        new_tree = self._git(self.clone, "mktree", input_bytes=b"040000 tree " + git_tree + b"\t.GIT\n").strip()
        patch_bytes = self._git(self.clone, "diff", "--binary", base_tree.decode(), new_tree.decode())

        self._assert_refused_unchanged(patch_bytes, [".GIT/hooks/x", ".git"])

    def test_refuses_rename_destination_under_dot_git(self):
        tracked_blob = self._git(self.clone, "rev-parse", "HEAD:tracked.txt").strip()
        hooks_tree = self._git(self.clone, "mktree", input_bytes=b"100644 blob " + tracked_blob + b"\tpost-checkout\n").strip()
        git_tree = self._git(self.clone, "mktree", input_bytes=b"040000 tree " + hooks_tree + b"\thooks\n").strip()
        base_tree = self._git(self.clone, "rev-parse", "HEAD^{tree}").strip()
        new_tree = self._git(self.clone, "mktree", input_bytes=b"040000 tree " + git_tree + b"\t.git\n").strip()
        patch_bytes = self._git(self.clone, "diff", "--binary", "-M", base_tree.decode(), new_tree.decode())

        self.assertIn(b"rename to .git/hooks/post-checkout", patch_bytes)
        self._assert_refused_unchanged(patch_bytes, [".git/hooks/post-checkout", ".git"])

    def test_refuses_dotdot_path(self):
        patch_bytes = (
            b"diff --git a/../evil.txt b/../evil.txt\n"
            b"new file mode 100644\n"
            b"index 0000000..e69de29\n"
            b"--- /dev/null\n"
            b"+++ b/../evil.txt\n"
            b"@@ -0,0 +1 @@\n"
            b"+evil\n"
        )
        self._assert_refused_unchanged(patch_bytes, ["../evil.txt", ".."])
        self.assertFalse((self.root / "evil.txt").exists())

    def test_refuses_absolute_path(self):
        target_outside = self.root / "outside.txt"
        patch_bytes = (
            f"diff --git a/{target_outside} b/{target_outside}\n"
            f"new file mode 100644\n"
            f"index 0000000..e69de29\n"
            f"--- /dev/null\n"
            f"+++ b/{target_outside}\n"
            f"@@ -0,0 +1 @@\n"
            f"+evil\n"
        ).encode("utf-8")
        self._assert_refused_unchanged(patch_bytes, [str(target_outside), "absolute"])
        self.assertFalse(target_outside.exists())

    def test_refuses_new_symlink(self):
        os.symlink("/etc/passwd", self.clone / "new_link")
        patch_bytes = self._make_clone_patch()
        self._assert_refused_unchanged(patch_bytes, ["new_link", "120000"])

    def test_refuses_changed_symlink_target(self):
        (self.clone / "existing_link").unlink()
        os.symlink("/etc/passwd", self.clone / "existing_link")
        patch_bytes = self._make_clone_patch()
        self._assert_refused_unchanged(patch_bytes, ["existing_link", "120000"])
        self.assertEqual(os.readlink(self.target / "existing_link"), "tracked.txt")

    def test_refuses_submodule_entry(self):
        self._git(
            self.clone,
            "update-index",
            "--add",
            "--cacheinfo",
            f"160000,{self.base_commit},submod",
        )
        patch_bytes = self._git(self.clone, "diff", "--cached", "--binary", self.base_commit)
        self._assert_refused_unchanged(patch_bytes, ["submod", "160000"])

    def test_refuses_patch_that_does_not_apply_cleanly(self):
        (self.clone / "tracked.txt").write_text("from clone\n", encoding="utf-8")
        patch_bytes = self._make_clone_patch()
        (self.target / "tracked.txt").write_text("conflicting local edit\n", encoding="utf-8")

        self._assert_refused_unchanged(patch_bytes, ["patch check failed"])

    def test_refuses_patch_missing_diff_git_header(self):
        patch_bytes = (
            b"--- a/tracked.txt\n"
            b"+++ b/tracked.txt\n"
            b"@@ -1 +1 @@\n"
            b"-base\n"
            b"+changed\n"
        )
        self._assert_refused_unchanged(patch_bytes, ["tracked.txt"])

    def test_refusal_message_lists_each_refused_path_and_reason(self):
        patch_bytes = (
            b"diff --git a/../escape.txt b/../escape.txt\n"
            b"new file mode 100644\n"
            b"index 0000000..e69de29\n"
            b"diff --git a/.GIT/hooks/x b/.GIT/hooks/x\n"
            b"new file mode 100755\n"
            b"index 0000000..e69de29\n"
            b"diff --git a/evil_link b/evil_link\n"
            b"new file mode 120000\n"
            b"index 0000000..e69de29\n"
        )
        self._assert_refused_unchanged(
            patch_bytes,
            ["../escape.txt", "..", ".GIT/hooks/x", ".git", "evil_link", "120000"],
        )


if __name__ == "__main__":
    unittest.main()
