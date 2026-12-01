from __future__ import annotations

import contextlib
import io
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import bkf_cli
import bkf_comments
import comments_fix
from comments_fix import Unfixable, strip_source

PARSERS = bkf_comments._parsers()


def fix(source: bytes, language: str) -> bytes:
    return strip_source(source, language, PARSERS).source


class StripSourceTests(unittest.TestCase):
    def test_own_line_comment_goes_with_its_line(self) -> None:
        self.assertEqual(fix(b"# alone\nx = 1\n", "python"), b"x = 1\n")
        self.assertEqual(fix(b"x = 1\n# alone\n", "python"), b"x = 1\n")

    def test_no_blank_line_is_left_at_the_start_or_end_of_a_block(self) -> None:
        self.assertEqual(fix(b'class A:\n    """d"""\n\n    x = 1\n', "python"), b"class A:\n    x = 1\n")
        self.assertEqual(fix(b"f(() => {\n  // c\n\n  a;\n});\n", "javascript"), b"f(() => {\n  a;\n});\n")
        self.assertEqual(fix(b"f(() => {\n  a;\n\n  // c\n});\n", "javascript"), b"f(() => {\n  a;\n});\n")
        self.assertEqual(fix(b"f(() => {\r\n  a;\r\n\r\n  // c\r\n});\r\n", "javascript"), b"f(() => {\r\n  a;\r\n});\r\n")
        self.assertEqual(fix(b"a;\n\n// c\n\nb;\n", "javascript"), b"a;\n\nb;\n")
        self.assertEqual(fix(b"a;\n// c\n\nb;\n", "javascript"), b"a;\n\nb;\n")
        self.assertEqual(fix(b"a;\n\n\n// c\nb;\n", "javascript"), b"a;\n\n\nb;\n")

    def test_trailing_comment_goes_with_the_spaces_before_it_and_keeps_the_line_end(self) -> None:
        self.assertEqual(fix(b"x = 1  # trailing\ny = 2\n", "python"), b"x = 1\ny = 2\n")
        self.assertEqual(fix(b"x = (1,  # c\n     2)\n", "python"), b"x = (1,\n     2)\n")
        self.assertEqual(fix(b"x = [\n  1, // c\n  2,\n];\n", "javascript"), b"x = [\n  1,\n  2,\n];\n")

    def test_inline_comment_between_code_leaves_one_space(self) -> None:
        self.assertEqual(fix(b"x = typeof/**/y;\n", "javascript"), b"x = typeof y;\n")
        self.assertEqual(fix(b"x = a /* c */ /* d */ + b;\n", "javascript"), b"x = a + b;\n")
        self.assertEqual(fix(b"SELECT 1 /* c */ FROM t;\n", "sql"), b"SELECT 1 FROM t;\n")

    def test_block_comment_with_a_line_break_between_code_in_javascript_keeps_a_line_break(self) -> None:
        self.assertEqual(
            fix(b"function f() {\n  return /*\n*/ x;\n}\n", "javascript"),
            b"function f() {\n  return\nx;\n}\n",
        )

    def test_block_comment_with_a_line_break_between_code_in_swift_keeps_a_line_break(self) -> None:
        self.assertEqual(
            fix(b"func f() -> Int {\n  return /*\n*/ 1\n}\n", "swift"),
            b"func f() -> Int {\n  return\n1\n}\n",
        )

    def test_dart_doc_and_line_comments_go_and_strings_stay(self) -> None:
        source = b"/// Doc\nvoid f() {\n  // why\n  final a = 'x // y'; // tail\n  g(/* in */ a);\n}\n"
        self.assertEqual(fix(source, "dart"), b"void f() {\n  final a = 'x // y';\n  g( a);\n}\n")

    def test_dart_directives_stay(self) -> None:
        source = b"// ignore_for_file: avoid_print\nvoid f() {\n  // ignore: avoid_print\n  print(1);\n}\n"
        self.assertEqual(fix(source, "dart"), source)

    def test_swift_two_statements_on_one_line_stay_unfixed_because_the_parse_error_changes(self) -> None:
        with self.assertRaises(Unfixable) as raised:
            fix(b"let a = f() /* x\n y */ let b = 2\n", "swift")
        self.assertIn("parse errors", str(raised.exception))

    def test_swift_block_comment_without_a_line_break_between_statements_is_one_space(self) -> None:
        self.assertEqual(fix(b"let a = f() /* x */ let b = 2\n", "swift"), b"let a = f() let b = 2\n")
        self.assertEqual(fix(b"let a = f(); /* x */ let b = 2\n", "swift"), b"let a = f(); let b = 2\n")

    def test_jsx_container_alone_on_its_lines_goes_with_them(self) -> None:
        self.assertEqual(
            fix(b"const a = <div>\n  {/* c */}\n  <b/>\n</div>;\n", "tsx"),
            b"const a = <div>\n  <b/>\n</div>;\n",
        )

    def test_jsx_container_beside_an_element_goes(self) -> None:
        self.assertEqual(fix(b"const a = <div><b/>{/* c */}<i/></div>;\n", "tsx"), b"const a = <div><b/><i/></div>;\n")
        self.assertEqual(fix(b"const a = <a>{/*c*/}</a>;\n", "tsx"), b"const a = <a></a>;\n")

    def test_jsx_container_beside_text_is_not_fixed(self) -> None:
        for source in (b"const a = <div>foo{/* c */}\nbar</div>;\n", b"const a = <div>foo{/* c */}bar</div>;\n",
                       b"const a = <div>x {/* c */} y</div>;\n", b"const a = <a>  {/*c*/}  </a>;\n"):
            with self.subTest(source=source), self.assertRaises(Unfixable):
                fix(source, "tsx")

    def test_jsx_comment_that_is_an_attribute_value_is_not_fixed(self) -> None:
        with self.assertRaises(Unfixable):
            fix(b"const a = <a x={/*c*/}>t</a>;\n", "tsx")

    def test_python_function_and_class_with_only_a_docstring_get_pass(self) -> None:
        self.assertEqual(fix(b'def f():\n    """d"""\n', "python"), b"def f():\n    pass\n")
        self.assertEqual(fix(b'class C:\n    "Doc C."\n', "python"), b"class C:\n    pass\n")
        self.assertEqual(fix(b'def f():\n    """d"""  # c\n', "python"), b"def f():\n    pass\n")

    def test_python_docstring_before_code_goes_with_its_line(self) -> None:
        self.assertEqual(fix(b'def f():\n    """d"""\n    return 1\n', "python"), b"def f():\n    return 1\n")

    def test_python_docstring_followed_by_code_on_the_same_line_drops_the_semicolon(self) -> None:
        self.assertEqual(fix(b'def f():\n    """d"""; x = 1\n', "python"), b"def f():\n    x = 1\n")

    def test_python_module_docstring_goes_unless_the_file_reads_doc(self) -> None:
        self.assertEqual(fix(b'"""Mod."""\nprint(1)\n', "python"), b"print(1)\n")
        self.assertEqual(fix(b'"""Mod."""\nprint(__doc__)\n', "python"), b'"""Mod."""\nprint(__doc__)\n')

    def test_shell_if_whose_only_content_is_a_comment_is_not_fixed(self) -> None:
        with self.assertRaises(Unfixable):
            fix(b"if true; then\n  # c\nfi\n", "bash")
        with self.assertRaises(Unfixable):
            fix(b"if true; then\n  echo\nelse # c\nfi\n", "bash")

    def test_shell_comment_after_other_statements_goes(self) -> None:
        self.assertEqual(fix(b"if true; then\n  echo\n  # c\nfi\n", "bash"), b"if true; then\n  echo\nfi\n")
        self.assertEqual(fix(b"echo a # c\n", "bash"), b"echo a\n")

    def test_sql_comment_inside_dollar_quotes_goes(self) -> None:
        self.assertEqual(fix(b"SELECT $$ -- c\n SELECT 1 $$;\n", "sql"), b"SELECT $$\n SELECT 1 $$;\n")

    def test_css_comment_goes(self) -> None:
        self.assertEqual(fix(b"a { color: red; /* c */ }\n", "css"), b"a { color: red; }\n")

    def test_css_comment_glued_on_both_sides_is_not_fixed(self) -> None:
        for source in (b".a/**/.b { x: 1 }\n", b"a { w: 1px/**/2px; }\n", b"a { b: url(/*x*/); }\n"):
            with self.subTest(source=source), self.assertRaises(Unfixable) as raised:
                fix(source, "css")
            self.assertIn("glued", str(raised.exception))

    def test_css_comment_glued_on_one_side_is_one_space(self) -> None:
        self.assertEqual(fix(b".a/**/ .b { x: 1 }\n", "css"), b".a .b { x: 1 }\n")
        self.assertEqual(fix(b".a /**/.b { x: 1 }\n", "css"), b".a .b { x: 1 }\n")

    def test_crlf_line_endings_are_kept(self) -> None:
        self.assertEqual(fix(b"x = 1\r\n# c\r\ny = 2\r\n", "python"), b"x = 1\r\ny = 2\r\n")
        self.assertEqual(fix(b"x = 1  # c\r\ny = 2\r\n", "python"), b"x = 1\r\ny = 2\r\n")

    def test_bom_is_kept(self) -> None:
        self.assertEqual(fix(b"\xef\xbb\xbf# c\nx = 1\n", "python"), b"\xef\xbb\xbfx = 1\n")

    def test_missing_final_line_break_is_kept(self) -> None:
        self.assertEqual(fix(b"x = 1\n# c", "python"), b"x = 1\n")
        self.assertEqual(fix(b"x = 1  # c", "python"), b"x = 1")

    def test_blank_lines_are_not_left_in_a_run_or_at_the_start(self) -> None:
        self.assertEqual(fix(b"a = 1\n\n# c\n\nb = 2\n", "python"), b"a = 1\n\nb = 2\n")
        self.assertEqual(fix(b"# c\n\nx = 1\n", "python"), b"x = 1\n")
        self.assertEqual(fix(b"x = 1\n# c\n\n\n\ny = 2\n", "python"), b"x = 1\n\ny = 2\n")

    def test_allowed_comments_are_kept(self) -> None:
        source = b"#!/usr/bin/env python\n# Copyright 2026 Example\n# ext: forced by the host\nx = 1  # c\n"

        self.assertEqual(fix(source, "python"), b"#!/usr/bin/env python\n# Copyright 2026 Example\n# ext: forced by the host\nx = 1\n")

    def test_file_with_parse_errors_that_stay_the_same_is_fixed(self) -> None:
        with self.assertRaises(Unfixable):
            fix(b"def f(:\n  pass\nx = 1  # c\n", "python")
        self.assertEqual(fix(b"const q = sql<T>`select 1`;\nconst r = a /* c */ + 1;\n", "tsx"),
                         b"const q = sql<T>`select 1`;\nconst r = a + 1;\n")

    def test_comment_inside_a_parse_error_is_not_fixed(self) -> None:
        with self.assertRaises(Unfixable) as raised:
            fix(b"const q = sql<T>`select 1`\nconst r = a /* c */ + 1 {\n", "tsx")
        self.assertIn("inside a parse error", str(raised.exception))

    def test_empty_blocks_are_reported_by_line(self) -> None:
        result = strip_source(b"try {\n  f();\n} catch (e) { /* c */ }\nfunction g() { /* d */ }\n", "javascript", PARSERS)

        self.assertEqual(result.source, b"try {\n  f();\n} catch (e) { }\nfunction g() { }\n")
        self.assertEqual(result.empty_blocks, (3, 4))

    def test_second_run_changes_nothing(self) -> None:
        once = fix(b"x = 1  # c\n# d\ny = 2\n", "python")

        self.assertEqual(strip_source(once, "python", PARSERS).source, once)
        self.assertEqual(strip_source(once, "python", PARSERS).removed, 0)


class FixCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.root = Path(self._dir.name).resolve()
        subprocess.run(["git", "-C", str(self.root), "init", "-q"], check=True)

    def tearDown(self) -> None:
        self._dir.cleanup()

    def write(self, name: str, data: bytes) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def run_cli(self, *arguments: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        previous = os.getcwd()
        os.chdir(self.root)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    status = bkf_cli.main(list(arguments))
                except SystemExit as exc:
                    status = exc.code
        finally:
            os.chdir(previous)
        return status, out.getvalue(), err.getvalue()

    def test_fix_removes_each_reported_comment_and_counts_them(self) -> None:
        self.write("a.py", b"x = 1  # c\n# d\n")
        self.write("b/c.js", b"function f() { /* e */ }\n")

        status, output, error = self.run_cli("comments", "--fix")

        self.assertEqual(status, 0)
        self.assertEqual(error, "")
        self.assertEqual(
            output,
            "fixed 3 comments in 2 files\nb/c.js:1: empty block\n",
        )
        self.assertEqual((self.root / "a.py").read_bytes(), b"x = 1\n")
        self.assertEqual((self.root / "b" / "c.js").read_bytes(), b"function f() { }\n")

    def test_fix_leaves_a_file_it_cannot_prove_and_exits_one(self) -> None:
        original = b"if true; then\n  # c\nfi\n"
        self.write("run.sh", original)
        self.write("ok.py", b"y = 1 # c\n")

        status, output, _ = self.run_cli("comments", "--fix")

        self.assertEqual(status, 1)
        self.assertEqual(
            output,
            "fixed 1 comment in 1 file\n"
            "run.sh: not fixed: line 2: the comment is the only content of a block\n",
        )
        self.assertEqual((self.root / "run.sh").read_bytes(), original)

    def test_fix_path_limits_the_files_changed(self) -> None:
        self.write("a.py", b"x = 1 # c\n")
        self.write("b.py", b"y = 1 # d\n")

        status, output, _ = self.run_cli("comments", "--fix", "a.py")

        self.assertEqual(status, 0)
        self.assertEqual((self.root / "a.py").read_bytes(), b"x = 1\n")
        self.assertEqual((self.root / "b.py").read_bytes(), b"y = 1 # d\n")

    def test_fix_keeps_the_executable_bit(self) -> None:
        path = self.write("run.py", b"# c\nprint(1)\n")
        os.chmod(path, 0o755)

        status, _, _ = self.run_cli("comments", "--fix")

        self.assertEqual(status, 0)
        self.assertEqual(path.read_bytes(), b"print(1)\n")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o755)

    def test_fix_with_no_findings_writes_nothing(self) -> None:
        path = self.write("a.py", b"x = 1\n")

        with mock.patch.object(comments_fix, "_replace") as replace:
            status, output, _ = self.run_cli("comments", "--fix")

        self.assertEqual(status, 0)
        self.assertEqual(output, "fixed 0 comments in 0 files\n")
        replace.assert_not_called()
        self.assertEqual(path.read_bytes(), b"x = 1\n")

    def test_second_fix_run_changes_nothing(self) -> None:
        self.write("a.py", b"x = 1  # c\n")
        self.run_cli("comments", "--fix")

        status, output, _ = self.run_cli("comments", "--fix")

        self.assertEqual(status, 0)
        self.assertEqual(output, "fixed 0 comments in 0 files\n")
        self.assertEqual((self.root / "a.py").read_bytes(), b"x = 1\n")

    def test_a_failed_proof_leaves_the_bytes_and_reports_the_file(self) -> None:
        original = b"x = 1  # c\ny = 2\n"
        path = self.write("a.py", original)

        def broken(out: bytes, item: object, language: str) -> bytes:
            return out[:item.start] + out[item.end:] + b"z = 3\n"

        with mock.patch.object(comments_fix, "_remove", broken):
            status, output, _ = self.run_cli("comments", "--fix")

        self.assertEqual(status, 1)
        self.assertIn("a.py: not fixed:", output)
        self.assertEqual(path.read_bytes(), original)

    def test_fix_with_summary_or_enforce_is_an_error(self) -> None:
        self.write("a.py", b"x = 1 # c\n")

        status, _, error = self.run_cli("comments", "--fix", "--summary")
        self.assertEqual(status, 2)
        self.assertIn("--fix takes no --summary and no --enforce", error)
        status, _, error = self.run_cli("comments", "--fix", "--enforce", "status")
        self.assertEqual(status, 2)
        self.assertIn("--fix takes no --summary and no --enforce", error)
        self.assertEqual((self.root / "a.py").read_bytes(), b"x = 1 # c\n")



