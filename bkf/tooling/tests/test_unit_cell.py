import io
import json
import os
import pathlib
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

import unit_cell as cell
from unit_diffbase import snapshot_tree
from unit_errors import RunError


class CellTests(unittest.TestCase):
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

        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "PATH": f"{self.bin_dir}:{os.environ.get('PATH', '')}",
                "FAKE_SBX_STATE": str(self.state_dir),
            },
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.addCleanup(self.temp.cleanup)

        self.repo = self.root / "repo"
        self.repo.mkdir()
        self._git(self.repo, "init", "-q")
        (self.repo / "hello.txt").write_text("hello\n", encoding="utf-8")
        self._git(self.repo, "add", "-A")
        self._git(
            self.repo,
            "-c",
            "user.name=Init",
            "-c",
            "user.email=init@example.com",
            "commit",
            "-q",
            "-m",
            "init",
        )

    def _git(self, repo: pathlib.Path, *args: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(repo)] + list(args),
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        return result.stdout.strip()

    def _calls(self) -> list[list[str]]:
        calls_file = self.state_dir / "calls.jsonl"
        if not calls_file.is_file():
            return []
        return [
            json.loads(line)
            for line in calls_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def _assert_all_calls_have_no_input(self) -> None:
        calls = self._calls()
        self.assertTrue(calls)
        for argv in calls:
            self.assertIn("--no-input", argv, f"missing --no-input in {argv}")

    def test_create_with_and_without_template(self):
        with cell.Cell.create("bkf-tpl:v1", "codex", 4, "4g", prefix="unit") as c1:
            self.assertRegex(c1.name, r"^unit-[0-9a-f]{8}$")
        with cell.Cell.create(None, "claude", 8, "8g") as c2:
            self.assertRegex(c2.name, r"^bkf-[0-9a-f]{8}$")

        calls = self._calls()
        create_calls = [c for c in calls if c and c[0] == "create"]
        self.assertEqual(len(create_calls), 2)

        first = create_calls[0]
        self.assertIn("--pull", first)
        self.assertEqual(first[first.index("--pull") + 1], "never")
        self.assertIn("-t", first)
        self.assertEqual(first[first.index("-t") + 1], "bkf-tpl:v1")
        self.assertEqual(first[first.index("--cpus") + 1], "4")
        self.assertEqual(first[first.index("--memory") + 1], "4g")
        self.assertEqual(first[-1], "codex")

        second = create_calls[1]
        self.assertNotIn("--pull", second)
        self.assertNotIn("-t", second)
        self.assertEqual(second[-1], "claude")

        for meta_path in (self.state_dir / "meta").glob("*.json"):
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            self.assertFalse(meta["has_path"])

        self._assert_all_calls_have_no_input()

    def test_push_diff_commits_uncommitted_and_refs_clean(self):
        (self.repo / "hello.txt").write_text("edited-on-host\n", encoding="utf-8")
        (self.repo / "new.txt").write_text("untracked\n", encoding="utf-8")
        tree = snapshot_tree(str(self.repo))

        refs_before = self._git(self.repo, "show-ref")
        with cell.Cell.create(None, "shell", 2, "2g") as c:
            c.push(str(self.repo), tree)
            self.assertIsNotNone(c.commit)

            refs_after = self._git(self.repo, "show-ref")
            self.assertEqual(refs_before, refs_after)

            log = self.root / "edit.log"
            rc = c.run_wait(
                "cat hello.txt && cat new.txt && "
                "echo 'from-cell' >> hello.txt && "
                "echo 'committed-in-cell' > committed.txt && "
                "git -c user.name=Cell -c user.email=cell@example.com add committed.txt && "
                "git -c user.name=Cell -c user.email=cell@example.com commit -q -m 'cell commit' && "
                "echo 'uncommitted-in-cell' > extra.txt",
                str(log),
                timeout=30,
            )
            self.assertEqual(rc, 0, log.read_text(encoding="utf-8"))
            output = log.read_text(encoding="utf-8")
            self.assertIn("edited-on-host", output)
            self.assertIn("untracked", output)

            patch = c.diff()
            self.assertIn(b"from-cell", patch)
            self.assertIn(b"committed-in-cell", patch)
            self.assertIn(b"uncommitted-in-cell", patch)

        target = self.root / "target"
        target.mkdir()
        self._git(target, "init", "-q")
        (target / "hello.txt").write_text("edited-on-host\n", encoding="utf-8")
        (target / "new.txt").write_text("untracked\n", encoding="utf-8")
        self._git(target, "add", "-A")
        self._git(
            target,
            "-c",
            "user.name=T",
            "-c",
            "user.email=t@example.com",
            "commit",
            "-q",
            "-m",
            "base",
        )
        apply_proc = subprocess.run(
            ["git", "-C", str(target), "apply", "--binary"],
            input=patch,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(apply_proc.returncode, 0, apply_proc.stderr.decode("utf-8"))
        self.assertEqual((target / "hello.txt").read_text(encoding="utf-8"), "edited-on-host\nfrom-cell\n")
        self.assertEqual((target / "committed.txt").read_text(encoding="utf-8"), "committed-in-cell\n")
        self.assertEqual((target / "extra.txt").read_text(encoding="utf-8"), "uncommitted-in-cell\n")
        self._assert_all_calls_have_no_input()

    def test_run_with_stdin_env_and_workdir(self):
        tree = snapshot_tree(str(self.repo))
        with cell.Cell.create(None, "shell", 2, "2g") as c:
            c.push(str(self.repo), tree)
            stdin_file = self.root / "in.txt"
            stdin_file.write_text("stdin-payload\n", encoding="utf-8")
            stdout_file = self.root / "out.txt"
            stderr_file = self.root / "err.txt"
            proc = c.run(
                "read line && echo \"$line:$MY_VAR:$(pwd)\" && echo err-msg >&2",
                str(stdout_file),
                str(stderr_file),
                env={"MY_VAR": "val123"},
                stdin_path=str(stdin_file),
                workdir=cell.CELL_HOME,
            )
            self.assertEqual(proc.wait(timeout=15), 0)
            self.assertIn("stdin-payload:val123:", stdout_file.read_text(encoding="utf-8"))
            self.assertEqual(stderr_file.read_text(encoding="utf-8").strip(), "err-msg")

    def test_run_wait_timeout_returns_124(self):
        tree = snapshot_tree(str(self.repo))
        with cell.Cell.create(None, "shell", 2, "2g") as c:
            c.push(str(self.repo), tree)
            log = self.root / "timeout.log"
            rc = c.run_wait("sleep 10", str(log), timeout=1)
            self.assertEqual(rc, 124)

    def test_copy_out_missing_and_present(self):
        tree = snapshot_tree(str(self.repo))
        with cell.Cell.create(None, "shell", 2, "2g") as c:
            c.push(str(self.repo), tree)
            missing_dst = self.root / "missing.txt"
            self.assertFalse(c.copy_out(f"{cell.CELL_WORK}/nope.txt", str(missing_dst)))
            self.assertFalse(missing_dst.exists())

            present_dst = self.root / "hello.out"
            self.assertTrue(c.copy_out(f"{cell.CELL_WORK}/hello.txt", str(present_dst)))
            self.assertEqual(present_dst.read_text(encoding="utf-8"), "hello\n")

    def test_remove_idempotent_and_keep(self):
        c = cell.Cell.create(None, "shell", 2, "2g")
        c.remove()
        c.remove()

        c2 = cell.Cell.create(None, "shell", 2, "2g")
        stderr_buf = io.StringIO()
        with mock.patch.dict(os.environ, {"BKF_CELL_KEEP": "1"}), mock.patch("sys.stderr", stderr_buf):
            c2.remove()
        self.assertIn(f"cell kept: {c2.name}", stderr_buf.getvalue())
        self.assertTrue((self.state_dir / "cells" / c2.name).is_dir())
        c2.remove()
        self.assertFalse((self.state_dir / "cells" / c2.name).exists())

    def test_runtime_selection_and_templates(self):
        with mock.patch.dict(os.environ, {"BKF_CELL_RUNTIME": "other"}):
            with self.assertRaises(RunError) as ctx:
                cell.runtime()
            self.assertIn("other", str(ctx.exception))

        rt = cell.runtime()
        self.assertFalse(rt.template_exists("bkf-node:v1"))

        c = cell.Cell.create(None, "codex", 2, "2g")
        try:
            with self.assertRaises(RunError):
                rt.template_save(c.name, "bkf-node:v1")
            rt.stop(c.name)
            rt.template_save(c.name, "bkf-node:v1")
            self.assertTrue(rt.template_exists("bkf-node:v1"))
        finally:
            c.remove()
        self._assert_all_calls_have_no_input()

    def test_cell_config_absent_defaults_and_tree(self):
        tree_empty = snapshot_tree(str(self.repo))
        self.assertIsNone(cell.declaration_at(str(self.repo), tree_empty))
        self.assertIsNone(cell.cell_config(str(self.repo), tree_empty))

        (self.repo / ".plan-run.json").write_text(
            json.dumps({"cell": {"version": 1}}),
            encoding="utf-8",
        )
        self.assertIsNone(cell.cell_config(str(self.repo), snapshot_tree(str(self.repo))))
        (self.repo / ".plan-run.json").unlink()

        (self.repo / "bkf.json").write_text(
            json.dumps({"cell": {"version": 1}}),
            encoding="utf-8",
        )
        tree_fallback = snapshot_tree(str(self.repo))
        self.assertEqual(
            cell.cell_config(str(self.repo), tree_fallback),
            {
                "version": 1,
                "agents": ["codex", "claude"],
                "setup": [],
                "key": [],
                "cpus": 8,
                "memory": "8g",
            },
        )

        (self.repo / "bkf.json").write_text(
            json.dumps(
                {
                    "cell": {
                        "version": 1,
                        "agents": ["claude"],
                        "setup": ["pnpm install"],
                        "key": ["pnpm-lock.yaml"],
                        "cpus": 4,
                        "memory": "512m",
                    }
                }
            ),
            encoding="utf-8",
        )
        tree_bkf = snapshot_tree(str(self.repo))
        (self.repo / "bkf.json").write_text("{invalid", encoding="utf-8")
        self.assertEqual(cell.cell_config(str(self.repo), tree_fallback)["agents"], ["codex", "claude"])
        self.assertEqual(
            cell.cell_config(str(self.repo), tree_bkf),
            {
                "version": 1,
                "agents": ["claude"],
                "setup": ["pnpm install"],
                "key": ["pnpm-lock.yaml"],
                "cpus": 4,
                "memory": "512m",
            },
        )

    def test_cell_config_validation_errors(self):
        bad_cases = [
            ("{not json", ""),
            ("[]", ""),
            ({"cell": "not-object"}, "cell"),
            ({"cell": {}}, "version"),
            ({"cell": {"version": 2}}, "version"),
            ({"cell": {"version": True}}, "version"),
            ({"cell": {"version": 1, "agents": []}}, "agents"),
            ({"cell": {"version": 1, "agents": ["codex", "codex"]}}, "agents"),
            ({"cell": {"version": 1, "agents": ["gemini"]}}, "agents"),
            ({"cell": {"version": 1, "setup": "cmd"}}, "setup"),
            ({"cell": {"version": 1, "setup": [123]}}, "setup"),
            ({"cell": {"version": 1, "key": "lock"}}, "key"),
            ({"cell": {"version": 1, "key": ["/etc/passwd"]}}, "key"),
            ({"cell": {"version": 1, "key": ["../secret"]}}, "key"),
            ({"cell": {"version": 1, "key": [""]}}, "key"),
            ({"cell": {"version": 1, "cpus": 0}}, "cpus"),
            ({"cell": {"version": 1, "cpus": True}}, "cpus"),
            ({"cell": {"version": 1, "cpus": "8"}}, "cpus"),
            ({"cell": {"version": 1, "memory": "8gb"}}, "memory"),
            ({"cell": {"version": 1, "memory": 8}}, "memory"),
        ]
        for payload, expected_field in bad_cases:
            with self.subTest(payload=payload):
                (self.repo / "bkf.json").write_text(
                    payload if isinstance(payload, str) else json.dumps(payload),
                    encoding="utf-8",
                )
                tree = snapshot_tree(str(self.repo))
                with self.assertRaises(RunError) as ctx:
                    cell.cell_config(str(self.repo), tree)
                if expected_field:
                    self.assertIn(expected_field, str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
