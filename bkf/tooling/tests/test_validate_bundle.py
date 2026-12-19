from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

TOOLING = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLING))
from bkf_common import SECTIONS  # noqa: E402
from validate_bundle import Validator  # noqa: E402

MAP = (
    '---\nbkf_version: "0.3"\ndescription: Root map for the test.\n---\n\n# Map\n\n'
    "## Member inventory\n\n"
    "<!-- BKF:GENERATED-MEMBER-INVENTORY:START -->\n"
    "| What it is | Document |\n| --- | --- |\n"
    "<!-- BKF:GENERATED-MEMBER-INVENTORY:END -->\n"
)


def findings(declaration: str | None) -> list[tuple[str, str, str]]:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "MAP.md").write_text(MAP, encoding="utf-8")
        if declaration is not None:
            (root / "bkf.json").write_text(declaration, encoding="utf-8")
        validator = Validator(root)
        validator.validate()
        return [
            (finding.severity, finding.code, finding.message)
            for finding in validator.findings
            if finding.code.startswith("BKF_JSON_")
        ]


def complete() -> dict:
    content = {name: {"off": "reason"} for name in SECTIONS}
    content["security"] = {"version": 1}
    return content


class DeclarationTests(unittest.TestCase):
    def test_a_missing_bkf_json_is_one_error_listing_all_sections(self) -> None:
        found = findings(None)
        self.assertEqual([code for _, code, _ in found], ["BKF_JSON_SECTION_MISSING"])
        self.assertEqual(found[0][0], "ERROR")
        for name in SECTIONS:
            self.assertIn(name, found[0][2])
        self.assertIn('{"off": "<reason>"}', found[0][2])

    def test_a_complete_declaration_has_no_findings(self) -> None:
        self.assertEqual(findings(json.dumps(complete())), [])

    def test_a_check_section_of_version_2_has_no_findings(self) -> None:
        content = complete()
        content["check"] = {
            "version": 2,
            "budgets": {"fast": 120, "full": 900},
            "tests": {"max_files": 10, "kinds": {"unit": {"files": ["app/**/*.test.ts"], "run": "pnpm test {files}"}}},
            "steps": {"unit": {"kind": "unit", "inputs": ["app"]},
                      "perf": {"run": "pnpm perf", "inputs": ["app"], "ci": True}},
        }
        self.assertEqual(findings(json.dumps(content)), [])

    def test_an_invalid_check_section_is_an_error_naming_its_key(self) -> None:
        content = complete()
        content["check"] = {"version": 2, "budgets": {"fast": 120}, "tests": {"max_files": 1, "kinds": {}},
                            "steps": {"perf": {"run": "pnpm perf", "inputs": ["app"]}}}
        found = findings(json.dumps(content))
        self.assertEqual([code for _, code, _ in found], ["BKF_JSON_SECTION_INVALID"])
        self.assertIn("check.budgets.full", found[0][2])

    def test_each_missing_section_is_one_error_saying_what_to_add(self) -> None:
        content = complete()
        del content["worktree"]
        del content["release"]
        found = findings(json.dumps(content))
        self.assertEqual([code for _, code, _ in found], ["BKF_JSON_SECTION_MISSING"] * 2)
        messages = [message for _, _, message in found]
        self.assertIn('"worktree" section', messages[0])
        self.assertIn('"release" section', messages[1])
        for message in messages:
            self.assertIn('{"off": "<reason>"}', message)

    def test_an_invalid_section_is_an_error_from_the_section_reader(self) -> None:
        content = complete()
        content["comments"] = {"off": "no", "paths": []}
        found = findings(json.dumps(content))
        self.assertEqual([code for _, code, _ in found], ["BKF_JSON_SECTION_INVALID"])
        self.assertEqual(found[0][0], "ERROR")
        self.assertIn("comments", found[0][2])

    def test_security_off_is_invalid(self) -> None:
        content = complete()
        content["security"] = {"off": "no env files"}
        self.assertEqual([code for _, code, _ in findings(json.dumps(content))], ["BKF_JSON_SECTION_INVALID"])

    def test_unreadable_json_is_invalid(self) -> None:
        self.assertEqual([code for _, code, _ in findings("{")], ["BKF_JSON_SECTION_INVALID"])

    def test_a_non_object_is_invalid(self) -> None:
        self.assertEqual([code for _, code, _ in findings("[]")], ["BKF_JSON_SECTION_INVALID"])


if __name__ == "__main__":
    unittest.main()