class EslintAndTypeScriptDirectiveTests(unittest.TestCase):
    def test_the_directives_the_tools_read_stay(self) -> None:
        for source in (
            b"/* global process */\na;\n",
            b"/* globals URL, console: readonly */\na;\n",
            b"/* exported run */\na;\n",
            b"/*global a:writable,b*/\na;\n",
            b"// @ts-expect-error: the target is required\na;\n",
        ):
            with self.subTest(source=source):
                self.assertEqual(fix(source, "javascript"), source)

    def test_sentences_and_other_forms_go(self) -> None:
        for source in (
            b"/* global state lives here */\na;\n",
            b"// global process\na;\n",
            b"/* globals */\na;\n",
            b"/* exported by the barrel, not here */\na;\n",
            b"// @ts-expect-errors are bad\na;\n",
        ):
            with self.subTest(source=source):
                self.assertEqual(fix(source, "javascript"), b"a;\n")
        self.assertEqual(fix(b"a { } /* global process */\n", "css"), b"a { }\n")


class MergeDriverTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve() / "repo"
        self.root.mkdir()
        tooling = Path(bkf_comments.__file__).resolve().parent
        code = f"import sys; sys.path.insert(0, {str(tooling)!r}); import bkf_comments; sys.exit(bkf_comments.main(sys.argv[1:]))"
        driver = f"{shlex.quote(sys.executable)} -c {shlex.quote(code)} --merge-driver %O %A %B %P %L"
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "t")
        self.git("config", "user.email", "t@t")
        self.git("config", "merge.bkf-comments.driver", driver)
        (self.root / ".git" / "info" / "attributes").write_text("*.ts merge=bkf-comments\nkeep/** merge=text\n")

    def git(self, *arguments: str, check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(self.root), *arguments], check=check, capture_output=True, text=True)

    def write(self, name: str, text: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def merge(self, name: str, base: str, branch: str, main: str) -> tuple[int, str, str]:
        self.write(name, base)
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.git("checkout", "-qb", "work")
        self.write(name, branch)
        self.git("commit", "-qam", "branch")
        self.git("checkout", "-q", "main")
        self.write(name, main)
        self.git("commit", "-qam", "main")
        self.git("checkout", "-q", "work")
        merged = self.git("merge", "-q", "--no-edit", "main", check=False)
        return merged.returncode, (self.root / name).read_text(), merged.stderr

    BASE = "// why\nconst a = 1;\n// more\nconst b = 2;\n"
    BRANCH = "// why\nconst a = 10;\n// more, changed\nconst b = 2;\n"
    CLEAN = "const a = 1;\nconst b = 20;\n"

    def test_a_branch_with_comments_merges_a_cleaned_main(self) -> None:
        base = self.BASE.replace("// more\n", "const k = 0;\n// more\nconst l = 0;\n")
        branch = base.replace("a = 1", "a = 10").replace("// more", "// more, changed")
        main = "const a = 1;\nconst k = 0;\nconst l = 0;\nconst b = 20;\n"
        status, text, _ = self.merge("a.ts", base, branch, main)
        self.assertEqual(status, 0)
        self.assertEqual(text, "const a = 10;\nconst k = 0;\nconst l = 0;\nconst b = 20;\n")

    def test_a_real_conflict_stays_a_conflict(self) -> None:
        status, text, _ = self.merge("a.ts", self.BASE, self.BASE.replace("a = 1", "a = 5"), "const a = 7;\nconst b = 2;\n")
        self.assertEqual(status, 1)
        self.assertIn("<<<<<<< ours", text)
        self.assertNotIn("// why", text)

    def test_a_file_the_attributes_leave_out_is_merged_as_it_is(self) -> None:
        status, text, _ = self.merge("keep/a.ts", "// why\na;\n\nb;\n", "// why\na;\n\nbb;\n", "// because\na;\n\nb;\n")
        self.assertEqual(status, 0)
        self.assertEqual(text, "// because\na;\n\nbb;\n")

    def test_a_side_that_cannot_be_fixed_merges_the_three_as_they_are(self) -> None:
        broken = "const q = sql<T>`select 1`\nconst r = a /* c */ + 1 {\n"
        base = "// why\na;\n\nb;\n\n" + broken
        status, text, error = self.merge("a.ts", base, base.replace("b;", "bb;"), base.replace("// why", "// because"))
        self.assertEqual(status, 0)
        self.assertEqual(text, base.replace("b;", "bb;").replace("// why", "// because"))
        self.assertIn("merged with its comments", error)

    def test_other_options_are_refused(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(bkf_comments.main(["--merge-driver", "a", "b", "c", "d", "7", "--fix"]), 2)


if __name__ == "__main__":
    unittest.main()
