from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import re
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

import bkf_cell
import unit_cell
import unit_cell_template as template


class BkfCellTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp.name)
        self.state_dir = self.root / "sbx-state"
        self.state_dir.mkdir()
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        fake_sbx = pathlib.Path(__file__).resolve().parent / "fake_sbx.py"
        sbx_wrapper = self.bin_dir / "sbx"
        sbx_wrapper.write_text(f"#!/bin/sh\nexec python3 {fake_sbx} \"$@\"\n", encoding="utf-8")
        sbx_wrapper.chmod(sbx_wrapper.stat().st_mode | stat.S_IXUSR)

        self.home = self.root / "home"
        self.home.mkdir()
        env_patch = mock.patch.dict(
            os.environ,
            {
                "PATH": f"{self.bin_dir}:{os.environ.get('PATH', '')}",
                "FAKE_SBX_STATE": str(self.state_dir),
                "HOME": str(self.home),
            },
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.addCleanup(self.temp.cleanup)

        self.repo = self.root / "repo"
        self.repo.mkdir()
        self._git(self.repo, "init", "-q")

    def _git(self, repo, *args):
        return subprocess.run(
            ["git", "-C", str(repo), "-c", "user.name=Init", "-c", "user.email=init@example.com", *args],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ).stdout.strip()

    def _declare(self, data):
        (self.repo / "bkf.json").write_text(json.dumps(data), encoding="utf-8")
        self._git(self.repo, "add", "-A")
        self._git(self.repo, "commit", "-q", "--allow-empty", "-m", "declare")

    def _run(self, *arguments):
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = bkf_cell.main([arguments[0], "--repo", str(self.repo), *arguments[1:]])
        return status, out.getvalue(), err.getvalue()

    def _calls(self):
        calls_file = self.state_dir / "calls.jsonl"
        if not calls_file.is_file():
            return []
        return [json.loads(line) for line in calls_file.read_text(encoding="utf-8").splitlines() if line.strip()]

    def _creates(self):
        return sum(1 for argv in self._calls() if argv[0] == "create")

    def _tags(self):
        tree = self._git(self.repo, "rev-parse", "HEAD^{tree}")
        config = unit_cell.cell_config(str(self.repo), tree)
        return {
            agent: template.template_tag(str(self.repo), tree, config, agent) for agent in config["agents"]
        }

    def test_build_builds_missing_templates_then_reports_present(self):
        self._declare({"cell": {"version": 1, "setup": ["echo one"]}})

        status, out, _ = self._run("build")

        self.assertEqual(status, 0)
        tags = self._tags()
        self.assertEqual(out.splitlines()[:2], [
            f"template: {tags['codex']} (built)",
            f"template: {tags['claude']} (built)",
        ])
        self.assertRegex(out.splitlines()[2], r"^logs: .*/cell-build/\d{8}T\d{6}Z$")
        self.assertTrue(all(template.template_exists(tag) for tag in tags.values()))

        creates = self._creates()
        status, out, _ = self._run("build")

        self.assertEqual(status, 0)
        self.assertEqual(out.splitlines()[:2], [
            f"template: {tags['codex']} (present)",
            f"template: {tags['claude']} (present)",
        ])
        self.assertEqual(self._creates(), creates)

    def test_build_agent_limits_to_one_template(self):
        self._declare({"cell": {"version": 1, "setup": ["echo one"]}})

        status, out, _ = self._run("build", "--agent", "claude")

        self.assertEqual(status, 0)
        tags = self._tags()
        self.assertEqual(out.splitlines()[0], f"template: {tags['claude']} (built)")
        self.assertEqual(len(out.splitlines()), 2)
        self.assertFalse(template.template_exists(tags["codex"]))

    def test_build_agent_not_listed_exits_three(self):
        self._declare({"cell": {"version": 1, "agents": ["codex"], "setup": ["echo one"]}})

        status, _, err = self._run("build", "--agent", "claude")

        self.assertEqual(status, 3)
        self.assertIn("cell.agents does not list claude", err)
        self.assertEqual(self._creates(), 0)

    def test_status_reports_missing_then_present(self):
        self._declare({"cell": {"version": 1, "setup": ["echo one"]}})
        tags = self._tags()

        status, out, _ = self._run("status")
        self.assertEqual(status, 0)
        self.assertEqual(out.splitlines(), [
            f"template: {tags['codex']} (missing)",
            f"template: {tags['claude']} (missing)",
        ])

        self._run("build", "--agent", "codex")
        status, out, _ = self._run("status")
        self.assertEqual(status, 0)
        self.assertEqual(out.splitlines(), [
            f"template: {tags['codex']} (present)",
            f"template: {tags['claude']} (missing)",
        ])

    def test_repository_without_cell_is_not_declared(self):
        self._declare({"name": "plain"})

        status, out, err = self._run("build")
        self.assertEqual(status, 2)
        self.assertIn("cell: not declared", err)
        self.assertEqual(self._creates(), 0)

        status, out, _ = self._run("status")
        self.assertEqual(status, 0)
        self.assertEqual(out.splitlines(), ["cell: not declared"])

    def test_failing_setup_exits_three_and_names_log(self):
        self._declare({"cell": {"version": 1, "setup": ["echo broken && exit 3"]}})

        status, _, err = self._run("build", "--agent", "codex")

        self.assertEqual(status, 3)
        self.assertIn("cell setup command 1 failed with exit code 3", err)
        log_path = re.search(r"\(see (\S+setup-1\.log)\)", err)
        self.assertIsNotNone(log_path, err)
        self.assertTrue(pathlib.Path(log_path.group(1)).is_file())

    def test_missing_repository_exits_three(self):
        missing = self.root / "missing"

        status, _, err = self._run_at(missing, "status")

        self.assertEqual(status, 3)
        self.assertTrue(err.startswith("bkf cell: "), err)

    def _run_at(self, repo, *arguments):
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = bkf_cell.main([arguments[0], "--repo", str(repo)])
        return status, out.getvalue(), err.getvalue()


if __name__ == "__main__":
    unittest.main()
