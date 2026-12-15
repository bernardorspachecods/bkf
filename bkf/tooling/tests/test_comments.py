from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import bkf_cli
import bkf_comments
from bkf_comments import find_comments


class CommentsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.root = Path(self._dir.name).resolve()
        subprocess.run(["git", "-C", str(self.root), "init", "-q"], check=True)

    def tearDown(self) -> None:
        self._dir.cleanup()

    def write(self, name: str, text: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def found(self, name: str, text: str) -> list[tuple[int, str]]:
        self.write(name, text)
        return [(finding.line, finding.text) for finding in find_comments(self.root, [name])]

    def run_cli(self, *arguments: str, cwd: Path | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        previous = os.getcwd()
        os.chdir(cwd or self.root)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    status = bkf_cli.main(list(arguments))
                except SystemExit as exc:
                    status = exc.code
        finally:
            os.chdir(previous)
        return status, out.getvalue(), err.getvalue()

    def test_python_finds_line_and_trailing_comments_but_not_look_alikes(self) -> None:
        text = 'import os  # trailing\n# line\nx = "# no" + "https://a.example/#b"\ny = f"""# no"""\n'

        self.assertEqual(self.found("a.py", text), [(1, "# trailing"), (2, "# line")])

    def test_python_function_and_class_docstrings_are_comments(self) -> None:
        text = 'def f():\n    """Doc f."""\n    return 1\n\n\nclass C:\n    "Doc C."\n'

        self.assertEqual(self.found("a.py", text), [(2, '"""Doc f."""'), (7, '"Doc C."')])

    def test_python_module_docstring_is_allowed_only_when_the_file_reads_doc(self) -> None:
        self.assertEqual(self.found("read.py", '"""Tool."""\nprint(__doc__)\n'), [])
        self.assertEqual(self.found("unread.py", '"""Tool."""\nprint(1)\n'), [(1, '"""Tool."""')])

    def test_bash_finds_comments_but_not_parameter_expansion_or_heredoc_lines(self) -> None:
        text = (
            '#!/bin/bash\n# line\necho "# no" ${x#y} $# # trailing\n'
            "cat <<EOF\n# inside heredoc\nEOF\n"
        )

        self.assertEqual(self.found("run.sh", text), [(2, "# line"), (3, "# trailing")])

    def test_javascript_finds_line_block_trailing_and_jsx_comments_only(self) -> None:
        text = (
            "// line\n"
            'const a = "// no https://x"; /* block */\n'
            "const b = `x // ${a} y`;\n"
            r"const r = /\/\//g; // trailing" "\n"
            "const el = <a>https://x {/* jsx */}</a>;\n"
        )

        self.assertEqual(
            self.found("app.js", text),
            [(1, "// line"), (2, "/* block */"), (4, "// trailing"), (5, "/* jsx */")],
        )

    def test_typescript_finds_line_and_block_comments_but_not_strings(self) -> None:
        text = '// line\nconst s: Array<string> = ["// no"]; /* block */\n'

        self.assertEqual(self.found("app.ts", text), [(1, "// line"), (2, "/* block */")])

    def test_tsx_finds_jsx_comments_but_not_jsx_text(self) -> None:
        text = 'const el = <a href="https://x">https://y {/* jsx */} // not a comment</a>;\n'

        self.assertEqual(self.found("app.tsx", text), [(1, "/* jsx */")])

    def test_css_finds_block_comments_but_not_strings_or_urls(self) -> None:
        text = '/* c */\na { content: "/* no */"; background: url(http://x/y); }\n'

        self.assertEqual(self.found("site.css", text), [(1, "/* c */")])

    def test_swift_finds_line_doc_mark_and_block_comments_but_not_strings(self) -> None:
        text = (
            r'// MARK: - Section' "\n"
            "/// Doc line\n"
            r'let a = "x \(y) // z"' "\n"
            r'let r = #"// raw"#' "\n"
            "/* block */\n"
            'let s = """\n// multi\n"""\n'
        )

        self.assertEqual(
            self.found("App.swift", text),
            [(1, "// MARK: - Section"), (2, "/// Doc line"), (5, "/* block */")],
        )

    def test_dart_finds_line_doc_and_block_comments_but_not_strings(self) -> None:
        text = (
            "// line\n"
            "/// Doc line\n"
            "/* block /* nested */ end */\n"
            "/** doc block */\n"
            "const a = 'x // no ${b /* inside */} y';\n"
            "const r = r'// raw';\n"
            'const m = """\n// multi\n""";\n'
            "const u = 'https://example.com'; // tail\n"
        )

        self.assertEqual(
            self.found("app.dart", text),
            [
                (1, "// line"), (2, "/// Doc line"), (3, "/* block /* nested */ end */"), (4, "/** doc block */"),
                (5, "/* inside */"), (10, "// tail"),
            ],
        )

    def test_sql_finds_line_block_and_body_comments_but_not_strings_or_comment_statements(self) -> None:
        text = (
            "-- line comment\n"
            "SELECT 'a -- b', \"q--\" FROM t; /* block */\n"
            "COMMENT ON TABLE t IS 'hi';\n"
            "CREATE FUNCTION f() RETURNS int AS $$\n"
            "  -- inside body\n"
            "  SELECT 1;\n"
            "$$ LANGUAGE sql;\n"
        )

        self.assertEqual(
            self.found("q.sql", text),
            [(1, "-- line comment"), (2, "/* block */"), (5, "-- inside body")],
        )

    def test_extensionless_file_is_read_by_its_shebang(self) -> None:
        self.assertEqual(self.found("tool", "#!/usr/bin/env python3\n# note\n"), [(2, "# note")])
        self.assertEqual(self.found("plain", "# note\n"), [])

    def test_files_that_are_not_code_are_ignored(self) -> None:
        self.assertEqual(self.found("notes.md", "# not code\n"), [])
        self.assertEqual(self.found("data.json", '{"a": "# x"}\n'), [])

    def test_shebang_is_allowed_only_on_line_one(self) -> None:
        self.assertEqual(self.found("ok.sh", "#!/bin/sh\necho hi\n"), [])
        self.assertEqual(self.found("late.sh", "echo hi\n#!/bin/sh\n"), [(2, "#!/bin/sh")])

    def test_directive_must_start_the_comment(self) -> None:
        self.assertEqual(self.found("d.py", "import os  # noqa: F401\n"), [])
        self.assertEqual(self.found("d.py", "x = 1  # type: ignore[attr]\n"), [])
        self.assertEqual(self.found("d.py", "# pragma: no cover\n"), [])
        self.assertEqual(self.found("d.py", "# this line has noqa in it\n"), [(1, "# this line has noqa in it")])

    def test_directive_names_with_suffixes_are_allowed(self) -> None:
        self.assertEqual(self.found("d.ts", "// eslint-disable-next-line\nconst a = 1;\n"), [])
        self.assertEqual(self.found("d.ts", "// prettier-ignore\nconst a = 1;\n"), [])
        self.assertEqual(self.found("d.ts", "// prettier-ignored text\nconst a = 1;\n"), [(1, "// prettier-ignored text")])

    def assert_allowed_each(self, name: str, texts: list[str]) -> None:
        for comment in texts:
            with self.subTest(comment=comment):
                self.assertEqual(self.found(name, comment + "\n"), [])

    def assert_reported_each(self, name: str, texts: list[str]) -> None:
        for comment in texts:
            with self.subTest(comment=comment):
                self.assertEqual(self.found(name, comment + "\n"), [(1, comment)])

    def test_adjacent_string_literals_as_a_function_docstring_are_a_comment(self) -> None:
        self.assertEqual(self.found("c.py", 'def f():\n    "a" "b"\n    return 1\n'), [(2, '"a" "b"')])

    def test_python_tool_directives_in_their_real_forms_are_allowed(self) -> None:
        self.assert_allowed_each("f.py", [
            "# squawk-ignore",
            "# footer-actions-ignore:",
            "# noqa",
            "# noqa: E402",
            "# type: ignore",
            "# type: ignore[attr-defined]",
            "# type: ignore  # noqa: F401",
            "# pragma: no cover",
            "# pragma: no branch",
            "# pyright: ignore",
            "# pyright: basic",
            "# pyright: reportMissingImports=false",
            "# mypy: allow-untyped-defs",
            "# mypy: disallow_untyped_defs=False",
            "# ruff: noqa",
            "# ruff: isort",
            "# fmt: off",
            "# fmt: skip",
        ])

    def test_shellcheck_directives_in_their_real_forms_are_allowed(self) -> None:
        self.assert_allowed_each("run.sh", [
            "# shellcheck source=lib/launch-agent.sh",
            "# shellcheck disable=SC2034,SC2086",
        ])

    def test_javascript_tool_directives_in_their_real_forms_are_allowed(self) -> None:
        self.assert_allowed_each("app.ts", [
            "// eslint-disable-next-line react-hooks/set-state-in-effect -- reason",
            "// eslint-enable @ts-safeql/check-sql",
            "/* eslint-enable @ts-safeql/check-sql */",
            "// oxlint-disable-line",
            "// prettier-ignore",
            "// @ts-expect-error <reason>",
            "// @ts-check",
            "/** @vitest-environment jsdom */",
            "// @jsxImportSource react",
            "/// <reference path=\"x.d.ts\" />",
            "// @vite-ignore",
            "/* @__PURE__ */",
            "/* webpackChunkName: \"chunk\" */",
            "// Stryker disable all",
            "/* v8 ignore next */",
            "// nosemgrep",
            "// nosemgrep: javascript.express.security.cors-misconfiguration.cors-misconfiguration -- reason",
            "// gitleaks:allow",
        ])

    def test_swift_tool_directives_in_their_real_forms_are_allowed(self) -> None:
        self.assert_allowed_each("App.swift", [
            "// swift-tools-version: 6.2",
            "// swiftlint:disable:next force_cast",
        ])

    def test_dart_tool_directives_in_their_real_forms_are_allowed(self) -> None:
        self.assert_allowed_each("app.dart", [
            "// ignore: avoid_print",
            "// ignore: avoid_print, unused_import",
            "// ignore_for_file: public_member_api_docs",
            "// ignore_for_file: type=lint",
            "// dart format off",
            "// dart format width=80",
            "// @dart=2.19",
            "// coverage:ignore-line",
        ])

    def test_dart_directive_words_in_prose_are_reported(self) -> None:
        self.assert_reported_each("app.dart", [
            "// ignore: this is fine",
            "// ignore the result",
            "// dart format is slow",
            "// coverage:ignore this",
            "/* ignore: avoid_print */",
            "/// ignore: avoid_print",
        ])

    def test_directives_with_prose_where_the_real_form_should_be_are_reported(self) -> None:
        self.assert_reported_each("f.py", [
            "# noqa-like text",
            "# type: ignore this comment",
            "# pragma: whatever prose",
            "# mypy: cannot see through this",
            "# ruff: is a linter",
            "# pyright: whatever prose",
            "# fmt: off soon",
            "# shellcheck is a tool",
            "# this line has noqa in it",
        ])
        self.assert_reported_each("app.ts", [
            "// Re-enable the button when the request ends.",
            "// Auto-disable after three failures.",
            "// Stryker mede o total",
            "// v8 ignored this",
            "// @jsxAnything goes",
            "// @ts-ignore",
            "// @ts-nocheck",
            "// prettier-ignored text",
            "// eslint-disable: no",
            "// nosemgrepped",
            "// gitleaks:allowed",
        ])

    def test_link_with_prose_is_reported(self) -> None:
        self.assert_reported_each("l.py", [
            "# RFC 9110 is what we ignore here, a long story",
            "# https://example.com/spec is the spec",
        ])

    def test_license_forms_are_allowed_at_the_top_of_the_file(self) -> None:
        for line in [
            "# Copyright (c) 2026 Example",
            "# Copyright \u00a9 2026 Example",
            "# Copyright 2026 Example",
            "# SPDX-License-Identifier: MIT",
            "# Licensed under the MIT license.",
        ]:
            with self.subTest(line=line):
                self.assertEqual(self.found("lic.py", line + "\nimport os\n"), [])

    def test_copyright_in_a_sentence_is_not_a_license(self) -> None:
        self.assert_reported_each("c.ts", ["// Copyright is checked by the server."])
        self.assertEqual(
            self.found("c.ts", "const a = 1;\n// Copyright (c) 2026 Example\n"),
            [(2, "// Copyright (c) 2026 Example")],
        )

    def test_link_must_be_the_whole_comment(self) -> None:
        self.assertEqual(self.found("l.py", "# https://example.com/spec\n"), [])
        self.assertEqual(
            self.found("l.py", "# https://example.com/spec is the spec\n"),
            [(1, "# https://example.com/spec is the spec")],
        )

    def test_rfc_reference_starts_the_comment(self) -> None:
        self.assertEqual(self.found("r.py", "# RFC 9110 section 5\n"), [])
        self.assertEqual(self.found("r.py", "# RFC is a document\n"), [(1, "# RFC is a document")])

    def test_ext_needs_text_after_it_and_covers_only_its_own_line(self) -> None:
        self.assertEqual(self.found("e.py", "# ext: forced by the vendor SDK\n"), [])
        self.assertEqual(self.found("e.py", "# ext:\n"), [(1, "# ext:")])
        self.assertEqual(
            self.found("e.py", "# ext: one\nx = 1\n# unmarked\n"),
            [(3, "# unmarked")],
        )

    def test_ext_does_not_cover_a_multi_line_block_comment(self) -> None:
        text = "/* ext: a\n multi */\nconst b = 2;\n"

        self.assertEqual(self.found("e.ts", text), [(1, "/* ext: a")])

    def test_license_block_at_the_top_is_allowed(self) -> None:
        text = "#!/usr/bin/env python3\n# Copyright 2026 Example\n# Licensed under the MIT license.\n\nimport os\n"

        self.assertEqual(self.found("lic.py", text), [])

    def test_license_after_code_or_in_a_later_block_is_not_allowed(self) -> None:
        self.assertEqual(self.found("late.py", "import os\n# Copyright 2026\n"), [(2, "# Copyright 2026")])
        self.assertEqual(
            self.found("later.py", "# plain note\n\n# Copyright 2026\n"),
            [(1, "# plain note"), (3, "# Copyright 2026")],
        )

    def test_pep723_script_block_is_allowed_when_closed(self) -> None:
        text = '# /// script\n# requires-python = ">=3.12"\n# ///\nimport os\n'

        self.assertEqual(self.found("s.py", text), [])

    def test_pep723_script_block_without_its_close_is_not_allowed(self) -> None:
        text = '# /// script\n# requires-python = ">=3.12"\nimport os\n'

        self.assertEqual(
            self.found("s.py", text),
            [(1, "# /// script"), (2, '# requires-python = ">=3.12"')],
        )

    def test_skip_setting_excludes_matching_files(self) -> None:
        self.write("bkf.json", json.dumps({"comments": {"skip": ["gen/**"]}}))
        self.write("gen/a.py", "# generated\n")
        self.write("src/b.py", "# kept\n")

        self.assertEqual([f.path for f in find_comments(self.root)], ["src/b.py"])

    def test_plan_run_json_alone_is_ignored(self) -> None:
        self.write(".plan-run.json", json.dumps({"comments": {"skip": ["gen/**"]}}))
        self.write("gen/a.py", "# generated\n")
        self.write("src/b.py", "# kept\n")

        self.assertEqual([f.path for f in find_comments(self.root)], ["gen/a.py", "src/b.py"])

    def test_bkf_json_wins_when_both_exist(self) -> None:
        self.write(".plan-run.json", json.dumps({"comments": {"skip": ["gen/**"]}}))
        self.write("bkf.json", json.dumps({"comments": {"skip": ["src/**"]}}))
        self.write("gen/a.py", "# generated\n")
        self.write("src/b.py", "# kept\n")

        self.assertEqual([f.path for f in find_comments(self.root)], ["gen/a.py"])

    def test_off_comments_section_skips_nothing_like_an_absent_one(self) -> None:
        self.write("bkf.json", json.dumps({"comments": {"off": "generated code"}}))
        self.assertEqual(bkf_comments._skip_patterns(self.root), [])
        self.write("bkf.json", json.dumps({"comments": {"off": ""}}))
        with self.assertRaisesRegex(bkf_comments.CommentsError, 'comments must be {"off": "<reason>"}'):
            bkf_comments._skip_patterns(self.root)

    def test_settings_errors_exit_two(self) -> None:
        cases = {
            "invalid": "{not json",
            "not-object": json.dumps({"comments": []}),
            "unknown-key": json.dumps({"comments": {"skip": [], "other": 1}}),
            "wrong-type": json.dumps({"comments": {"skip": "gen/**"}}),
            "off-without-reason": json.dumps({"comments": {"off": " "}}),
            "off-with-skip": json.dumps({"comments": {"off": "generated", "skip": []}}),
        }
        for label, text in cases.items():
            with self.subTest(case=label):
                self.write("bkf.json", text)
                status, _, error = self.run_cli("comments")
                self.assertEqual(status, 2)
                self.assertIn("bkf.json", error)

    def test_symlinks_and_deleted_files_are_not_checked(self) -> None:
        self.write("real.py", "# real\n")
        os.symlink(self.root / "real.py", self.root / "link.py")
        self.write("gone.py", "# gone\n")
        subprocess.run(["git", "-C", str(self.root), "add", "gone.py"], check=True)
        (self.root / "gone.py").unlink()

        self.assertEqual([f.path for f in find_comments(self.root)], ["real.py"])

    def test_cli_prints_each_comment_then_count_and_fix_and_exits_one(self) -> None:
        self.write("a.py", "x = 1  # trailing\n")

        status, output, error = self.run_cli("comments")

        self.assertEqual(status, 1)
        self.assertEqual(error, "")
        lines = output.splitlines()
        self.assertEqual(lines[0], "a.py:1: # trailing")
        self.assertEqual(lines[1], "1 comment in 1 file")
        self.assertTrue(lines[2].startswith("fix: delete it;"))

    def test_cli_with_no_findings_exits_zero(self) -> None:
        self.write("a.py", "x = 1\n")

        status, output, _ = self.run_cli("comments")

        self.assertEqual(status, 0)
        self.assertEqual(output, "0 comments in 0 files\n")

    def test_cli_summary_counts_per_folder_largest_first(self) -> None:
        self.write("a/one.py", "# 1\n# 2\n")
        self.write("b/two.py", "# 3\n")
        self.write("top.py", "# 4\n")

        status, output, _ = self.run_cli("comments", "--summary")

        self.assertEqual(status, 1)
        self.assertEqual(output.splitlines()[:3], ["2  a", "1  .", "1  b"])
        self.assertEqual(output.splitlines()[3], "4 comments in 3 files")

    def test_cli_path_limits_the_check_and_is_relative_to_the_current_folder(self) -> None:
        self.write("a/one.py", "# 1\n")
        self.write("b/two.py", "# 2\n")

        status, output, _ = self.run_cli("comments", "../b/two.py", cwd=self.root / "a")

        self.assertEqual(status, 1)
        self.assertEqual(output.splitlines()[0], "b/two.py:1: # 2")

    def test_cli_errors_exit_two(self) -> None:
        self.write("a/x.py", "x = 1\n")
        with tempfile.TemporaryDirectory() as plain:
            status, _, error = self.run_cli("comments", cwd=Path(plain))
            self.assertEqual(status, 2)
            self.assertIn("not inside a git repository", error)
        status, _, error = self.run_cli("comments", "missing.py")
        self.assertEqual(status, 2)
        self.assertIn("no such path", error)
        status, _, error = self.run_cli("comments", "../../outside.py", cwd=self.root / "a")
        self.assertEqual(status, 2)
        self.assertIn("outside the repository", error)

    def test_missing_parser_package_exits_two_and_other_commands_still_run(self) -> None:
        with mock.patch.dict(sys.modules, {"tree_sitter_swift": None}):
            status, _, error = self.run_cli("comments")
            self.assertEqual(status, 2)
            self.assertIn("reinstall bkf", error)
            help_status, help_output, _ = self.run_cli("help")
        self.assertEqual(help_status, 0)
        self.assertIn("comments", help_output)


class EnforcementTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.home = self.base / "home"
        self.home.mkdir()
        self.folder = self.base / "folder"
        self.folder.mkdir()
        self.switch = self.home / ".agent-hooks" / "comments-enforced"
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_cli(self, *arguments: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        previous = os.getcwd()
        os.chdir(self.folder)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    status = bkf_cli.main(list(arguments))
                except SystemExit as exc:
                    status = exc.code
        finally:
            os.chdir(previous)
        return status, out.getvalue(), err.getvalue()

    def test_on_and_off_create_and_remove_the_switch_and_each_runs_twice(self) -> None:
        self.assertFalse(bkf_comments.enforced())
        self.assertEqual(self.run_cli("comments", "--enforce", "on")[:2], (0, "enforcement: on\n"))
        self.assertTrue(self.switch.is_file())
        self.assertTrue(bkf_comments.enforced())
        self.assertEqual(self.run_cli("comments", "--enforce", "on")[:2], (0, "enforcement: on\n"))
        self.assertEqual(self.run_cli("comments", "--enforce", "off")[:2], (0, "enforcement: off\n"))
        self.assertFalse(self.switch.exists())
        self.assertFalse(bkf_comments.enforced())
        self.assertEqual(self.run_cli("comments", "--enforce", "off")[:2], (0, "enforcement: off\n"))

    def test_status_needs_no_repository_and_reports_the_switch(self) -> None:
        self.assertEqual(self.run_cli("comments", "--enforce", "status")[:2], (0, "enforcement: off\n"))
        self.run_cli("comments", "--enforce", "on")
        self.assertEqual(self.run_cli("comments", "--enforce", "status")[:2], (0, "enforcement: on\n"))

    def test_enforce_takes_no_path_and_no_summary(self) -> None:
        for extra in (["a.py"], ["--summary"]):
            status, _, err = self.run_cli("comments", "--enforce", "on", *extra)
            self.assertEqual(status, 2)
            self.assertIn("--enforce takes no PATH and no --summary", err)
        self.assertFalse(self.switch.exists())

    def test_on_refuses_without_the_parser_packages_and_leaves_the_switch_off(self) -> None:
        with mock.patch.dict(sys.modules, {"tree_sitter_swift": None}):
            status, _, err = self.run_cli("comments", "--enforce", "on")
        self.assertEqual(status, 2)
        self.assertIn("reinstall bkf", err)
        self.assertFalse(self.switch.exists())

    def test_off_and_status_run_without_the_parser_packages(self) -> None:
        self.run_cli("comments", "--enforce", "on")
        with mock.patch.dict(sys.modules, {"tree_sitter_swift": None}):
            self.assertEqual(self.run_cli("comments", "--enforce", "status")[:2], (0, "enforcement: on\n"))
            self.assertEqual(self.run_cli("comments", "--enforce", "off")[:2], (0, "enforcement: off\n"))


if __name__ == "__main__":
    unittest.main()
