from __future__ import annotations

import sys
import shlex
import contextlib
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import place_hook
import hook_events


class PlaceHookTests(unittest.TestCase):
    def rewrite(self, command, **extra):
        data = {"cwd": "/repo", "tool_input": {"command": command, "description": "original", "timeout": 9, **extra}}
        with patch.object(place_hook.subprocess, "run", return_value=type("Result", (), {"stdout": "/repo\n"})()) as run:
            output = place_hook.rewrite(data, {}, homelab=True, machine_file=True)
        return output, run

    def test_runner_families_choose_limits_and_labels(self):
        cases = {
            "vitest run": ("vitest", "2:6"), "node --test": ("node", "2:6"), "playwright test": ("playwright", "2:6"),
            "pnpm test": ("pnpm", "2:6"), "pnpm run test:unit": ("pnpm", "2:6"), "npm test": ("npm", "2:6"),
            "npm run test:unit": ("npm", "2:6"), "pnpm -r test": ("pnpm", "2:6"), "pnpm --filter app test": ("pnpm", "2:6"),
            "pnpm -r typecheck": ("pnpm", "2:6"),
            "pnpm -r lint": ("pnpm", "2:6"), "next build": ("next", "2:8"), "pnpm build": ("pnpm", "2:8"),
            "pnpm run build": ("pnpm", "2:8"), "npm run build": ("npm", "2:8"),
            "flutter test": ("flutter", "2:6"), "flutter build": ("flutter", "2:6"), "flutter analyze": ("flutter", "2:6"),
            "deno test": ("deno", "2:6"), "xcodebuild": ("xcodebuild", "2:6"), "swift build": ("swift", "2:6"), "swift test": ("swift", "2:6"),
        }
        for command, (label, cores) in cases.items():
            with self.subTest(command=command):
                result, _ = self.rewrite(command)
                updated = result["hookSpecificOutput"]["updatedInput"]
                self.assertIn(f"--cores {cores}", updated["command"])
                self.assertIn(f"--name repo/{label}", updated["command"])
                self.assertEqual(updated["description"], "original")
                self.assertEqual(updated["timeout"], 600000)

    def test_safety_rules_and_compound_commands(self):
        for command, env, flags, homelab, machine in [
            ("pnpm test", {"HOMELAB_LEASE": "1"}, {}, True, True),
            ("pnpm test", {}, {}, False, True), ("pnpm test", {}, {}, True, False), ("pnpm test", {}, {"run_in_background": True}, True, True),
            ("pnpm test &", {}, {}, True, True), ("nohup pnpm test", {}, {}, True, True), ("pnpm dev", {}, {}, True, True),
            ("homelab run blah", {}, {}, True, True), ("bkf check", {}, {}, True, True), ("bkf unit launch", {}, {}, True, True),
            ("pnpm build && vercel deploy", {}, {}, True, True),
            ("pnpm test; rm -rf x", {}, {}, True, True),
            ("pnpm test && X=1 vercel deploy", {}, {}, True, True),
            ("next dev", {}, {}, True, True), ("next start", {}, {}, True, True),
            ("pnpm verify-ui start", {}, {}, True, True), ("node scripts/verify-ui.mjs restart", {}, {}, True, True),
            ("vitest --watch", {}, {}, True, True), ("setsid pnpm test", {}, {}, True, True),
        ]:
            with self.subTest(command=command, env=env):
                self.assertIsNone(place_hook.rewrite({"tool_input": {"command": command, **flags}}, env, homelab=homelab, machine_file=machine))

    def test_assignment_prefix_runner_rewrites(self):
        result, _ = self.rewrite("X=1 pnpm test")
        self.assertIn("--cores 2:6", result["hookSpecificOutput"]["updatedInput"]["command"])

    def test_every_original_input_field_is_kept(self):
        original = {"command": "pnpm test", "timeout": 8, "description": "verify", "run_in_background": False,
                    "dangerouslyDisableSandbox": True, "futureField": {"value": 3}}
        with patch.object(place_hook.subprocess, "run", return_value=type("Result", (), {"stdout": "/repo\n"})()):
            result = place_hook.rewrite({"cwd": "/repo", "tool_input": original}, {}, homelab=True, machine_file=True)
        expected = {**original, "command": result["hookSpecificOutput"]["updatedInput"]["command"], "timeout": 600000}
        self.assertEqual(result["hookSpecificOutput"]["updatedInput"], expected)

    def test_wrapped_command_is_exact(self):
        command = "pnpm test"
        result, _ = self.rewrite(command)
        wrapped = result["hookSpecificOutput"]["updatedInput"]["command"]
        quoted = shlex.quote('export BKF_CORES="$HOMELAB_CORES"; ' + command)
        self.assertEqual(wrapped, f"homelab run --cores 2:6 --memory 0 --name repo/pnpm -- zsh -c {quoted}")

    def test_broken_hook_inputs_print_nothing_and_exit_zero(self):
        for raw in ("not json", json.dumps([])):
            with self.subTest(raw=raw), contextlib.redirect_stdout(io.StringIO()) as output, patch("sys.stdin", io.StringIO(raw)):
                self.assertEqual(hook_events.main(["place"]), 0)
                self.assertEqual(output.getvalue(), "")

    def test_cd_assignment_prefix_cwd_and_shell_quoting(self):
        result, git = self.rewrite("cd apps/web && X=1 pnpm test --grep \"it's fine\"")
        updated = result["hookSpecificOutput"]["updatedInput"]
        self.assertIn("--name repo/pnpm", updated["command"])
        self.assertIn(shlex.quote('export BKF_CORES="$HOMELAB_CORES"; cd apps/web && X=1 pnpm test --grep "it\'s fine"'), updated["command"])
        git.assert_called_once()
        self.assertEqual(git.call_args.kwargs["cwd"], "/repo")


if __name__ == "__main__":
    unittest.main()
