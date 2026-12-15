from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from bundle_declaration import write_declaration


TOOLING = Path(__file__).resolve().parents[1]
CLI = TOOLING / "bkf_cli.py"
sys.path.insert(0, str(TOOLING))
_SEARCH_CACHE = tempfile.TemporaryDirectory()
from validate_bundle import SUPPORTED_VERSION


VERSION = f"{SUPPORTED_VERSION[0]}.{SUPPORTED_VERSION[1]}"
ROOT_MAP = (
    f'---\nbkf_version: "{VERSION}"\ndescription: Test bundle.\n---\n\n# Bundle\n\n'
    "## Member inventory\n\n"
    "<!-- BKF:GENERATED-MEMBER-INVENTORY:START -->\n"
    "<!-- BKF:GENERATED-MEMBER-INVENTORY:END -->\n"
)
TARGET = (
    "## History — reliability\n\n## Notes\n\n## Notes\n\n## Notes 1\n\n## Café\n\n## Set up\n\n"
    "Intro <a id=\"anchor-x\"></a> text.\n\n<div id=\"block\">\n\nbox\n\n</div>\n\n"
    "<a name=\"legacy\">old</a>\n\n"
    "`<a id=\"in-code-span\"></a>`\n\n```\n<a id=\"in-fence\"></a>\n```\n\n"
    "<!-- <a id=\"in-comment\"></a> -->\n\n<span data-id=\"in-data\"></span>\n"
)


def bkf(*arguments: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), *map(str, arguments)],
        cwd=TOOLING,
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "BKF_SEARCH_CACHE": _SEARCH_CACHE.name},
    )


def document(body: str) -> str:
    return f"---\nbkf: document\ndescription: A test document.\ntags: [test]\n---\n\n{body}"


def make_bundle(root: Path, files: dict[str, str]) -> None:
    write_declaration(root)
    (root / "MAP.md").write_text(ROOT_MAP, encoding="utf-8")
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    result = bkf("inventory", "--write", root)
    assert result.returncode == 0, result.stdout + result.stderr


def validate(files: dict[str, str], after: dict[str, bytes] | None = None) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        make_bundle(root, {"target.md": document(TARGET), **files})
        for name, data in (after or {}).items():
            (root / name).write_bytes(data)
        return bkf("validate", root)


def linking(*links: str) -> dict[str, str]:
    return {"linking.md": document("\n\n".join(links) + "\n")}


