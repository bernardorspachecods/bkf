from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


TOOLING = Path(__file__).resolve().parents[1]
CLI = TOOLING / "bkf_cli.py"
sys.path.insert(0, str(TOOLING))
import orient


def map_text(*, root: bool = False, description: str = "An area map.") -> str:
    front = (
        f'bkf_version: "0.3"\ndescription: {description}\n'
        if root
        else f"description: {description}\n"
    )
    return (
        f"---\n{front}---\n\n# Map\n\n## Member inventory\n\n"
        "<!-- BKF:GENERATED-MEMBER-INVENTORY:START -->\n"
        "<!-- BKF:GENERATED-MEMBER-INVENTORY:END -->\n"
    )


def document(name: str, description: str) -> str:
    return f"---\nbkf: document\ndescription: {description}\ntags: [test]\n---\n\n# {name}\n"


def run(*args: object, delegated: bool = False) -> subprocess.CompletedProcess[str]:
    environ = {name: value for name, value in os.environ.items() if name != "BKF_DELEGATED"}
    if delegated:
        environ["BKF_DELEGATED"] = "1"
    return subprocess.run(
        [sys.executable, str(CLI), "orient", *map(str, args)],
        cwd=TOOLING,
        check=False,
        capture_output=True,
        text=True,
        env=environ,
    )


