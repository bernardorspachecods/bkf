from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


TOOLING = Path(__file__).resolve().parents[1]
VALIDATOR = TOOLING / "validate_bundle.py"
LIMIT = 160


def validate(*entries: tuple[str, str]) -> str:
    """Validate a bundle whose root map lists the given (file name, rest of the line) artifact references."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        lines = []
        for name, rest in entries:
            (root / name).write_text("content\n", encoding="utf-8")
            lines.append(f"- [{name}](/{name}){rest}\n")
        (root / "MAP.md").write_text(
            '---\nbkf_version: "0.2"\ndescription: Root map for the test.\n---\n\n# Map\n\n'
            "## Member inventory\n\n"
            "<!-- BKF:GENERATED-MEMBER-INVENTORY:START -->\n"
            "| What it is | Document |\n| --- | --- |\n"
            "<!-- BKF:GENERATED-MEMBER-INVENTORY:END -->\n\n"
            "## Artifact references\n\n" + "".join(lines),
            encoding="utf-8",
        )
        result = subprocess.run(
            [sys.executable, str(VALIDATOR), str(root)], check=False, capture_output=True, text=True
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout


class MapArtifactTests(unittest.TestCase):
    def test_explanation_at_the_limit_does_not_warn(self) -> None:
        self.assertNotIn("MAP_ARTIFACT_LONG", validate(("tool.py", " — " + "a" * LIMIT)))

    def test_explanation_over_the_limit_warns(self) -> None:
        output = validate(("tool.py", " — " + "a" * (LIMIT + 1)))

        self.assertIn("WARNING MAP_ARTIFACT_LONG MAP.md: 1 artifact reference", output)
        self.assertIn("/tool.py", output)

    def test_code_spans_count_toward_the_length(self) -> None:
        self.assertIn("MAP_ARTIFACT_LONG", validate(("tool.py", " — `" + "a" * (LIMIT + 1) + "`")))

    def test_text_wrapped_over_lines_counts_toward_the_length(self) -> None:
        self.assertIn("MAP_ARTIFACT_LONG", validate(("tool.py", " — " + "a" * 80 + "\n  " + "b" * 80)))

    def test_link_text_does_not_count_toward_the_length(self) -> None:
        name = "n" * 100 + ".py"

        self.assertNotIn("MAP_ARTIFACT_LONG", validate((name, " — " + "a" * LIMIT)))

    def test_each_map_gets_one_warning_for_all_its_long_entries(self) -> None:
        long = " — " + "a" * (LIMIT + 1)
        output = validate(*((f"tool{index}.py", long) for index in range(5)), ("short.py", " — Short."))

        self.assertEqual(output.count("MAP_ARTIFACT_LONG"), 1)
        self.assertIn("5 artifact references", output)
        self.assertNotIn("/short.py", output)

    def test_test_files_warn(self) -> None:
        for name in ("a.test.mjs", "a.spec.ts", "a.db.test.ts", "test_a.py", "a_test.go"):
            with self.subTest(name=name):
                output = validate((name, " — Covers a."))

                self.assertIn("WARNING MAP_ARTIFACT_TEST MAP.md: 1 artifact reference", output)
                self.assertIn(f"/{name}", output)

    def test_names_that_only_mention_test_do_not_warn(self) -> None:
        for name in ("test-run.mjs", "latest.py", "contest.py", "testing.py"):
            with self.subTest(name=name):
                self.assertNotIn("MAP_ARTIFACT_TEST", validate((name, " — A script.")))


if __name__ == "__main__":
    unittest.main()
