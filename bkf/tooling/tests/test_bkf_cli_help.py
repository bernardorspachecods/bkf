from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import bkf_cli


class HelpTests(unittest.TestCase):
    def run_cli(self, *arguments: str) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                status = bkf_cli.main(list(arguments))
            except SystemExit as exc:
                status = exc.code
        return status, stdout.getvalue(), stderr.getvalue()

    def group_of(self, output: str, name: str) -> str:
        group = None
        for line in output.splitlines():
            if line.startswith("  ") and not line.startswith("    ") and line.endswith(":"):
                group = line.strip()[:-1]
            elif line.startswith(f"    {name} "):
                return group
        raise AssertionError(f"{name} is not listed")

    def test_send_is_under_talk_to_other_sessions(self) -> None:
        _, output, _ = self.run_cli("help")
        self.assertEqual(self.group_of(output, "send"), "talk to other sessions")
        self.assertEqual(self.group_of(output, "merge"), "close the work")
        self.assertEqual(self.group_of(output, "release"), "install and repository setup")

    def test_every_group_is_known_and_no_group_is_empty(self) -> None:
        used = {group for _, _, _, group in bkf_cli._everything()}
        self.assertEqual(used, set(bkf_cli.HELP_GROUPS))

    def test_use_lines_of_merge_launch_and_send_do_not_say_called_by_skills(self) -> None:
        for name in ("merge", "launch", "send"):
            with self.subTest(command=name):
                _, _, when, _ = next(entry for entry in bkf_cli._everything() if entry[0] == name)
                self.assertNotIn("called by", when)

    def test_search_finds_send_by_words_of_its_summary(self) -> None:
        status, output, error = self.run_cli("help", "message", "session")
        self.assertEqual(status, 0)
        self.assertEqual(error, "")
        self.assertEqual(self.group_of(output, "send"), "talk to other sessions")
        self.assertNotIn("    orient ", output)

    def test_search_is_case_insensitive(self) -> None:
        _, output, _ = self.run_cli("help", "MESSAGE")
        self.assertIn("    send ", output)

    def test_search_with_no_match_exits_two_and_prints_full_list(self) -> None:
        status, output, error = self.run_cli("help", "zzqqxx")
        self.assertEqual(status, 2)
        self.assertEqual(output, "")
        self.assertIn("no command matches", error)
        self.assertIn("commands:", error)
        self.assertIn("    send ", error)

    def test_help_for_a_command_is_unchanged_by_search(self) -> None:
        status, output, _ = self.run_cli("help", "send")
        self.assertEqual(status, 0)
        self.assertIn("usage: bkf send", output)

    def test_help_help_and_extra_words_after_a_command_still_exit_two(self) -> None:
        for arguments in (("help", "help"), ("help", "send", "merge")):
            with self.subTest(arguments=arguments):
                status, _, _ = self.run_cli(*arguments)
                self.assertEqual(status, 2)

    def test_off_line_shows_under_use_line_of_the_command_whose_section_is_off(self) -> None:
        with mock.patch.object(bkf_cli, "_off_here", return_value={"visual": "no screens"}):
            _, output, _ = self.run_cli("help")
        lines = output.splitlines()
        index = next(i for i, line in enumerate(lines) if line.startswith("    visual "))
        self.assertIn("use: ", lines[index + 1])
        self.assertEqual(lines[index + 2].strip(), "off here (visual): no screens")

    def test_off_map_names_the_right_sections(self) -> None:
        self.assertEqual(
            bkf_cli.OFF_SECTIONS,
            {
                "check": "check",
                "test": "check",
                "security": "security",
                "comments": "comments",
                "visual": "visual",
                "release": "release",
                "open": "open",
                "prepare": "worktree",
                "unit": "bridge",
            },
        )

    def test_off_here_reads_the_repository_root_declaration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            (root / "bkf.json").write_text(
                json.dumps({"check": {"off": "no tests yet"}, "security": {"version": 1}}), encoding="utf-8"
            )
            previous = Path.cwd()
            os.chdir(root / "")
            try:
                reasons = bkf_cli._off_here()
            finally:
                os.chdir(previous)
        self.assertEqual(reasons, {"check": "no tests yet", "test": "no tests yet"})

    def test_an_unreadable_declaration_adds_nothing_and_does_not_fail(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            (root / "bkf.json").write_text("{not json", encoding="utf-8")
            previous = Path.cwd()
            os.chdir(root)
            try:
                status, output, _ = self.run_cli("help")
            finally:
                os.chdir(previous)
        self.assertEqual(status, 0)
        self.assertNotIn("off here", output)

    def test_outside_a_repository_nothing_is_off(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            previous = Path.cwd()
            os.chdir(directory)
            try:
                with mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": directory}):
                    self.assertEqual(bkf_cli._off_here(), {})
            finally:
                os.chdir(previous)


if __name__ == "__main__":
    unittest.main()
