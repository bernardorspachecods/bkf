from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


TOOLING = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLING))
import bkf_hooks

STUB_SOURCE = (
    "import os, sys, time\n"
    "args = sys.argv[1:]\n"
    "mode = os.environ.get('BKF_STUB_MODE', 'ok')\n"
    "if args[:2] == ['hooks', 'run']:\n"
    "    if args[2:3] in (['rules'], ['task'], ['merge']): raise SystemExit(0)\n"
    "    if mode == 'sleep': time.sleep(1)\n"
    "    if mode == 'traceback': print('Traceback (most recent call last):')\n"
    "    elif mode == 'none': pass\n"
    "    elif mode == 'nonzero': raise SystemExit(7)\n"
    "    else: print('{\"probe\":\"ok\"}')\n"
)


def run(*args: object) -> tuple[int, str]:
    output = io.StringIO()
    stdin = io.StringIO("") if sys.stdin is sys.__stdin__ else sys.stdin
    with contextlib.redirect_stdout(output), patch("sys.stdin", stdin):
        code = bkf_hooks.main([str(arg) for arg in args])
    return code, output.getvalue()


class HooksTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        (self.home / ".claude").mkdir()
        (self.home / ".codex").mkdir()
        self.stub = self.home / "bkf"
        self.stub.write_text(
            "#!" + sys.executable + "\n" + STUB_SOURCE,
            encoding="utf-8",
        )
        self.stub.chmod(0o755)
        self.command = str(self.stub)
        patcher = patch("bkf_hooks.shutil.which", return_value=self.command)
        patcher.start()
        self.addCleanup(patcher.stop)
        launcher = patch.object(bkf_hooks.subprocess, "run", self.launch_healthy_stub_in_process(subprocess.run))
        launcher.start()
        self.addCleanup(launcher.stop)

    def launch_healthy_stub_in_process(self, real_run):
        code = compile(STUB_SOURCE, str(self.stub), "exec")

        def fake_run(command, *args, **kwargs):
            healthy = "BKF_STUB_MODE" not in os.environ
            if not (healthy and isinstance(command, str) and command.startswith(self.command + " ")):
                return real_run(command, *args, **kwargs)
            output, returncode = io.StringIO(), 0
            with contextlib.redirect_stdout(output), patch.object(sys, "argv", shlex.split(command)):
                try:
                    exec(code, {})
                except SystemExit as exit_:
                    returncode = exit_.code
            return subprocess.CompletedProcess(command, returncode, output.getvalue(), "")

        return fake_run

    def config(self, directory: str, name: str) -> dict:
        return json.loads((self.home / directory / name).read_text())

    def test_run_accepts_snapshot_event(self) -> None:
        self.assertEqual(bkf_hooks.build_parser().parse_args(["run", "snapshot"]).event, "snapshot")

    def test_run_rules_prints_file_content(self) -> None:
        path = self.home / ".agent-hooks" / "rules.md"
        path.parent.mkdir()
        path.write_text("Keep changes scoped.\n", encoding="utf-8")
        code, output = run("run", "rules", "--home", self.home)
        self.assertEqual(code, 0)
        self.assertEqual(output, "Keep changes scoped.\n")

    def test_run_rules_interactive_lines_lose_their_prefix_in_a_chat(self) -> None:
        path = self.home / ".agent-hooks" / "rules.md"
        path.parent.mkdir()
        path.write_text("Keep changes scoped.\n[interactive] Ask first.\n", encoding="utf-8")
        with patch.dict(os.environ):
            os.environ.pop("BKF_DELEGATED", None)
            code, output = run("run", "rules", "--home", self.home)
        self.assertEqual((code, output), (0, "Keep changes scoped.\nAsk first.\n"))

    def test_run_rules_interactive_lines_are_dropped_for_a_delegated_agent(self) -> None:
        path = self.home / ".agent-hooks" / "rules.md"
        path.parent.mkdir()
        path.write_text("Keep changes scoped.\n[interactive] Ask first.\n", encoding="utf-8")
        with patch.dict(os.environ, {"BKF_DELEGATED": "1"}):
            code, output = run("run", "rules", "--home", self.home)
        self.assertEqual((code, output), (0, "Keep changes scoped.\n"))

    def test_run_rules_missing_or_empty_file_is_silent(self) -> None:
        code, output = run("run", "rules", "--home", self.home)
        self.assertEqual((code, output), (0, ""))
        path = self.home / ".agent-hooks" / "rules.md"
        path.parent.mkdir()
        path.write_text("", encoding="utf-8")
        self.assertEqual(run("run", "rules", "--home", self.home), (0, ""))

    def test_run_rules_invalid_utf8_is_reported(self) -> None:
        path = self.home / ".agent-hooks" / "rules.md"
        path.parent.mkdir()
        path.write_bytes(b"\xff")
        code, output = run("run", "rules", "--home", self.home)
        self.assertEqual(code, 0)
        self.assertIn("rules failed", json.loads(output)["systemMessage"])

    def test_run_rules_truncates_at_line_boundary(self) -> None:
        path = self.home / ".agent-hooks" / "rules.md"
        path.parent.mkdir()
        path.write_text("a" * 3999 + "\n" + "b" * 100, encoding="utf-8")
        code, output = run("run", "rules", "--home", self.home)
        self.assertEqual(code, 0)
        self.assertEqual(output, "a" * 3999 + "\n... rules.md truncated\n")

    def test_preview_changes_nothing(self) -> None:
        code, output = run("install", "--home", self.home)
        self.assertEqual(code, 0)
        self.assertIn("preview only", output)
        self.assertFalse((self.home / ".agent-hooks").exists())
        self.assertFalse((self.home / ".claude" / "settings.json").exists())

    def test_install_registers_both_tools_and_copies_script(self) -> None:
        code, _ = run("install", "--write", "--home", self.home)
        self.assertEqual(code, 0)
        self.assertEqual(
            (self.home / ".agent-hooks" / "mode.py").read_bytes(),
            (TOOLING / "agent_modes.py").read_bytes(),
        )
        for directory, name in ((".claude", "settings.json"), (".codex", "hooks.json")):
            hooks = self.config(directory, name)["hooks"]
            expected_events = {"UserPromptSubmit", "PreToolUse", "SessionStart", "SubagentStart", "PostToolUse", "Stop"}
            if directory == ".claude":
                expected_events |= {"Notification", "SessionEnd", "PreCompact"}
            self.assertEqual(set(hooks), expected_events)
            self.assertEqual(len(hooks["UserPromptSubmit"]), 8 if directory == ".claude" else 6)
            self.assertEqual(hooks["UserPromptSubmit"][5]["hooks"][0]["command"], f"{self.command} hooks run merge")
            self.assertEqual(hooks["UserPromptSubmit"][4]["hooks"][0]["command"], f"{self.command} hooks run tabname")
            self.assertEqual(hooks["UserPromptSubmit"][0]["hooks"][0]["command"], "python3 " + str((self.home / ".agent-hooks" / "mode.py").resolve()))
            self.assertEqual(hooks["UserPromptSubmit"][1]["hooks"][0]["command"], f"{self.command} hooks run log")
            self.assertEqual(hooks["UserPromptSubmit"][2]["hooks"][0]["command"], f"{self.command} hooks run audit")
            self.assertEqual(hooks["UserPromptSubmit"][3]["hooks"][0]["command"], f"{self.command} hooks run warnings")
            self.assertEqual(hooks["PreToolUse"][0]["matcher"], "*")
            self.assertEqual(hooks["PreToolUse"][1]["matcher"], "Read|Bash")
            self.assertEqual(hooks["PreToolUse"][1]["hooks"][0]["command"], f"{self.command} hooks run guard")
            self.assertEqual(hooks["SessionStart"][0]["hooks"][0]["command"], f"{self.command} orient")
            self.assertEqual([entry["command"] for group in hooks["SubagentStart"] for entry in group["hooks"]], [f"{self.command} hooks run orient"])
            self.assertEqual(len(hooks["SessionStart"]), 6 if directory == ".claude" else 4)
            self.assertEqual(hooks["SessionStart"][3]["hooks"][0]["command"], f"{self.command} hooks run tabname")
            self.assertEqual(hooks["Stop"][2]["hooks"][0]["command"], f"{self.command} hooks run tabname")
            self.assertEqual(hooks["Stop"][3]["hooks"][0]["command"], f"{self.command} hooks run merge")
            self.assertEqual(hooks["SessionStart"][1]["hooks"][0]["command"], f"{self.command} hooks run rules")
            self.assertEqual(hooks["SessionStart"][2]["hooks"][0]["command"], f"{self.command} hooks run snapshot")
            self.assertEqual(hooks["PostToolUse"][0]["matcher"], "Edit|Write|NotebookEdit|MultiEdit|apply_patch")
            self.assertEqual(hooks["PostToolUse"][0]["hooks"][0]["command"], f"{self.command} hooks run record")
            self.assertEqual(hooks["Stop"][0]["hooks"][0]["command"], f"{self.command} hooks run stop")
            self.assertEqual(hooks["Stop"][0]["hooks"][0]["timeout"], 60)
            self.assertEqual(hooks["Stop"][1]["hooks"][0]["command"], f"{self.command} hooks run last")
        self.assertEqual(run("status", "--home", self.home)[0], 0)

    def test_install_rules_registers_only_for_both_tools(self) -> None:
        code, _ = run("install", "--write", "--only", "rules", "--home", self.home)
        self.assertEqual(code, 0)
        for directory, name in ((".claude", "settings.json"), (".codex", "hooks.json")):
            hooks = self.config(directory, name)["hooks"]
            self.assertEqual(set(hooks), {"SessionStart"})
            self.assertEqual(hooks["SessionStart"][0]["hooks"][0]["command"], f"{self.command} hooks run rules")
            self.assertNotIn("matcher", hooks["SessionStart"][0])
        self.assertEqual(
            (self.home / ".agent-hooks" / "rules.md").read_bytes(),
            (TOOLING / "default_rules.txt").read_bytes(),
        )
        self.assertEqual(run("status", "--only", "rules", "--home", self.home)[0], 0)

    def test_install_never_overwrites_existing_rules(self) -> None:
        path = self.home / ".agent-hooks" / "rules.md"
        path.parent.mkdir(parents=True)
        path.write_text("mine\n", encoding="utf-8")
        run("install", "--write", "--only", "rules", "--home", self.home)
        self.assertEqual(path.read_text(encoding="utf-8"), "mine\n")

    def test_install_preview_does_not_create_rules(self) -> None:
        run("install", "--only", "rules", "--home", self.home)
        self.assertFalse((self.home / ".agent-hooks" / "rules.md").exists())

    def test_installing_another_group_leaves_stale_task_entries_alone(self) -> None:
        owned = {"type": "command", "command": f"{self.command} hooks run task"}
        settings = self.home / ".claude" / "settings.json"
        settings.write_text(json.dumps({"hooks": {"StopFailure": [{"hooks": [owned]}]}}))
        run("install", "--write", "--only", "modes", "--home", self.home)
        self.assertIn("StopFailure", self.config(".claude", "settings.json")["hooks"])

    def test_install_keeps_other_hooks_on_the_same_events(self) -> None:
        settings = self.home / ".claude" / "settings.json"
        other = {"type": "command", "command": "echo mine"}
        settings.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [other]}]}}))
        run("install", "--write", "--only", "check", "--home", self.home)
        stop = self.config(".claude", "settings.json")["hooks"]["Stop"]
        self.assertEqual(stop[0]["hooks"], [other])
        self.assertEqual(stop[1]["hooks"][0]["command"], f"{self.command} hooks run stop")

    def test_install_removes_retired_task_entries_on_every_event(self) -> None:
        owned = {"type": "command", "command": f"{self.command} hooks run task"}
        mine = {"type": "command", "command": "/usr/local/bin/my-question-hook"}
        settings = self.home / ".claude" / "settings.json"
        settings.write_text(json.dumps({"hooks": {
            "PreToolUse": [{"matcher": "AskUserQuestion", "hooks": [mine, owned]}, {"matcher": "Bash", "hooks": [owned]}],
            "PermissionRequest": [{"hooks": [owned]}],
            "StopFailure": [{"hooks": [owned]}],
        }}))
        codex = self.home / ".codex" / "hooks.json"
        codex.write_text(json.dumps({"hooks": {"PreToolUse": [{"hooks": [owned, mine]}]}}))
        code, output = run("status", "--home", self.home)
        self.assertEqual(code, 1)
        self.assertIn("remove   claude  PermissionRequest", output)
        self.assertIn("remove   codex   PreToolUse", output)
        code, _ = run("install", "--write", "--home", self.home)
        self.assertEqual(code, 0)
        hooks = self.config(".claude", "settings.json")["hooks"]
        self.assertNotIn("PermissionRequest", hooks)
        self.assertNotIn("StopFailure", hooks)
        self.assertEqual(hooks["PreToolUse"][0], {"matcher": "AskUserQuestion", "hooks": [mine]})
        self.assertEqual(self.config(".codex", "hooks.json")["hooks"]["PreToolUse"][0], {"hooks": [mine]})

    def test_install_removes_a_group_entry_on_an_event_it_no_longer_registers(self) -> None:
        (self.home / ".gemini" / "config").mkdir(parents=True)
        dropped = {"type": "command", "command": f"{self.command} hooks run context"}
        mine = {"type": "command", "command": "echo mine"}
        settings = self.home / ".claude" / "settings.json"
        settings.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [mine]}, {"hooks": [dropped]}]}}))
        agy = self.home / ".gemini" / "config" / "hooks.json"
        agy.write_text(json.dumps({"bkf": {"Stop": [dropped, mine]}}))
        code, output = run("install", "--only", "context", "--home", self.home)
        self.assertIn("remove   claude  Stop", output)
        self.assertIn("remove   agy     Stop", output)
        code, output = run("install", "--write", "--only", "context", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.config(".claude", "settings.json")["hooks"]["Stop"], [{"hooks": [mine]}])
        self.assertEqual(self.config(".gemini", "config/hooks.json")["bkf"]["Stop"], [mine])
        self.assertIn("PostToolUse", self.config(".claude", "settings.json")["hooks"])
        code, output = run("install", "--write", "--only", "check", "--home", self.home)
        self.assertNotIn("remove", output)

    def test_a_second_install_after_the_retired_entries_are_removed_changes_nothing(self) -> None:
        owned = {"type": "command", "command": f"{self.command} hooks run task"}
        settings = self.home / ".claude" / "settings.json"
        settings.write_text(json.dumps({"hooks": {"StopFailure": [{"hooks": [owned]}]}}))
        run("install", "--write", "--home", self.home)
        before = settings.read_text(encoding="utf-8")
        code, output = run("status", "--home", self.home)
        self.assertEqual(code, 0)
        self.assertNotIn("remove", output)
        code, output = run("install", "--write", "--home", self.home)
        self.assertEqual((code, "remove" in output), (0, False))
        self.assertEqual(settings.read_text(encoding="utf-8"), before)

    def test_the_task_group_is_retired_from_the_group_choices(self) -> None:
        self.assertNotIn("task", bkf_hooks.HOOK_NAMES)

    def test_full_install_removes_the_retired_place_entry(self) -> None:
        owned = {"type": "command", "command": f"{self.command} hooks run place"}
        mine = {"type": "command", "command": "echo mine"}
        settings = self.home / ".claude" / "settings.json"
        settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [owned]}, {"matcher": "Bash", "hooks": [mine]}]}}))
        run("install", "--write", "--only", "guard", "--home", self.home)
        self.assertIn("hooks run place", settings.read_text(encoding="utf-8"))
        code, output = run("install", "--write", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertNotIn("hooks run place", settings.read_text(encoding="utf-8"))
        self.assertIn({"matcher": "Bash", "hooks": [mine]}, self.config(".claude", "settings.json")["hooks"]["PreToolUse"])
        code, output = run("status", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertNotIn("hooks run place", output)

    def test_a_session_that_still_has_the_place_hook_gets_a_silent_success(self) -> None:
        call = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "pnpm test"}})
        errors = io.StringIO()
        with patch("sys.stdin", io.StringIO(call)), contextlib.redirect_stderr(errors):
            code, output = run("run", "place", "--home", self.home)
        self.assertEqual((code, output, errors.getvalue()), (0, "", ""))

    def test_merge_hook_registers_its_events_for_both_tools(self) -> None:
        code, _ = run("install", "--write", "--only", "merge", "--home", self.home)
        self.assertEqual(code, 0)
        for directory, name in ((".claude", "settings.json"), (".codex", "hooks.json")):
            hooks = self.config(directory, name)["hooks"]
            self.assertEqual(set(hooks), {"UserPromptSubmit", "Stop", "PostToolUse"})
            for event in hooks:
                self.assertEqual(hooks[event][0]["hooks"][0]["command"], f"{self.command} hooks run merge")
                self.assertNotIn("matcher", hooks[event][0])
        with patch.dict(os.environ, {"TMUX_PANE": "%1"}):
            self.assertEqual(run("status", "--only", "merge", "--home", self.home)[0], 0)

    def test_merge_hook_is_listed_in_the_group_choices(self) -> None:
        self.assertIn("merge", bkf_hooks.HOOK_NAMES)
        self.assertEqual(bkf_hooks.build_parser().parse_args(["status", "--only", "merge"]).only, "merge")

    def test_status_reports_rules_registration_and_file_size(self) -> None:
        run("install", "--write", "--only", "rules", "--home", self.home)
        path = self.home / ".agent-hooks" / "rules.md"
        path.parent.mkdir(exist_ok=True)
        path.write_text("one\ntwo\n", encoding="utf-8")
        code, output = run("status", "--only", "rules", "--home", self.home)
        self.assertEqual(code, 0)
        self.assertIn("ok       claude  SessionStart", output)
        self.assertIn("ok       codex   SessionStart", output)
        self.assertIn(f"exists   rules   file              {path.resolve()} (8 characters)", output)

    def test_install_keeps_existing_settings_and_hooks_and_is_idempotent(self) -> None:
        settings = self.home / ".claude" / "settings.json"
        other = {"type": "command", "command": "echo mine"}
        settings.write_text(json.dumps({"theme": "dark", "hooks": {"SessionStart": [{"hooks": [other]}]}}))
        run("install", "--write", "--home", self.home)
        once = settings.read_text()
        config = json.loads(once)
        self.assertEqual(config["theme"], "dark")
        self.assertIn(other, config["hooks"]["SessionStart"][0]["hooks"])
        self.assertEqual(len(config["hooks"]["SessionStart"]), 7)
        code, output = run("install", "--write", "--home", self.home)
        self.assertIn("nothing to do", output)
        self.assertEqual(settings.read_text(), once)

    def test_only_installs_one_hook(self) -> None:
        run("install", "--write", "--only", "orient", "--home", self.home)
        self.assertEqual(set(self.config(".claude", "settings.json")["hooks"]), {"SessionStart", "SubagentStart"})
        self.assertFalse((self.home / ".agent-hooks").exists())

    def test_comments_group_registers_an_edit_hook_after_each_edit_for_claude_and_codex(self) -> None:
        self.assertIn("comments", bkf_hooks.HOOK_NAMES)
        code, output = run("install", "--write", "--only", "comments", "--home", self.home)
        self.assertEqual(code, 0, output)
        group = self.config(".claude", "settings.json")["hooks"]["PostToolUse"][0]
        self.assertEqual(group["matcher"], bkf_hooks.EDIT_TOOLS)
        self.assertEqual(group["hooks"][0]["command"], f"{self.command} hooks run comments")
        codex = self.config(".codex", "hooks.json")["hooks"]["PostToolUse"][0]
        self.assertEqual(codex["matcher"], bkf_hooks.EDIT_TOOLS)
        self.assertEqual(codex["hooks"][0]["command"], f"{self.command} hooks run comments")
        self.assertEqual(run("status", "--only", "comments", "--home", self.home)[0], 0)

    def test_pane_group_registers_its_own_events_for_claude_and_agy_and_not_codex(self) -> None:
        self.assertIn("pane", bkf_hooks.HOOK_NAMES)
        (self.home / ".gemini").mkdir()
        code, output = run("install", "--write", "--only", "pane", "--home", self.home)
        self.assertEqual(code, 0, output)
        claude = self.config(".claude", "settings.json")["hooks"]
        self.assertEqual(
            set(claude), {"SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "Notification", "SessionEnd"}
        )
        for event in claude:
            group = claude[event][0]
            self.assertNotIn("matcher", group)
            self.assertEqual(group["hooks"][0]["command"], f"{self.command} hooks run pane")
        agy = self.config(".gemini", "config/hooks.json")["bkf"]
        self.assertEqual(set(agy), {"SessionStart", "PreInvocation", "PostToolUse", "Stop"})
        for event in agy:
            commands = [entry.get("command") or entry["hooks"][0]["command"] for entry in agy[event]]
            self.assertIn(f"{self.command} hooks run pane", commands)
        self.assertEqual(agy["PostToolUse"][0]["matcher"], "*")
        self.assertFalse((self.home / ".codex" / "hooks.json").exists())
        self.assertEqual(run("status", "--only", "pane", "--home", self.home)[0], 0)

    def test_context_is_registered_for_claude_only(self) -> None:
        self.assertIn("context", bkf_hooks.HOOK_NAMES)
        code, output = run("install", "--write", "--only", "context", "--home", self.home)
        self.assertEqual(code, 0, output)
        claude = self.config(".claude", "settings.json")["hooks"]
        for event in ("PostToolUse", "UserPromptSubmit", "SessionStart", "PreCompact"):
            group = claude[event][0]
            self.assertNotIn("matcher", group)
            self.assertEqual(group["hooks"][0]["command"], f"{self.command} hooks run context")
        self.assertFalse((self.home / ".codex" / "hooks.json").exists())
        self.assertEqual(run("status", "--only", "context", "--home", self.home)[0], 0)

    def test_context_options_merge_config_and_preserve_other_settings(self) -> None:
        context_path = self.home / ".agent-hooks" / "context.json"
        context_path.parent.mkdir()
        context_path.write_text(json.dumps({"window_tokens": 240000, "custom": "kept", "warn_percent": 30}))
        settings_path = self.home / ".claude" / "settings.json"
        kept = {"theme": "dark", "env": {"OTHER": "value"}, "permissions": {"allow": ["Read(*)"]}}
        settings_path.write_text(json.dumps(kept))
        code, output = run(
            "install", "--write", "--only", "context", "--context-compact", 60,
            "--context-warn", 35, "--home", self.home,
        )
        self.assertEqual(code, 0, output)
        context = json.loads(context_path.read_text())
        self.assertEqual(context, {"window_tokens": 240000, "custom": "kept", "warn_percent": 35, "compact_percent": 60})
        settings = json.loads(settings_path.read_text())
        self.assertEqual(settings["theme"], "dark")
        self.assertEqual(settings["env"], {
            "OTHER": "value", "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "60",
            "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "240000",
        })
        self.assertTrue(settings["autoCompactEnabled"])
        allow = settings["permissions"]["allow"]
        self.assertEqual(allow, ["Read(*)", "Write(~/.agent-hooks/continue/**)", "Edit(~/.agent-hooks/continue/**)"])
        self.assertEqual(run("status", "--only", "context", "--home", self.home)[0], 0)

    def test_context_preview_reports_changes_without_writing(self) -> None:
        code, output = run("install", "--only", "context", "--context-compact", 60, "--home", self.home)
        self.assertEqual(code, 0)
        self.assertIn("preview only", output)
        self.assertIn("differs  claude  setting", output)
        self.assertFalse((self.home / ".agent-hooks" / "context.json").exists())
        self.assertFalse((self.home / ".claude" / "settings.json").exists())

    def test_context_options_reject_invalid_values_and_other_groups(self) -> None:
        cases = (
            ("--context-warn", 0),
            ("--context-compact", 100),
            ("--context-window", 999),
            ("--context-warn", 60, "--context-compact", 60),
            ("--only", "orient", "--context-warn", 30),
        )
        for options in cases:
            with self.subTest(options=options):
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    code = bkf_hooks.main(["install", *map(str, options), "--home", str(self.home)])
                self.assertEqual(code, 2)
                self.assertIn("bkf hooks:", stderr.getvalue())
        self.assertFalse((self.home / ".agent-hooks" / "context.json").exists())

    def test_context_install_without_options_preserves_user_config(self) -> None:
        path = self.home / ".agent-hooks" / "context.json"
        path.parent.mkdir()
        path.write_text('{"warn_percent": 30, "compact_percent": 50, "window_tokens": 180000, "extra": true}\n')
        original = path.read_text()
        run("install", "--write", "--only", "context", "--home", self.home)
        self.assertEqual(path.read_text(), original)
        code, output = run("install", "--write", "--only", "context", "--home", self.home)
        self.assertIn("nothing to do", output)
        self.assertEqual(code, 0)
        self.assertEqual(path.read_text(), original)

    def test_context_status_reports_differing_settings(self) -> None:
        run("install", "--write", "--only", "context", "--home", self.home)
        settings_path = self.home / ".claude" / "settings.json"
        settings = json.loads(settings_path.read_text())
        settings["env"]["CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"] = "70"
        settings_path.write_text(json.dumps(settings))
        code, output = run("status", "--only", "context", "--home", self.home)
        self.assertEqual(code, 1)
        self.assertIn("differs  claude  setting           env.CLAUDE_AUTOCOMPACT_PCT_OVERRIDE = 55", output)

    def test_node_options_install_sets_existing_preload(self) -> None:
        (self.home / ".homelab").mkdir()
        (self.home / ".homelab" / "node-cap.cjs").touch()
        code, output = run("install", "--write", "--only", "context", "--home", self.home)
        expected = f"--require {self.home.resolve()}/.homelab/node-cap.cjs"
        self.assertEqual(code, 0, output)
        self.assertIn(f"missing  claude  setting           env.NODE_OPTIONS = {expected}", output)
        self.assertEqual(self.config(".claude", "settings.json")["env"]["NODE_OPTIONS"], expected)

    def test_node_options_existing_value_states(self) -> None:
        preload = self.home / ".homelab" / "node-cap.cjs"
        preload.parent.mkdir()
        expected = f"--require {preload.resolve()}"
        preload.touch()
        settings = self.home / ".claude" / "settings.json"
        settings.write_text(json.dumps({"env": {"NODE_OPTIONS": expected}}))
        code, output = run("install", "--write", "--only", "context", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn(f"ok       claude  setting           env.NODE_OPTIONS = {expected}", output)

        settings.write_text(json.dumps({"env": {"NODE_OPTIONS": "--trace-warnings"}}))
        code, output = run("install", "--write", "--only", "context", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("differs  claude  setting           env.NODE_OPTIONS = --trace-warnings", output)
        self.assertEqual(self.config(".claude", "settings.json")["env"]["NODE_OPTIONS"], "--trace-warnings")

    def test_node_options_missing_preload_removes_only_our_value(self) -> None:
        expected = f"--require {self.home.resolve()}/.homelab/node-cap.cjs"
        settings = self.home / ".claude" / "settings.json"
        settings.write_text(json.dumps({"env": {"NODE_OPTIONS": expected}}))
        code, output = run("install", "--write", "--only", "context", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn(f"removed  claude  setting           env.NODE_OPTIONS = {expected}", output)
        self.assertNotIn("NODE_OPTIONS", self.config(".claude", "settings.json").get("env", {}))

        settings.write_text(json.dumps({"env": {"NODE_OPTIONS": "--trace-warnings"}}))
        code, output = run("install", "--write", "--only", "context", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("left     claude  setting           env.NODE_OPTIONS = --trace-warnings", output)
        self.assertEqual(self.config(".claude", "settings.json")["env"]["NODE_OPTIONS"], "--trace-warnings")

    def test_node_options_quotes_home_with_spaces(self) -> None:
        spaced_home = self.home / "home with space"
        (spaced_home / ".claude").mkdir(parents=True)
        (spaced_home / ".homelab").mkdir()
        (spaced_home / ".homelab" / "node-cap.cjs").touch()
        code, output = run("install", "--write", "--only", "context", "--home", spaced_home)
        expected = f'--require "{spaced_home.resolve()}/.homelab/node-cap.cjs"'
        self.assertEqual(code, 0, output)
        self.assertEqual(json.loads((spaced_home / ".claude" / "settings.json").read_text())["env"]["NODE_OPTIONS"], expected)

    def test_only_guard_registers_read_and_bash_pre_tool_use(self) -> None:
        run("install", "--write", "--only", "guard", "--home", self.home)
        hooks = self.config(".claude", "settings.json")["hooks"]
        self.assertEqual(set(hooks), {"PreToolUse"})
        self.assertEqual(hooks["PreToolUse"][0]["matcher"], "Read|Bash")
        self.assertEqual(hooks["PreToolUse"][0]["hooks"][0]["command"], f"{self.command} hooks run guard")
        self.assertEqual(run("status", "--only", "guard", "--home", self.home)[0], 0)

    def test_only_audit_registers_the_prompt_hook(self) -> None:
        run("install", "--write", "--only", "audit", "--home", self.home)
        hooks = self.config(".claude", "settings.json")["hooks"]
        self.assertEqual(set(hooks), {"UserPromptSubmit"})
        self.assertEqual(hooks["UserPromptSubmit"][0]["hooks"][0]["command"], f"{self.command} hooks run audit")
        self.assertEqual(hooks["UserPromptSubmit"][0]["hooks"][0]["timeout"], 60)
        self.assertEqual(run("status", "--only", "audit", "--home", self.home)[0], 0)

    def test_only_check_installs_the_recorder_snapshot_and_stop_check(self) -> None:
        run("install", "--write", "--only", "check", "--home", self.home)
        hooks = self.config(".claude", "settings.json")["hooks"]
        self.assertEqual(set(hooks), {"PostToolUse", "Stop", "SessionStart", "UserPromptSubmit"})
        self.assertEqual(hooks["UserPromptSubmit"][0]["hooks"][0]["command"], f"{self.command} hooks run warnings")
        self.assertEqual(hooks["SessionStart"][0]["hooks"][0]["command"], f"{self.command} hooks run snapshot")
        self.assertEqual(hooks["PostToolUse"][0]["hooks"][0]["command"], f"{self.command} hooks run record")
        self.assertEqual(hooks["Stop"][0]["hooks"][0]["command"], f"{self.command} hooks run stop")
        self.assertFalse((self.home / ".agent-hooks").exists())

    def test_only_log_adds_both_registrations_beside_existing_entries(self) -> None:
        settings = self.home / ".claude" / "settings.json"
        existing_prompt = {"type": "command", "command": "echo prompt"}
        existing_stop = {"type": "command", "command": "echo stop"}
        settings.write_text(json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [existing_prompt]}], "Stop": [{"hooks": [existing_stop]}]}}))
        run("install", "--write", "--only", "log", "--home", self.home)
        config = json.loads(settings.read_text())
        hooks = config["hooks"]
        self.assertEqual(hooks["UserPromptSubmit"][0]["hooks"], [existing_prompt])
        self.assertEqual(hooks["UserPromptSubmit"][1]["hooks"][0]["command"], f"{self.command} hooks run log")
        self.assertEqual(hooks["Stop"][0]["hooks"], [existing_stop])
        self.assertEqual(hooks["Stop"][1]["hooks"][0]["command"], f"{self.command} hooks run last")
        once = settings.read_text()
        code, output = run("install", "--write", "--only", "log", "--home", self.home)
        self.assertEqual(code, 0)
        self.assertIn("nothing to do", output)
        self.assertEqual(settings.read_text(), once)
        code, status = run("status", "--only", "log", "--home", self.home)
        self.assertEqual(code, 0)
        self.assertIn("UserPromptSubmit", status)
        self.assertIn("Stop", status)

    def test_status_reports_stale_script_and_changed_command(self) -> None:
        run("install", "--write", "--home", self.home)
        (self.home / ".agent-hooks" / "mode.py").write_text("old")
        path = self.home / ".claude" / "settings.json"
        config = json.loads(path.read_text())
        config["hooks"]["SessionStart"][0]["hooks"][0]["command"] = "/old/bkf orient"
        path.write_text(json.dumps(config))
        code, output = run("status", "--home", self.home)
        self.assertEqual(code, 1)
        self.assertIn("differs  script", output)
        self.assertIn("broken   claude  SessionStart", output)
        run("install", "--write", "--home", self.home)
        self.assertEqual(run("status", "--home", self.home)[0], 0)

    def test_status_probes_registered_commands(self) -> None:
        run("install", "--write", "--only", "log", "--home", self.home)
        self.assertEqual(run("status", "--only", "log", "--home", self.home)[0], 0)
        with patch.dict(os.environ, {"BKF_STUB_MODE": "nonzero"}):
            code, output = run("status", "--only", "log", "--home", self.home)
        self.assertEqual(code, 1)
        self.assertIn("broken", output)
        self.assertIn("exit code 7", output)

    def test_probe_reports_traceback_no_answer_and_timeout(self) -> None:
        run("install", "--write", "--only", "log", "--home", self.home)
        for mode, reason in (("traceback", "traceback"), ("none", "no probe answer")):
            with self.subTest(mode=mode), patch.dict(os.environ, {"BKF_STUB_MODE": mode}):
                code, output = run("status", "--only", "log", "--home", self.home)
                self.assertEqual(code, 1)
                self.assertIn(reason, output)
        with patch.dict(os.environ, {"BKF_STUB_MODE": "sleep"}), patch.object(bkf_hooks, "TIMEOUT", 0.05):
            code, output = run("status", "--only", "log", "--home", self.home)
        self.assertEqual(code, 1)
        self.assertIn("timed out", output)

    def test_write_install_prints_broken_probe_results(self) -> None:
        with patch.dict(os.environ, {"BKF_STUB_MODE": "nonzero"}):
            code, output = run("install", "--write", "--only", "log", "--home", self.home)
        self.assertEqual(code, 1)
        self.assertIn("applied", output)
        self.assertIn("broken", output)

    def test_only_limits_which_commands_are_probed(self) -> None:
        run("install", "--write", "--home", self.home)
        seen = []
        original = bkf_hooks._probe_command

        def record(command, registration, home):
            seen.append(registration.hook)
            return original(command, registration, home)

        with patch.object(bkf_hooks, "_probe_command", side_effect=record):
            run("status", "--only", "log", "--home", self.home)
        self.assertTrue(seen)
        self.assertEqual(set(seen), {"log"})

    def test_cli_reports_hooks_run_import_failure_as_json(self) -> None:
        import bkf_cli

        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(bkf_cli.importlib, "import_module", side_effect=ImportError("missing module")):
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = bkf_cli.main(["hooks", "run", "log"])
        self.assertEqual(code, 0)
        self.assertIn("log", json.loads(stdout.getvalue())["systemMessage"])
        self.assertIn("log", stderr.getvalue())

    def test_run_reports_hook_events_import_failure(self) -> None:
        import builtins

        original_import = builtins.__import__

        def failing_import(name, *args, **kwargs):
            if name == "hook_events":
                raise ImportError("missing hook module")
            return original_import(name, *args, **kwargs)

        stdout = io.StringIO()
        with patch("builtins.__import__", side_effect=failing_import):
            with contextlib.redirect_stdout(stdout):
                code = bkf_hooks.main(["run", "log"])
        self.assertEqual(code, 0)
        self.assertIn("log", json.loads(stdout.getvalue())["systemMessage"])

    def test_missing_tool_is_skipped(self) -> None:
        (self.home / ".codex").rmdir()
        code, output = run("install", "--write", "--home", self.home)
        self.assertEqual(code, 0)
        self.assertIn("skipped  codex", output)
        self.assertFalse((self.home / ".codex").exists())

    def test_invalid_json_fails_without_writing(self) -> None:
        settings = self.home / ".claude" / "settings.json"
        settings.write_text("{not json")
        code, _ = run("install", "--write", "--home", self.home)
        self.assertEqual(code, 1)
        self.assertEqual(settings.read_text(), "{not json")
        self.assertFalse((self.home / ".agent-hooks").exists())

    def test_install_registers_antigravity_and_is_idempotent(self) -> None:
        (self.home / ".gemini").mkdir()
        hooks_path = self.home / ".gemini" / "config" / "hooks.json"
        hooks_path.parent.mkdir(parents=True)
        hooks_path.write_text(json.dumps({"lint-checker": {"Stop": []}, "bkf": {"enabled": False}}))

        code, output = run("install", "--write", "--home", self.home)
        self.assertEqual(code, 0, output)
        once = hooks_path.read_text(encoding="utf-8")
        config = json.loads(once)
        self.assertEqual(config["lint-checker"], {"Stop": []})
        bkf_cfg = config["bkf"]
        self.assertIs(bkf_cfg["enabled"], False)

        expected_events = {"SessionStart", "PreInvocation", "PreToolUse", "PostToolUse", "Stop"}
        self.assertEqual(set(bkf_cfg) - {"enabled"}, expected_events)

        mode_cmd = "python3 " + str((self.home / ".agent-hooks" / "mode.py").resolve())
        self.assertEqual(
            [e["command"] for e in bkf_cfg["SessionStart"]],
            [
                f"{self.command} hooks run orient",
                f"{self.command} hooks run rules",
                f"{self.command} hooks run snapshot",
                f"{self.command} hooks run pane",
            ],
        )
        self.assertEqual(
            [e["command"] for e in bkf_cfg["PreInvocation"]],
            [
                mode_cmd,
                f"{self.command} hooks run warnings",
                f"{self.command} hooks run log",
                f"{self.command} hooks run audit",
                f"{self.command} hooks run merge",
                f"{self.command} hooks run context",
                f"{self.command} hooks run pane",
            ],
        )
        self.assertEqual(
            [e["command"] for e in bkf_cfg["Stop"]],
            [
                f"{self.command} hooks run stop",
                f"{self.command} hooks run last",
                f"{self.command} hooks run merge",
                f"{self.command} hooks run pane",
            ],
        )
        self.assertEqual(bkf_cfg["Stop"][0]["timeout"], 60)

        self.assertEqual(
            [(g["matcher"], g["hooks"][0]["command"]) for g in bkf_cfg["PreToolUse"]],
            [
                ("*", mode_cmd),
                (bkf_hooks.AGY_GUARD_TOOLS, f"{self.command} hooks run guard"),
            ],
        )
        self.assertEqual(
            [(g["matcher"], g["hooks"][0]["command"]) for g in bkf_cfg["PostToolUse"]],
            [
                (bkf_hooks.AGY_EDIT_TOOLS, f"{self.command} hooks run record"),
                (bkf_hooks.AGY_EDIT_TOOLS, f"{self.command} hooks run comments"),
                ("*", f"{self.command} hooks run merge"),
                ("*", f"{self.command} hooks run pane"),
            ],
        )
        all_cmds = [
            e["command"]
            for ev in ("SessionStart", "PreInvocation", "Stop")
            for e in bkf_cfg[ev]
        ] + [
            e["command"]
            for ev in ("PreToolUse", "PostToolUse")
            for g in bkf_cfg[ev]
            for e in g["hooks"]
        ]
        self.assertFalse(any("tabname" in cmd for cmd in all_cmds))

        code, output = run("install", "--write", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("nothing to do", output)
        self.assertEqual(hooks_path.read_text(encoding="utf-8"), once)
        self.assertEqual(run("status", "--home", self.home)[0], 0)

    def test_antigravity_only_installs_and_exclusions(self) -> None:
        (self.home / ".gemini").mkdir()
        (self.home / ".claude").rmdir()
        (self.home / ".codex").rmdir()

        code, output = run("install", "--write", "--only", "context", "--home", self.home)
        self.assertEqual(code, 0, output)
        agy_cfg = self.config(".gemini", "config/hooks.json")["bkf"]
        self.assertEqual(set(agy_cfg), {"PreInvocation"})
        self.assertEqual(agy_cfg["PreInvocation"][0]["command"], f"{self.command} hooks run context")
        self.assertFalse((self.home / ".claude" / "settings.json").exists())
        self.assertEqual(run("status", "--only", "context", "--home", self.home)[0], 0)

        code, output = run("install", "--write", "--only", "tabname", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("nothing to do", output)

        run("install", "--write", "--only", "orient", "--home", self.home)
        agy_cfg = self.config(".gemini", "config/hooks.json")["bkf"]
        self.assertEqual(agy_cfg["SessionStart"][0]["command"], f"{self.command} hooks run orient")

        run("install", "--write", "--only", "guard", "--home", self.home)
        agy_cfg = self.config(".gemini", "config/hooks.json")["bkf"]
        self.assertEqual(agy_cfg["PreToolUse"][0]["matcher"], bkf_hooks.AGY_GUARD_TOOLS)

        run("install", "--write", "--only", "comments", "--home", self.home)
        agy_cfg = self.config(".gemini", "config/hooks.json")["bkf"]
        self.assertEqual(agy_cfg["PostToolUse"][0]["matcher"], bkf_hooks.AGY_EDIT_TOOLS)
        self.assertEqual(run("status", "--only", "comments", "--home", self.home)[0], 0)

    def test_run_rules_antigravity_mode(self) -> None:
        payload = json.dumps({"hookEventName": "SessionStart", "conversationId": "conv-1"})
        with patch("sys.stdin", io.StringIO(payload)):
            code, output = run("run", "rules", "--home", self.home)
        self.assertEqual((code, output.strip()), (0, "{}"))

        path = self.home / ".agent-hooks" / "rules.md"
        path.parent.mkdir()
        path.write_text("", encoding="utf-8")
        with patch("sys.stdin", io.StringIO(payload)):
            code, output = run("run", "rules", "--home", self.home)
        self.assertEqual((code, output.strip()), (0, "{}"))

        path.write_text("Keep changes scoped.\n[interactive] Ask first.\n", encoding="utf-8")
        with patch.dict(os.environ), patch("sys.stdin", io.StringIO(payload)):
            os.environ.pop("BKF_DELEGATED", None)
            code, output = run("run", "rules", "--home", self.home)
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(output),
            {"injectSteps": [{"systemMessage": {"systemMessage": "Keep changes scoped.\nAsk first.\n"}}]},
        )

        with patch.dict(os.environ, {"BKF_DELEGATED": "1"}), patch("sys.stdin", io.StringIO(payload)):
            code, output = run("run", "rules", "--home", self.home)
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(output),
            {"injectSteps": [{"systemMessage": {"systemMessage": "Keep changes scoped.\n"}}]},
        )

        path.write_text("a" * 3999 + "\n" + "b" * 100, encoding="utf-8")
        with patch("sys.stdin", io.StringIO(payload)):
            code, output = run("run", "rules", "--home", self.home)
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(output),
            {"injectSteps": [{"systemMessage": {"systemMessage": "a" * 3999 + "\n... rules.md truncated\n"}}]},
        )

    def test_antigravity_drift_probe_failure_and_retired_task_removal(self) -> None:
        (self.home / ".gemini").mkdir()
        hooks_path = self.home / ".gemini" / "config" / "hooks.json"
        run("install", "--write", "--home", self.home)

        config = json.loads(hooks_path.read_text(encoding="utf-8"))
        config["bkf"]["SessionStart"][0]["command"] = "/old/bkf hooks run orient"
        config["bkf"]["PreToolUse"][1]["matcher"] = "Read|Bash"
        config["bkf"]["PreInvocation"].append({"type": "command", "command": f"{self.command} hooks run task"})
        config["bkf"]["PreToolUse"].append({"matcher": "run_command", "hooks": [{"type": "command", "command": f"{self.command} hooks run task"}]})
        hooks_path.write_text(json.dumps(config))

        code, output = run("status", "--home", self.home)
        self.assertEqual(code, 1)
        self.assertIn("broken   agy     SessionStart", output)
        self.assertIn("differs  agy     PreToolUse", output)
        self.assertIn("remove   agy     PreInvocation", output)
        self.assertIn("remove   agy     PreToolUse", output)

        with patch.dict(os.environ, {"BKF_STUB_MODE": "nonzero"}):
            code, output = run("status", "--only", "log", "--home", self.home)
        self.assertEqual(code, 1)
        self.assertIn("broken   agy     PreInvocation", output)
        self.assertIn("exit code 7", output)

        code, _ = run("install", "--write", "--home", self.home)
        self.assertEqual(code, 0)
        self.assertEqual(run("status", "--home", self.home)[0], 0)

    def test_antigravity_modes_end_to_end_probe(self) -> None:
        (self.home / ".gemini").mkdir()
        code, output = run("install", "--write", "--only", "modes", "--home", self.home)
        self.assertEqual(code, 0, output)
        code, output = run("status", "--only", "modes", "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("ok       agy     PreInvocation", output)
        self.assertIn("ok       agy     PreToolUse", output)

    def test_antigravity_context_install_prints_auto_compact_env_hint(self) -> None:
        (self.home / ".gemini").mkdir()
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AGY_CLI_AUTO_COMPACT_OVERRIDE", None)
            code, output = run("install", "--write", "--only", "context", "--context-compact", 36, "--context-warn", 31, "--home", self.home)
        self.assertEqual(code, 0, output)
        self.assertIn("export AGY_CLI_AUTO_COMPACT_OVERRIDE=36%", output)


if __name__ == "__main__":
    unittest.main()
