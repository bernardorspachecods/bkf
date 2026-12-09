from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

import claude_harness

TOOLING_DIR = pathlib.Path(__file__).resolve().parents[1]
SYSTEM_TEXT = (TOOLING_DIR.parents[1] / "bkfhand" / "system.md").read_text(encoding="utf-8").rstrip("\n")

FAKE_CLAUDE = """#!{python}
import json, os, sys
with open(os.environ['ARG_LOG'], 'w') as output:
    json.dump({{'argv': sys.argv[1:], 'env': {{name: os.environ.get(name) for name in ('CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC', 'CLAUDE_CODE_DISABLE_AUTO_MEMORY', 'DISABLE_AUTOUPDATER', 'DISABLE_ERROR_REPORTING', 'DISABLE_TELEMETRY')}}}}, output)
"""


def write_skill(root: pathlib.Path, folder: str, text: str) -> pathlib.Path:
    path = root / folder / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class HarnessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = pathlib.Path(self.temp.name)
        self.home = root / "home"
        self.folder = root / "folder"
        self.home.mkdir()
        self.folder.mkdir()
        self.config = root / "config"
        self.config.mkdir()
        self.saved = {name: os.environ.get(name) for name in ("HOME", "CLAUDE_CONFIG_DIR")}
        os.environ["HOME"] = str(self.home)
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.config)
        self.old_cwd = os.getcwd()
        os.chdir(self.folder)

    def tearDown(self):
        os.chdir(self.old_cwd)
        for name, value in self.saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self.temp.cleanup()

    def test_system_prompt_holds_system_text_and_skill_index(self):
        write_skill(self.home / ".claude" / "skills", "alpha", "---\nname: alpha\ndescription: Alpha work\n---\nbody\n")
        write_skill(self.folder / ".claude" / "skills", "beta", "---\ndescription: 'Beta work'\n---\n")
        write_skill(self.folder / ".claude" / "skills", "hidden", "---\nname: hidden\ndescription: Hidden\ndisable-model-invocation: true\n---\n")
        prompt = claude_harness.system_prompt(self.folder)
        alpha = self.home / ".claude" / "skills" / "alpha" / "SKILL.md"
        beta = self.folder / ".claude" / "skills" / "beta" / "SKILL.md"
        self.assertTrue(prompt.startswith(SYSTEM_TEXT + "\n\n<skills>\n"))
        self.assertIn(
            "Instructions kept for particular kinds of task, one file each. Read the file when your task matches its description.\n"
            f"- alpha: Alpha work ({alpha})\n- beta: Beta work ({beta})\n</skills>",
            prompt,
        )
        self.assertNotIn("hidden", prompt)

    def test_system_prompt_without_skills_ends_after_system_text(self):
        self.assertEqual(claude_harness.system_prompt(self.folder), SYSTEM_TEXT + "\n\n")

    def test_broken_skill_files_are_skipped_not_errors(self):
        write_skill(self.folder / ".claude" / "skills", "broken", "---\ndescription: never closed\n")
        write_skill(self.folder / ".claude" / "skills", "good", "---\ndescription: Good\n---\n")
        (self.folder / ".claude" / "skills" / "dir").mkdir(parents=True)
        (self.folder / ".claude" / "skills" / "dir" / "SKILL.md").mkdir()
        prompt = claude_harness.system_prompt(self.folder)
        self.assertIn("- broken: never closed (", prompt)
        self.assertIn("- good: Good (", prompt)
        self.assertNotIn("dir:", prompt)

    def test_arguments_hold_one_settings_flag_with_plugins_disabled_and_extras_merged(self):
        (self.config / "settings.json").write_text(json.dumps({"enabledPlugins": {"on@x": True, "off@x": False}}), encoding="utf-8")
        arguments = claude_harness.arguments(self.folder, {"model": "haiku", "attribution": {"pr": "kept"}})
        self.assertEqual(arguments[0], "--system-prompt")
        self.assertEqual(arguments[1], claude_harness.system_prompt(self.folder))
        self.assertEqual(arguments[2:], [
            "--tools", "Bash,Read", "--strict-mcp-config", "--settings",
            arguments[-1],
        ])
        self.assertEqual(arguments.count("--settings"), 1)
        settings = json.loads(arguments[-1])
        self.assertEqual(settings, {
            "includeGitInstructions": False,
            "attribution": {"commit": "", "pr": "kept"},
            "enabledPlugins": {"on@x": False},
            "model": "haiku",
        })

    def test_arguments_without_plugins_or_extras_hold_base_settings(self):
        settings = json.loads(claude_harness.arguments(self.folder)[-1])
        self.assertEqual(settings, {"includeGitInstructions": False, "attribution": {"commit": "", "pr": ""}})

    def test_environment_adds_the_harness_variables_to_base(self):
        self.assertEqual(claude_harness.environment({"PATH": "/bin"}), {
            "PATH": "/bin",
            "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            "DISABLE_AUTOUPDATER": "1",
            "DISABLE_ERROR_REPORTING": "1",
            "DISABLE_TELEMETRY": "1",
        })

    def test_environment_keeps_feature_flags_on_so_remote_control_stays(self):
        self.assertNotIn("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", claude_harness.environment({}))

    def run_hand(self, *arguments):
        bin_dir = pathlib.Path(self.temp.name) / "bin"
        bin_dir.mkdir(exist_ok=True)
        fake = bin_dir / "claude"
        fake.write_text(FAKE_CLAUDE.format(python=sys.executable), encoding="utf-8")
        fake.chmod(0o755)
        log = pathlib.Path(self.temp.name) / "args.json"
        env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}", ARG_LOG=str(log))
        for name in ("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", *claude_harness.HARNESS_ENVIRONMENT):
            env.pop(name, None)
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); import bkf_cli; "
            "sys.exit(bkf_cli.main(['hand', *sys.argv[2:]]))"
        )
        result = subprocess.run(
            [sys.executable, "-c", code, str(TOOLING_DIR), *arguments],
            cwd=self.folder, env=env, capture_output=True, text=True, timeout=60,
        )
        return result, json.loads(log.read_text(encoding="utf-8"))

    def test_hand_runs_claude_with_harness_arguments_then_given_ones(self):
        result, seen = self.run_hand("--model", "haiku", "-p", "hi")
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = claude_harness.arguments(self.folder)
        self.assertEqual(seen["argv"], expected + ["--model", "haiku", "-p", "hi"])
        self.assertEqual(seen["env"], {
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": None,
            "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            "DISABLE_AUTOUPDATER": "1",
            "DISABLE_ERROR_REPORTING": "1",
            "DISABLE_TELEMETRY": "1",
        })

    def test_hand_passes_help_to_claude(self):
        result, seen = self.run_hand("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(seen["argv"][-1], "--help")
        self.assertNotIn("usage: bkf", result.stdout)


if __name__ == "__main__":
    unittest.main()
