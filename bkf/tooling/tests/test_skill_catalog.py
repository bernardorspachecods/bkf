import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TOOLING = ROOT
sys.path.insert(0, str(TOOLING))

from skill_catalog_common import generate_catalog, validate_repository  # noqa: E402


class SkillCatalogTests(unittest.TestCase):
    def make_repo(self):
        temp_dir = tempfile.TemporaryDirectory()
        root = Path(temp_dir.name)
        skills = root / "agent-skills" / "skills"
        skills.mkdir(parents=True)
        return temp_dir, root, skills

    def add_skill(self, skills, name, body=None, metadata=None):
        package = skills / name
        package.mkdir()
        if body is not None:
            (package / "SKILL.md").write_text(body, encoding="utf-8")
        if metadata is not None:
            agents = package / "agents"
            agents.mkdir()
            (agents / "openai.yaml").write_text(metadata, encoding="utf-8")
        return package

    def test_validator_discovers_valid_missing_and_empty_packages(self):
        temp_dir, root, skills = self.make_repo()
        self.add_skill(
            skills,
            "alpha-skill",
            "---\nname: alpha-skill\ndescription: Alpha behavior\n---\n\n# Alpha\n",
        )
        missing = self.add_skill(skills, "missing-skill")
        (missing / "notes.txt").write_text("package content", encoding="utf-8")
        (skills / "empty-skill").mkdir()

        try:
            report = validate_repository(root)
        finally:
            temp_dir.cleanup()

        statuses = {
            package["path"]: package["status"] for package in report["packages"]
        }
        self.assertEqual(statuses["agent-skills/skills/alpha-skill"], "valid")
        self.assertEqual(statuses["agent-skills/skills/missing-skill"], "missing")
        self.assertEqual(statuses["agent-skills/skills/empty-skill"], "empty")
        self.assertTrue(any(issue["code"] == "SKILL_MISSING" for issue in report["issues"]))
        self.assertTrue(any(issue["code"] == "SKILL_EMPTY" for issue in report["issues"]))

    def test_catalog_opens_with_one_summary_row_per_skill(self):
        temp_dir, root, skills = self.make_repo()
        self.add_skill(
            skills,
            "alpha-skill",
            "---\nname: alpha-skill\ndescription: Use for alpha | beta work\n---\n",
        )
        self.add_skill(
            skills,
            "beta-skill",
            "---\nname: beta-skill\ndescription: Use only when asked\n---\n",
            "policy:\n  allow_implicit_invocation: false\n",
        )

        try:
            catalog = generate_catalog(root)
        finally:
            temp_dir.cleanup()

        summary = catalog.split("\n## ", 1)[0]
        self.assertIn("| Skill | When to use it | Explicit only |\n| --- | --- | --- |\n", summary)
        self.assertIn("| [alpha-skill](skills/alpha-skill/SKILL.md) | Use for alpha \\| beta work |  |\n", summary)
        self.assertIn("| [beta-skill](skills/beta-skill/SKILL.md) | Use only when asked | yes |\n", summary)

    def test_app_managed_synced_folder_is_not_a_package(self):
        temp_dir, root, skills = self.make_repo()
        self.add_skill(
            skills,
            "alpha-skill",
            "---\nname: alpha-skill\ndescription: Alpha behavior\n---\n",
        )
        synced = skills / "synced"
        synced.mkdir()
        (synced / "manifest.json").write_text("{}", encoding="utf-8")

        try:
            report = validate_repository(root)
            catalog = generate_catalog(root)
        finally:
            temp_dir.cleanup()

        self.assertEqual(report["status"], "valid", report["issues"])
        self.assertEqual([package["path"] for package in report["packages"]], ["agent-skills/skills/alpha-skill"])
        self.assertNotIn("synced", catalog)

    @unittest.skipUnless(shutil.which("git"), "git is required")
    def test_git_ignored_skill_is_left_out_only_inside_a_git_repository(self):
        skill = "---\nname: {0}\ndescription: A skill\n---\n"
        for use_git in (True, False):
            temp_dir, root, skills = self.make_repo()
            self.add_skill(skills, "alpha-skill", skill.format("alpha-skill"))
            self.add_skill(skills, "local-skill", skill.format("local-skill"))
            (root / ".gitignore").write_text("/agent-skills/skills/local-skill/\n", encoding="utf-8")
            if use_git:
                subprocess.run(["git", "init", "-q"], cwd=root, check=True)

            try:
                paths = [package["path"] for package in validate_repository(root)["packages"]]
                catalog = generate_catalog(root)
            finally:
                temp_dir.cleanup()

            self.assertIn("alpha-skill", catalog)
            if use_git:
                self.assertEqual(paths, ["agent-skills/skills/alpha-skill"])
                self.assertNotIn("local-skill", catalog)
            else:
                self.assertEqual(len(paths), 2)
                self.assertIn("local-skill", catalog)

    @unittest.skipUnless(shutil.which("git"), "git is required")
    def test_git_ignored_skill_that_is_a_symlink_is_left_out(self):
        temp_dir, root, skills = self.make_repo()
        self.add_skill(skills, "alpha-skill", "---\nname: alpha-skill\ndescription: A skill\n---\n")
        outside = root / "elsewhere"
        outside.mkdir()
        self.add_skill(outside, "local-skill", "---\nname: local-skill\ndescription: A skill\n---\n")
        (skills / "local-skill").symlink_to(outside / "local-skill")
        (root / ".gitignore").write_text("/agent-skills/skills/local-skill\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)

        try:
            paths = [package["path"] for package in validate_repository(root)["packages"]]
            catalog = generate_catalog(root)
        finally:
            temp_dir.cleanup()

        self.assertEqual(paths, ["agent-skills/skills/alpha-skill"])
        self.assertNotIn("local-skill", catalog)

    def test_validator_reports_broken_links_and_mismatched_name(self):
        temp_dir, root, skills = self.make_repo()
        self.add_skill(
            skills,
            "actual-name",
            "---\nname: declared-name\ndescription: A skill\n---\n\n[Missing](references/nope.md)\n",
        )

        try:
            report = validate_repository(root)
        finally:
            temp_dir.cleanup()

        codes = {issue["code"] for issue in report["issues"]}
        self.assertIn("SKILL_NAME_MISMATCH", codes)
        self.assertIn("REFERENCE_MISSING", codes)
        self.assertEqual(report["status"], "invalid")

    def test_frontmatter_value_that_yaml_would_reject_is_reported_unless_quoted(self):
        temp_dir, root, skills = self.make_repo()
        self.add_skill(
            skills, "colon-skill",
            "---\nname: colon-skill\ndescription: Use when you write code: not in a plan\n---\n\nBody\n",
        )
        self.add_skill(
            skills, "quoted-skill",
            '---\nname: quoted-skill\ndescription: "Use when you write code: not in a plan"\n---\n\nBody\n',
        )
        self.add_skill(
            skills, "at-skill",
            "---\nname: at-skill\ndescription: @mention first\n---\n\nBody\n",
        )

        try:
            report = validate_repository(root)
        finally:
            temp_dir.cleanup()

        broken = {
            Path(issue["path"]).parent.name
            for issue in report["issues"]
            if issue["code"] == "FRONTMATTER_INVALID"
        }
        self.assertEqual(broken, {"colon-skill", "at-skill"})

    def test_generator_is_deterministic_and_check_detects_drift(self):
        temp_dir, root, skills = self.make_repo()
        self.add_skill(
            skills,
            "zeta-skill",
            "---\nname: zeta-skill\ndescription: Zeta behavior\n---\n",
            "interface:\n  display_name: Zeta\n  short_description: Zeta UI\n",
        )
        self.add_skill(
            skills,
            "alpha-skill",
            "---\nname: alpha-skill\ndescription: Alpha behavior\n---\n\nUse $zeta-skill when needed.\n",
        )
        output = root / "agent-skills" / "skill-architecture.md"

        try:
            first = generate_catalog(root)
            second = generate_catalog(root)
            output.write_text(first, encoding="utf-8")
            clean = validate_repository(root, check_catalog=True)
            output.write_text(first.replace("Alpha behavior", "Changed"), encoding="utf-8")
            drifted = validate_repository(root, check_catalog=True)
        finally:
            temp_dir.cleanup()

        self.assertEqual(first, second)
        self.assertEqual(clean["catalog"]["status"], "valid")
        self.assertEqual(drifted["catalog"]["status"], "drifted")
        self.assertIn("CATALOG_DRIFT", {issue["code"] for issue in drifted["issues"]})
        self.assertLess(first.index("alpha-skill"), first.index("zeta-skill"))
        self.assertIn("](skills/alpha-skill/SKILL.md)", first)
        self.assertIn("`display_name`: Zeta", first)

    def test_cli_json_output_is_machine_readable(self):
        temp_dir, root, skills = self.make_repo()
        self.add_skill(
            skills,
            "alpha-skill",
            "---\nname: alpha-skill\ndescription: Alpha behavior\n---\n",
        )
        script = TOOLING / "validate_skill_catalog.py"

        try:
            result = subprocess.run(
                [sys.executable, str(script), str(root), "--json"],
                check=False,
                capture_output=True,
                text=True,
            )
        finally:
            temp_dir.cleanup()

        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["status"], "valid")
        self.assertIn("issues", payload)

    def test_generator_cli_writes_and_checks_both_catalog_formats(self):
        temp_dir, root, skills = self.make_repo()
        self.add_skill(
            skills,
            "alpha-skill",
            "---\nname: alpha-skill\ndescription: Alpha behavior\n---\n",
        )
        script = TOOLING / "generate_skill_catalog.py"

        try:
            written = subprocess.run(
                [sys.executable, str(script), str(root), "--write"],
                check=False,
                capture_output=True,
                text=True,
            )
            checked = subprocess.run(
                [sys.executable, str(script), str(root), "--check"],
                check=False,
                capture_output=True,
                text=True,
            )
            markdown_exists = (root / "agent-skills" / "skill-architecture.md").is_file()
        finally:
            temp_dir.cleanup()

        self.assertEqual(written.returncode, 0, written.stderr)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertTrue(markdown_exists)

    def test_bkf_skills_write_then_default_check_covers_injected_text_and_catalog(self):
        temp_dir = tempfile.TemporaryDirectory()
        root = Path(temp_dir.name)
        library = root / "agent-skills" / "modules"
        skills = root / "agent-skills" / "skills"
        library.mkdir(parents=True)
        package = skills / "alpha-skill"
        package.mkdir(parents=True)
        (library / "MAP.md").write_text(
            "---\nbkf_version: \"0.2\"\n---\n\n# Library\n\n"
            "## Member inventory\n\n"
            "<!-- BKF:GENERATED-MEMBER-INVENTORY:START -->\n"
            "<!-- BKF:GENERATED-MEMBER-INVENTORY:END -->\n",
            encoding="utf-8",
        )
        (library / "alpha.md").write_text(
            "---\nbkf: document\ndescription: Alpha library rule.\ntags: [always]\n---\n\n# Alpha\n\nAlpha library rule.\n",
            encoding="utf-8",
        )
        (package / "SKILL.md").write_text(
            "---\nname: alpha-skill\ndescription: Alpha behavior\n---\n\n# Alpha\n\n"
            "<!-- inject: ../../modules/alpha.md -->\n",
            encoding="utf-8",
        )

        try:
            script = TOOLING / "skills.py"
            written = subprocess.run(
                [sys.executable, str(script), str(root), "--write"],
                check=False,
                capture_output=True,
                text=True,
            )
            checked = subprocess.run(
                [sys.executable, str(script), str(root)],
                check=False,
                capture_output=True,
                text=True,
            )
            tagged = (package / "SKILL.md").read_text(encoding="utf-8")
        finally:
            temp_dir.cleanup()

        self.assertEqual(written.returncode, 0, written.stdout + written.stderr)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertIn("updated: MAP.md", written.stdout)
        self.assertIn("wrote agent-skills/skill-architecture.md", written.stdout)
        self.assertIn("Alpha library rule.", tagged)
        self.assertIn("all BKF map inventories are up to date", checked.stdout)
        self.assertIn("status: valid", checked.stdout)
        self.assertIn("catalog: valid", checked.stdout)

    def test_validator_checks_runtime_yaml_and_machine_specific_paths(self):
        temp_dir, root, skills = self.make_repo()
        self.add_skill(
            skills,
            "runtime-skill",
            "---\nname: runtime-skill\ndescription: Runtime behavior\n---\n\nSee /Users/example/file.md\n",
            "interface:\n  - display_name\n",
        )

        try:
            report = validate_repository(root)
        finally:
            temp_dir.cleanup()

        codes = {issue["code"] for issue in report["issues"]}
        self.assertIn("RUNTIME_METADATA_INVALID", codes)
        self.assertIn("MACHINE_SPECIFIC_PATH", codes)

    def test_generator_excludes_empty_packages_and_write_boundary_is_explicit(self):
        temp_dir, root, skills = self.make_repo()
        self.add_skill(
            skills,
            "real-skill",
            "---\nname: real-skill\ndescription: Real behavior\n---\n",
        )
        (skills / "empty-skill").mkdir()

        try:
            generated = generate_catalog(root)
            self.assertIn("## real-skill", generated)
            self.assertNotIn("## empty-skill", generated)
            with self.assertRaises(ValueError):
                from skill_catalog_common import write_catalog

                write_catalog(root, root / "other.md")
        finally:
            temp_dir.cleanup()

    def test_validator_distinguishes_unavailable_and_indeterminate(self):
        unavailable_dir = tempfile.TemporaryDirectory()
        unavailable_root = Path(unavailable_dir.name)
        try:
            unavailable = validate_repository(unavailable_root)
            self.assertEqual(unavailable["status"], "unavailable")
            self.assertIn("SKILL_ROOT_UNAVAILABLE", {item["code"] for item in unavailable["issues"]})
        finally:
            unavailable_dir.cleanup()

        temp_dir, root, skills = self.make_repo()
        package = self.add_skill(skills, "undecidable-skill")
        (package / "SKILL.md").write_bytes(b"---\nname: undecidable-skill\ndescription: \xff\n---\n")
        try:
            report = validate_repository(root)
        finally:
            temp_dir.cleanup()

        self.assertEqual(report["packages"][0]["status"], "indeterminate")
        self.assertEqual(report["status"], "indeterminate")


if __name__ == "__main__":
    unittest.main()