class ValidFragmentTests(unittest.TestCase):
    def test_bkf_github_repeat_and_encoded_slugs_are_valid(self) -> None:
        result = validate(linking("[a](/target.md#history-reliability)", "[b](/target.md#history--reliability)",
                                  "[c](/target.md#notes-1)", "[d](/target.md#caf%C3%A9)", "[e](/target.md#set-up)",
                                  "[f](/target.md#notes-1-1)"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_html_ids_and_anchor_names_are_valid(self) -> None:
        result = validate(linking("[a](/target.md#anchor-x)", "[b](/target.md#block)", "[c](/target.md#legacy)"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_decomposed_heading_matches_the_nfc_fragment_and_the_decomposed_encoding(self) -> None:
        result = validate({
            "target.md": document("## Café menu\n"),
            "linking.md": document("[a](/target.md#caf%C3%A9-menu) [b](/target.md#cafe%CC%81-menu)\n"),
        })
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_empty_fragment_non_markdown_and_external_targets_are_not_checked(self) -> None:
        result = validate({
            **linking("[a](/target.md#)", "[b](/data.txt#nope)", "[c](https://example.com/x.md#nope)",
                      "[d](/target.md)"),
            "data.txt": "plain\n",
        })
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("LINK_ANCHOR_MISSING", result.stdout)

    def test_paths_in_code_are_not_checked(self) -> None:
        result = validate(linking("`[x](/target.md#nope)`", "```\n[y](/target.md#nope)\n```"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("LINK_ANCHOR_MISSING", result.stdout)

    def test_a_broken_frontmatter_target_is_matched_as_whole_text(self) -> None:
        result = validate(
            {"linking.md": document("[a](/broken.md#heading) [b](/broken.md#nope)\n")},
            after={"broken.md": b"---\n: [ not yaml\n---\n\n## Heading\n"},
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("LINK_ANCHOR_MISSING linking.md", result.stdout)
        self.assertEqual(result.stdout.count("LINK_ANCHOR_MISSING linking.md"), 1, result.stdout)

    def test_an_unreadable_target_is_skipped_without_a_traceback(self) -> None:
        result = validate(
            linking("[a](/bad.md#heading)"),
            after={"bad.md": b"\xff\xfe\x00 not utf-8\n"},
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("LINK_ANCHOR_MISSING", result.stdout)


class MissingFragmentTests(unittest.TestCase):
    def test_missing_anchors_are_errors_on_the_linking_file(self) -> None:
        for fragment in ("nope", "in-code-span", "in-fence", "in-comment", "in-data", "notes-2"):
            with self.subTest(fragment=fragment):
                result = validate(linking(f"[x](/target.md#{fragment})"))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("LINK_ANCHOR_MISSING linking.md", result.stdout)

    def test_a_fragment_only_link_is_checked_against_its_own_document(self) -> None:
        result = validate({"linking.md": document("## Here\n\n[a](#here) [b](#there)\n")})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("LINK_ANCHOR_MISSING linking.md", result.stdout)
        self.assertEqual(result.stdout.count("LINK_ANCHOR_MISSING linking.md"), 1, result.stdout)

    def test_a_path_error_is_not_also_an_anchor_error(self) -> None:
        result = validate(linking("[x](/missing.md#nope)"))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("LINK_TARGET_MISSING linking.md", result.stdout)
        self.assertNotIn("LINK_ANCHOR_MISSING", result.stdout)

    def test_a_notes_target_is_reported_only_as_linked_notes(self) -> None:
        result = validate({
            "notes2.md": "mine\n",
            "linking.md": document("[x](/notes2.md#todo)\n"),
        })
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("NOTES_LINKED linking.md", result.stdout)
        self.assertNotIn("LINK_ANCHOR_MISSING", result.stdout)

    def test_case_is_significant(self) -> None:
        result = validate(linking("[x](/target.md#Set-up)"))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("LINK_ANCHOR_MISSING linking.md", result.stdout)


class NavigationMapTests(unittest.TestCase):
    NAV = (
        "## Navigation map\n\n| Looking for | Where |\n| --- | --- |\n"
        "| Setup | [setup](#set-up) |\n| Broken | [broken](#missing) |\n\n"
        "## Set up\n\nText.\n"
    )

    def test_a_fragment_only_link_in_the_second_cell_keeps_only_the_stale_warning(self) -> None:
        result = validate({"nav.md": document(self.NAV)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("LINK_ANCHOR_MISSING", result.stdout)
        self.assertIn("NAVIGATION_MAP_STALE nav.md", result.stdout)

    def test_the_same_dead_fragment_elsewhere_in_the_document_is_an_error(self) -> None:
        result = validate({"nav.md": document(self.NAV + "\nSee [again](#missing).\n")})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("LINK_ANCHOR_MISSING nav.md", result.stdout)
        self.assertEqual(result.stdout.count("LINK_ANCHOR_MISSING nav.md"), 1, result.stdout)

    def test_first_column_and_path_links_in_a_map_row_are_checked(self) -> None:
        nav = (
            "## Navigation map\n\n| Looking for | Where |\n| --- | --- |\n"
            "| [dead](#missing) | [setup](#set-up) |\n| Other | [other](/target.md#nope) |\n\n"
            "## Set up\n\nText.\n"
        )
        result = validate({"nav.md": document(nav)})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count("LINK_ANCHOR_MISSING nav.md"), 2, result.stdout)

    def test_feedback_and_ideas_map_rows_are_checked(self) -> None:
        for name, profile in (("feedback.md", "feedback"), ("ideas.md", "ideas")):
            with self.subTest(name=name):
                text = f"---\nbkf: {profile}\ndescription: A log.\n---\n\n{self.NAV}"
                result = validate({name: text})
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(f"LINK_ANCHOR_MISSING {name}", result.stdout)

    def test_a_map_navigation_table_is_checked(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_bundle(root, {"target.md": document(TARGET)})
            with (root / "MAP.md").open("a", encoding="utf-8") as handle:
                handle.write("\n## Navigation map\n\n| Looking for | Where |\n| --- | --- |\n| Broken | [x](#missing) |\n")
            result = bkf("validate", root)

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("LINK_ANCHOR_MISSING MAP.md", result.stdout)


class ReviewCaseTests(unittest.TestCase):
    NAV_ROW = "| Setup | [S](#set-up) |\n| Other | [x](#set-up) |\n\n## Set up\n\nText.\n"

    def test_a_reference_link_after_a_navigation_row_is_still_checked(self) -> None:
        nav = "## Navigation map\n\n| Looking for | Where |\n| --- | --- |\n| Setup | [S](#set-up) [x][r] |\n\n## Set up\n\nText.\n\n[r]: /missing.md\n"
        result = validate({"nav.md": document(nav)})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("LINK_TARGET_MISSING nav.md", result.stdout)

    def test_a_pipe_in_a_code_span_in_a_navigation_row_is_still_conformant(self) -> None:
        nav = "## Navigation map\n\n| Looking for | Where |\n| --- | --- |\n| Setup | [S](#set-up) `[x](/missing.md) | z` |\n\n## Set up\n\nText.\n"
        result = validate({"nav.md": document(nav)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_malformed_percent_escape_in_a_second_cell_keeps_only_the_warning(self) -> None:
        nav = "## Navigation map\n\n| Looking for | Where |\n| --- | --- |\n| Bad | [x](#%zz) |\n\n## Set up\n\nText.\n"
        result = validate({"nav.md": document(nav)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("LINK_ANCHOR_MISSING", result.stdout)
        self.assertIn("NAVIGATION_MAP_STALE nav.md", result.stdout)

    def test_an_invalid_utf8_fragment_is_an_error(self) -> None:
        result = validate(linking("[x](/target.md#%FF)"))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("LINK_ANCHOR_MISSING linking.md", result.stdout)

    def test_untracked_markdown_targets_are_anchored(self) -> None:
        plain = "# Plain\n\n## Sec\n"
        ok = validate({"plain.md": plain, "linking.md": document("[a](/plain.md#sec)\n")})
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        bad = validate({"plain.md": plain, "linking.md": document("[a](/plain.md#nope)\n")})
        self.assertEqual(bad.returncode, 1, bad.stdout + bad.stderr)
        self.assertIn("LINK_ANCHOR_MISSING linking.md", bad.stdout)

    def test_a_dead_fragment_in_an_untracked_source_is_not_reported(self) -> None:
        result = validate({"plain.md": "[x](/target.md#nope)\n"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("LINK_ANCHOR_MISSING", result.stdout)

    def test_area_links_resolve_from_the_bundle_root(self) -> None:
        area_map = (
            "---\ndescription: Area.\n---\n\n# Inner\n\n## Member inventory\n\n"
            "<!-- BKF:GENERATED-MEMBER-INVENTORY:START -->\n<!-- BKF:GENERATED-MEMBER-INVENTORY:END -->\n"
        )
        inner = "---\nbkf: document\ndescription: Inner.\ntags: [test]\n---\n\n## Deep\n"
        outer = document("[a](/sub/inner.md#deep) [b](/sub/inner.md#nope)\n")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_bundle(root, {"target.md": document(TARGET), "linking.md": outer})
            (root / "sub").mkdir()
            (root / "sub" / "MAP.md").write_text(area_map, encoding="utf-8")
            (root / "sub" / "inner.md").write_text(inner, encoding="utf-8")
            (root / "sub" / "back.md").write_text(document("[c](/target.md#set-up) [d](/target.md#nope2)\n"), encoding="utf-8")
            result = bkf("validate", root)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("LINK_ANCHOR_MISSING linking.md", result.stdout)
        self.assertIn("LINK_ANCHOR_MISSING sub/back.md", result.stdout)
        self.assertEqual(result.stdout.count("LINK_ANCHOR_MISSING"), 2, result.stdout)

    def test_github_slugs_of_rendered_headings(self) -> None:
        body = (
            "## Set up — [the guide](/target.md)\n\n"
            "## Set up — *now*\n\n"
            "## Use `bkf` — now\n\n"
            "## set_up — now\n\n"
            "## Hi! — there\n\n"
            "Setext — title\n---\n"
        )
        cases = {
            "set-up--the-guide": "heading with a link",
            "set-up--now": "heading with emphasis",
            "use-bkf--now": "heading with code",
            "set_up--now": "heading with an underscore",
            "hi--there": "heading with punctuation",
            "setext--title": "setext heading",
        }
        for fragment, label in cases.items():
            with self.subTest(label=label):
                result = validate({
                    "heads.md": document(body),
                    "linking.md": document(f"[x](/heads.md#{fragment})\n"),
                })
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("LINK_ANCHOR_MISSING", result.stdout)

    def test_name_on_an_element_other_than_a_is_not_an_anchor(self) -> None:
        result = validate({
            "div.md": document('<div name="nm">box</div>\n'),
            "linking.md": document("[x](/div.md#nm)\n"),
        })
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("LINK_ANCHOR_MISSING linking.md", result.stdout)

    def test_a_dead_path_fragment_in_map_md_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_bundle(root, {"target.md": document(TARGET)})
            with (root / "MAP.md").open("a", encoding="utf-8") as handle:
                handle.write("\n[x](/target.md#nope)\n")
            result = bkf("validate", root)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("LINK_ANCHOR_MISSING MAP.md", result.stdout)


if __name__ == "__main__":
    unittest.main()
