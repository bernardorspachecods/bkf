from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


TOOLING = Path(__file__).resolve().parents[1]
VALIDATOR = TOOLING / "validate_bundle.py"
INVENTORY = TOOLING / "generate_inventory.py"
sys.path.insert(0, str(TOOLING))
from bkf_common import find_bundle_root  # noqa: E402
from bundle_declaration import write_declaration  # noqa: E402

MAP_TEXT = (
    "{front}# Bundle\n\n"
    "## Member inventory\n\n"
    "<!-- BKF:GENERATED-MEMBER-INVENTORY:START -->\n"
    "<!-- BKF:GENERATED-MEMBER-INVENTORY:END -->\n"
)
ROOT_FRONT = '---\nbkf_version: "0.3"\n---\n\n'
AREA_FRONT = "---\ndescription: Area holds its own guides and agent instructions.\n---\n\n"
FORMER_NESTED_FRONT = '---\ndescription: Former nested bundle.\nbkf_version: "0.2"\n---\n\n'


def document(description: str, body: str = "# Doc\n") -> str:
    return f"---\nbkf: document\ndescription: {description}\ntags: [test]\n---\n{body}"


def run(script: Path, *args: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *map(str, args)],
        check=False,
        capture_output=True,
        text=True,
    )


def build(root: Path, *, area_front: str = AREA_FRONT, area_body: str = "# Area\n") -> Path:
    area = root / "area"
    area.mkdir()
    (root / "MAP.md").write_text(MAP_TEXT.format(front=ROOT_FRONT), encoding="utf-8")
    write_declaration(root)
    (root / "outer.md").write_text(document("Outer document."), encoding="utf-8")
    (area / "MAP.md").write_text(MAP_TEXT.format(front=area_front), encoding="utf-8")
    (area / "AGENTS.md").write_text(document("Area agent entry."), encoding="utf-8")
    (area / "guide.md").write_text(document("Area guide.", area_body), encoding="utf-8")
    result = run(INVENTORY, "--write", root)
    assert result.returncode == 0, result.stderr
    return area


class BundleRemovedTests(unittest.TestCase):
    def test_inner_map_declaring_bkf_version_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build(root, area_front=FORMER_NESTED_FRONT)

            result = run(VALIDATOR, root)

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("ERROR NESTED_BUNDLE_REMOVED area/MAP.md", result.stdout)
        self.assertIn("bkf upgrade <bundle-root>", result.stdout)
        self.assertNotIn("MAP_FRONTMATTER", result.stdout)
        self.assertIn("Result: NONCONFORMANT", result.stdout)

    def test_area_map_with_only_description_is_valid(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build(root)

            result = run(VALIDATOR, root)

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("ERROR", result.stdout)

    def test_root_inventory_lists_area_map_as_a_child(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build(root)

            text = (root / "MAP.md").read_text(encoding="utf-8")

        self.assertIn("[MAP.md](/area/MAP.md)", text)
        self.assertIn("Area holds its own guides and agent instructions.", text)
        self.assertNotIn("/area/guide.md", text)
        self.assertNotIn("/area/AGENTS.md", text)
        self.assertIn("[outer.md](/outer.md)", text)

    def test_link_from_root_into_area_resolves(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build(root)
            (root / "outer.md").write_text(
                document("Outer document.", "# Outer\n\n[guide](/area/guide.md)\n"),
                encoding="utf-8",
            )
            passing = run(VALIDATOR, root)

            (root / "outer.md").write_text(
                document("Outer document.", "# Outer\n\n[guide](/area/nope.md)\n"),
                encoding="utf-8",
            )
            broken = run(VALIDATOR, root)

        self.assertEqual(passing.returncode, 0, passing.stdout)
        self.assertEqual(broken.returncode, 1, broken.stdout)
        self.assertIn("LINK_TARGET_MISSING outer.md", broken.stdout)

    def test_link_from_area_is_checked_from_the_bundle_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build(root, area_body="# Area\n\n[up](/outer.md)\n[gone](/missing.md)\n")

            result = run(VALIDATOR, root)

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("LINK_TARGET_MISSING area/guide.md", result.stdout)
        self.assertEqual(result.stdout.count("LINK_TARGET_MISSING"), 1, result.stdout)

    def test_linked_worktree_is_not_a_member_of_the_root_inventory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "MAP.md").write_text(MAP_TEXT.format(front=ROOT_FRONT), encoding="utf-8")
            write_declaration(root)
            (root / "outer.md").write_text(document("Outer document."), encoding="utf-8")
            self.assertEqual(run(INVENTORY, "--write", root).returncode, 0)
            copy = root / ".claude" / "worktrees" / "feature"
            copy.mkdir(parents=True)
            (copy / "MAP.md").write_text((root / "MAP.md").read_text(encoding="utf-8"), encoding="utf-8")
            (copy / "outer.md").write_text(document("Outer document."), encoding="utf-8")
            (copy / ".git").write_text("gitdir: /elsewhere/.git/worktrees/feature\n", encoding="utf-8")

            check = run(INVENTORY, root, "--check")
            validation = run(VALIDATOR, root)

            self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
            self.assertEqual(validation.returncode, 0, validation.stdout)
            self.assertNotIn("worktrees", (root / "MAP.md").read_text(encoding="utf-8"))

    def test_folder_with_a_git_directory_is_still_a_member(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "MAP.md").write_text(MAP_TEXT.format(front=ROOT_FRONT), encoding="utf-8")
            area = root / "area"
            (area / ".git").mkdir(parents=True)
            (area / "MAP.md").write_text(MAP_TEXT.format(front=AREA_FRONT), encoding="utf-8")
            self.assertEqual(run(INVENTORY, "--write", root).returncode, 0)

            self.assertIn("/area/MAP.md", (root / "MAP.md").read_text(encoding="utf-8"))


class BundleRootTests(unittest.TestCase):
    def test_find_bundle_root_climbs_to_the_topmost_bundle_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            outer = Path(directory) / "outer"
            deep = outer / "one" / "two"
            deep.mkdir(parents=True)
            (outer / "MAP.md").write_text(MAP_TEXT.format(front=ROOT_FRONT), encoding="utf-8")
            (outer / "one" / "MAP.md").write_text(MAP_TEXT.format(front=AREA_FRONT), encoding="utf-8")

            self.assertEqual(find_bundle_root(deep), outer)
            self.assertEqual(find_bundle_root(outer), outer)

    def test_find_bundle_root_stops_at_the_git_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "MAP.md").write_text(MAP_TEXT.format(front=ROOT_FRONT), encoding="utf-8")
            checkout = base / "checkout"
            (checkout / ".git").mkdir(parents=True)
            (checkout / "MAP.md").write_text(MAP_TEXT.format(front=AREA_FRONT), encoding="utf-8")

            self.assertIsNone(find_bundle_root(checkout))

    def test_worktree_inside_checkout_is_its_own_bundle_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory) / "checkout"
            (checkout / ".git").mkdir(parents=True)
            (checkout / "MAP.md").write_text(MAP_TEXT.format(front=ROOT_FRONT), encoding="utf-8")
            worktree = checkout / ".claude" / "worktrees" / "w"
            worktree.mkdir(parents=True)
            (worktree / ".git").write_text("gitdir: /elsewhere\n", encoding="utf-8")
            (worktree / "MAP.md").write_text(MAP_TEXT.format(front=ROOT_FRONT), encoding="utf-8")

            self.assertEqual(find_bundle_root(worktree / "area"), worktree)


if __name__ == "__main__":
    unittest.main()