class OrientTests(unittest.TestCase):
    def test_linked_worktree_orients_from_its_own_bundle_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory) / "checkout"
            (checkout / ".git").mkdir(parents=True)
            (checkout / "MAP.md").write_text(map_text(root=True, description="Outer bundle."), encoding="utf-8")
            (checkout / "outer.md").write_text(document("Outer", "Outer guide."), encoding="utf-8")
            worktree = checkout / ".claude" / "worktrees" / "feature"
            library = worktree / "library"
            library.mkdir(parents=True)
            (worktree / ".git").write_text("gitdir: /elsewhere/.git/worktrees/feature\n", encoding="utf-8")
            (worktree / "MAP.md").write_text(map_text(root=True, description="Worktree bundle."), encoding="utf-8")
            (library / "guide.md").write_text(document("Guide", "Worktree guide."), encoding="utf-8")

            result = run("--cwd", worktree)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("orientation (from .)", result.stdout)
        self.assertIn("/MAP.md\n  /library/guide.md  Worktree guide.", result.stdout)
        self.assertNotIn("Outer bundle.", result.stdout)
        self.assertNotIn("outer.md", result.stdout)

    def test_root_cwd_prints_root_map_and_inventory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "MAP.md").write_text(map_text(root=True), encoding="utf-8")
            (root / "guide.md").write_text(document("Guide", "A guide."), encoding="utf-8")

            result = run("--cwd", root)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("orientation (from .)", result.stdout)
        self.assertIn("/MAP.md\n  /guide.md  A guide.", result.stdout)
        self.assertNotIn("bkf validate:", result.stdout)
        self.assertTrue(result.stdout.endswith('bkf search "<keywords>" (ranked passages; bkf search --help).\n'))

    def test_document_rule_comes_before_the_maps_and_survives_the_size_cap(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "MAP.md").write_text(map_text(root=True), encoding="utf-8")
            for index in range(100):
                (root / f"guide-{index:03}.md").write_text(document(f"Guide {index}", "word " * 30), encoding="utf-8")

            result = run("--cwd", root)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("more rows, read /MAP.md", result.stdout)
        lines = result.stdout.splitlines()
        self.assertTrue(lines[1].startswith("documents: "), lines[1])
        self.assertIn("repo-maintenance skill", lines[1])
        self.assertEqual(lines[2], "/MAP.md")

    def test_the_check_rule_is_shown_only_where_checks_are_declared_and_to_no_delegated_agent(self) -> None:
        section = {"check": {"version": 1, "steps": {"app": {"run": "true", "inputs": ["app"]}}}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "MAP.md").write_text(map_text(root=True), encoding="utf-8")
            without = run("--cwd", root).stdout
            (root / "bkf.json").write_text(json.dumps(section), encoding="utf-8")
            declared = run("--cwd", root).stdout
            delegated = run("--cwd", root, delegated=True).stdout

        self.assertNotIn("checks: ", without)
        self.assertIn("\nchecks: run `bkf check` once", declared)
        self.assertNotIn("checks: ", delegated)

    def test_document_rule_is_one_short_line(self) -> None:
        rule = orient.document_rule()
        self.assertNotIn("\n", rule)
        self.assertLess(len(rule), 600)

    def test_nested_area_cwd_prints_map_chain(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            area = root / "area"
            area.mkdir()
            (root / "MAP.md").write_text(map_text(root=True), encoding="utf-8")
            (area / "MAP.md").write_text(map_text(description="Area guides."), encoding="utf-8")
            (area / "guide.md").write_text(document("Guide", "A local guide."), encoding="utf-8")

            result = run("--cwd", area)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("/MAP.md\n", result.stdout)
        self.assertIn("/area/MAP.md\n  /area/guide.md  A local guide.", result.stdout)

    def test_area_cwd_includes_root_and_area_maps(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inner = root / "bundle"
            inner.mkdir()
            (root / "MAP.md").write_text(map_text(root=True, description="Outer bundle."), encoding="utf-8")
            (inner / "MAP.md").write_text(map_text(description="Inner bundle."), encoding="utf-8")
            (inner / "guide.md").write_text(document("Guide", "Inner guide."), encoding="utf-8")

            result = run("--cwd", inner)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("orientation (from bundle)", result.stdout)
        self.assertIn(
            "/MAP.md\n  /bundle/MAP.md  Inner bundle.\n/bundle/MAP.md\n  /bundle/guide.md  Inner guide.",
            result.stdout,
        )

    def test_cwd_outside_bundle_is_empty(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            outside = Path(directory)
            result = run("--cwd", outside)

        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")

    def test_output_stays_under_size_cap_and_reports_omitted_rows(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "MAP.md").write_text(map_text(root=True), encoding="utf-8")
            for index in range(100):
                (root / f"guide-{index:03}.md").write_text(
                    document(f"Guide {index}", f"Description {index} " + "word " * 30),
                    encoding="utf-8",
                )

            result = run("--cwd", root)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(len(result.stdout), 6000)
        self.assertRegex(result.stdout, r"  \.\.\. \d+ more rows, read /MAP\.md")

    def test_orient_is_listed_as_a_py_module(self) -> None:
        pyproject = (TOOLING / "pyproject.toml").read_text(encoding="utf-8")
        module_list = pyproject.split("py-modules = [", 1)[1].split("]", 1)[0]
        self.assertIn('"orient"', module_list)

    def test_orient_does_not_import_signal(self) -> None:
        source = (TOOLING / "orient.py").read_text(encoding="utf-8")
        self.assertNotRegex(source, r"(?m)^\s*(?:import\s+signal|from\s+signal\s+import)")

    def test_stdout_without_reconfigure_is_supported(self) -> None:
        class PlainStream:
            def __init__(self) -> None:
                self.output = ""

            def write(self, value: str) -> int:
                self.output += value
                return len(value)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "MAP.md").write_text(map_text(root=True), encoding="utf-8")
            stream = PlainStream()
            with patch.object(sys, "stdout", stream):
                result = orient.main(["--cwd", str(root)])

        self.assertEqual(result, 0)
        self.assertIn("/MAP.md", stream.output)

    def test_broken_map_reports_failure_without_blocking(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "MAP.md").write_text(map_text(root=True), encoding="utf-8")
            (root / "broken.md").write_text("---\nbkf: [bad\n---\n", encoding="utf-8")

            result = run("--cwd", root)

        self.assertEqual(result.returncode, 0)
        self.assertIn('"systemMessage"', result.stdout)
        self.assertIn("bkf hook orient failed", result.stdout)
        self.assertIn("bkf hook orient failed", result.stderr)

    def test_debug_failure_keeps_stderr_and_exit_one(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "MAP.md").write_text(map_text(root=True), encoding="utf-8")
            (root / "broken.md").write_text("---\nbkf: [bad\n---\n", encoding="utf-8")

            result = run("--cwd", root, "--debug")

        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("bkf orient:", result.stderr)


def git(cwd: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", *arguments],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def make_repository(directory: Path, files: dict[str, str]) -> Path:
    repository = directory / "checkout"
    repository.mkdir()
    git(repository, "init", "-q", "-b", "main")
    for name, content in files.items():
        (repository / name).parent.mkdir(parents=True, exist_ok=True)
        (repository / name).write_text(content, encoding="utf-8")
    git(repository, "add", "-A")
    git(repository, "commit", "-q", "-m", "initial")
    return repository


WORKTREE_PREFIX = "worktree: this session runs in the linked worktree "
LANDING_LINE = (TOOLING / "landing_rule.txt").read_text(encoding="utf-8").strip()


class LandingTests(unittest.TestCase):
    def test_landing_line_in_bundle_in_main_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkout = make_repository(Path(directory), {"MAP.md": map_text(root=True), "guide.md": document("Guide", "A guide.")})
            result = run("--cwd", checkout)

        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], "orientation (from .)")
        self.assertEqual(lines[1], LANDING_LINE)
        self.assertIn("bkf merge", LANDING_LINE)
        self.assertIn("never a rebase", LANDING_LINE)
        self.assertIn("bkf merge --close", LANDING_LINE)
        self.assertIn("bkf prune", LANDING_LINE)

    def test_landing_line_outside_bundle_in_main_checkout_is_the_only_line(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkout = make_repository(Path(directory), {"README.md": "no bundle here\n"})
            result = run("--cwd", checkout)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, LANDING_LINE + "\n")

    def test_landing_line_is_absent_for_a_delegated_agent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            bundle = make_repository(base, {"MAP.md": map_text(root=True)})
            (base / "plain").mkdir()
            plain = make_repository(base / "plain", {"README.md": "x\n"})
            bundle_result = run("--cwd", bundle, delegated=True)
            plain_result = run("--cwd", plain, delegated=True)

        self.assertEqual(bundle_result.returncode, 0, bundle_result.stderr)
        self.assertNotIn(LANDING_LINE, bundle_result.stdout)
        self.assertEqual(plain_result.returncode, 0, plain_result.stderr)
        self.assertEqual(plain_result.stdout, "")

    def test_subagent_output_has_no_landing_line(self) -> None:
        import hook_events

        with tempfile.TemporaryDirectory() as directory:
            checkout = make_repository(Path(directory), {"MAP.md": map_text(root=True)})
            output = hook_events.orient_hook({"hook_event_name": "SubagentStart", "cwd": str(checkout)})

        self.assertEqual(output["hookSpecificOutput"]["additionalContext"], orient.document_rule())
        self.assertNotIn(LANDING_LINE, json.dumps(output))


class LinkedWorktreeTests(unittest.TestCase):
    def test_linked_worktree_inside_bundle_prints_line_after_header(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            checkout = make_repository(
                base,
                {"MAP.md": map_text(root=True, description="Bundle."), "guide.md": document("Guide", "A guide.")},
            )
            worktree = base / "feature"
            git(checkout, "worktree", "add", "-q", "-b", "feature", str(worktree))

            result = run("--cwd", worktree)

        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], "orientation (from .)")
        self.assertTrue(lines[1].startswith(WORKTREE_PREFIX), result.stdout)
        self.assertIn(f"linked worktree {worktree.resolve()} on branch feature; ", lines[1])
        self.assertIn(f"(the repository's main checkout is {checkout.resolve()}; do not work there). ", lines[1])
        self.assertTrue(lines[1].endswith("Units of a plan get their own worktree from bkf unit worktree."))
        self.assertIn("/MAP.md\n  /guide.md  A guide.", result.stdout)

    def test_linked_worktree_outside_bundle_prints_only_the_line(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            checkout = make_repository(base, {"README.md": "no bundle here\n"})
            worktree = base / "feature"
            git(checkout, "worktree", "add", "-q", "-b", "feature", str(worktree))

            result = run("--cwd", worktree)

        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 2, result.stdout)
        self.assertTrue(lines[0].startswith(WORKTREE_PREFIX), result.stdout)
        self.assertEqual(lines[1], LANDING_LINE)
        self.assertIn(f"linked worktree {worktree.resolve()} on branch feature; ", result.stdout)
        self.assertNotIn("orientation", result.stdout)
        self.assertNotIn("documents:", result.stdout)
        self.assertNotIn("bkf search", result.stdout)

    def test_detached_linked_worktree_names_the_commit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            checkout = make_repository(base, {"MAP.md": map_text(root=True)})
            worktree = base / "detached"
            git(checkout, "worktree", "add", "-q", "--detach", str(worktree))
            short = git(checkout, "rev-parse", "--short", "HEAD")

            result = run("--cwd", worktree)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"linked worktree {worktree.resolve()} on a detached HEAD at {short}; ", result.stdout)
        self.assertNotIn(" on branch ", result.stdout)

    def test_main_checkout_and_its_subfolder_print_no_line(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkout = make_repository(
                Path(directory),
                {"MAP.md": map_text(root=True), "area/MAP.md": map_text(description="Area."), "area/guide.md": document("Guide", "A guide.")},
            )

            root_result = run("--cwd", checkout)
            subfolder_result = run("--cwd", checkout / "area")

        for result in (root_result, subfolder_result):
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("worktree:", result.stdout)
            self.assertNotIn(WORKTREE_PREFIX, result.stdout)
        self.assertTrue(subfolder_result.stdout.startswith("orientation (from area)\n"), subfolder_result.stdout)

    def test_folder_outside_git_prints_no_line(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            result = run("--cwd", directory)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")


OPEN_SECTION = {
    "version": 1,
    "targets": {
        "web": {"run": "pnpm dev", "shows": "this checkout's Hub", "kind": "server", "ready": "(?P<url>http://\\S+)"},
        "install": {"run": "scripts/install.sh", "shows": "the release build", "kind": "task"},
    },
}
OPEN_LINE = (
    "open: when the user asks to open, see or install the app, run bkf open <target>: "
    "web (this checkout's Hub), install (the release build); bkf open lists them"
)


class OpenLineTests(unittest.TestCase):
    def orient(self, declaration: dict | None, *, delegated: bool = False) -> list[str]:
        with tempfile.TemporaryDirectory() as directory:
            files = {"MAP.md": map_text(root=True)}
            if declaration is not None:
                files["bkf.json"] = json.dumps(declaration)
            checkout = make_repository(Path(directory), files)
            result = run("--cwd", checkout, delegated=delegated)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("systemMessage", result.stdout)
        return result.stdout.splitlines()

    def test_a_declared_section_names_its_targets_after_the_landing_line(self) -> None:
        lines = self.orient({"open": OPEN_SECTION})
        self.assertEqual(lines[1], LANDING_LINE)
        self.assertEqual(lines[2], OPEN_LINE)

    def test_an_absent_off_or_broken_section_or_a_delegated_agent_gets_no_line(self) -> None:
        broken = {"version": 1, "targets": {"web": {"run": "x", "shows": "y", "kind": "server"}}}
        cases = {
            "no bkf.json": (None, False),
            "absent": ({"check": {"off": "none"}}, False),
            "off": ({"open": {"off": "no app"}}, False),
            "broken": ({"open": broken}, False),
            "wrong version": ({"open": {"version": 2}}, False),
            "delegated": ({"open": OPEN_SECTION}, True),
        }
        for label, (declaration, delegated) in cases.items():
            with self.subTest(label):
                lines = self.orient(declaration, delegated=delegated)
                self.assertFalse([line for line in lines if line.startswith("open: ")], lines)

    def test_long_shows_are_cut_to_keep_the_line_short_and_every_name(self) -> None:
        names = [f"target-{index}" for index in range(8)]
        section = {
            "version": 1,
            "targets": {name: {"run": "x", "shows": "word " * 40, "kind": "task"} for name in names},
        }
        [line] = [line for line in self.orient({"open": section}) if line.startswith("open: ")]
        self.assertLessEqual(len(line), orient.OPEN_LINE_LIMIT)
        self.assertTrue(all(f"{name} (" in line for name in names), line)
        self.assertIn("…", line)
        self.assertTrue(line.endswith("; bkf open lists them"))


if __name__ == "__main__":
    unittest.main()
