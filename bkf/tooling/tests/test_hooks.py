from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


TOOLING = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLING))
import bkf_hooks


def run(*args: object) -> tuple[int, str]:
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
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
            "#!" + sys.executable + "\n"
            "import os, sys, time\n"
            "args = sys.argv[1:]\n"
            "mode = os.environ.get('BKF_STUB_MODE', 'ok')\n"
            "if args[:2] == ['hooks', 'run']:\n"
            "    if args[2:3] in (['rules'], ['task']): raise SystemExit(0)\n"
            "    if mode == 'sleep': time.sleep(1)\n"
            "    if mode == 'traceback': print('Traceback (most recent call last):')\n"
            "    elif mode == 'none': pass\n"
            "    elif mode == 'nonzero': raise SystemExit(7)\n"
            "    else: print('{\"probe\":\"ok\"}')\n",
            encoding="utf-8",
        )
        self.stub.chmod(0o755)
        self.command = str(self.stub)
        patcher = patch("bkf_hooks.shutil.which", return_value=self.command)
        patcher.start()
        self.addCleanup(patcher.stop)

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
            expected_events = {"UserPromptSubmit", "PreToolUse", "SessionStart", "PostToolUse", "Stop"}
            if directory == ".claude":
                expected_events.update({"PostToolUseFailure", "SubagentStop", "SessionEnd"})
            self.assertEqual(set(hooks), expected_events)
            self.assertEqual(len(hooks["UserPromptSubmit"]), 7 if directory == ".claude" else 6)
            self.assertEqual(hooks["UserPromptSubmit"][4]["hooks"][0]["command"], f"{self.command} hooks run tabname")
            self.assertEqual(hooks["UserPromptSubmit"][5]["hooks"][0]["command"], f"{self.command} hooks run task")
            self.assertEqual(hooks["UserPromptSubmit"][0]["hooks"][0]["command"], "python3 " + str((self.home / ".agent-hooks" / "mode.py").resolve()))
            self.assertEqual(hooks["UserPromptSubmit"][1]["hooks"][0]["command"], f"{self.command} hooks run log")
            self.assertEqual(hooks["UserPromptSubmit"][2]["hooks"][0]["command"], f"{self.command} hooks run audit")
            self.assertEqual(hooks["UserPromptSubmit"][3]["hooks"][0]["command"], f"{self.command} hooks run warnings")
            self.assertEqual(hooks["PreToolUse"][0]["matcher"], "*")
            self.assertEqual(hooks["PreToolUse"][1]["matcher"], "Read|Bash|Monitor|Agent")
            self.assertEqual(hooks["PreToolUse"][1]["hooks"][0]["command"], f"{self.command} hooks run guard")
            self.assertEqual(hooks["SessionStart"][0]["hooks"][0]["command"], f"{self.command} orient")
            self.assertEqual(len(hooks["SessionStart"]), 6 if directory == ".claude" else 5)
            self.assertEqual(hooks["SessionStart"][4]["hooks"][0]["command"], f"{self.command} hooks run tabname")
            self.assertEqual(hooks["Stop"][2]["hooks"][0]["command"], f"{self.command} hooks run tabname")
            self.assertEqual(hooks["Stop"][3]["hooks"][0]["command"], f"{self.command} hooks run task")
            self.assertEqual(hooks["SessionStart"][1]["hooks"][0]["command"], f"{self.command} hooks run rules")
            self.assertEqual(hooks["SessionStart"][2]["hooks"][0]["command"], f"{self.command} hooks run task")
            self.assertEqual(hooks["SessionStart"][3]["hooks"][0]["command"], f"{self.command} hooks run snapshot")
            self.assertEqual(hooks["PostToolUse"][0]["matcher"], "Edit|Write|NotebookEdit|MultiEdit|apply_patch")
            self.assertEqual(hooks["PostToolUse"][0]["hooks"][0]["command"], f"{self.command} hooks run record")
            self.assertEqual(hooks["Stop"][0]["hooks"][0]["command"], f"{self.command} hooks run stop")
            self.assertEqual(hooks["Stop"][0]["hooks"][0]["timeout"], 60)
            self.assertEqual(hooks["Stop"][1]["hooks"][0]["command"], f"{self.command} hooks run last")
        self.assertEqual(run("status", "--home", self.home)[0], 0)

    def test_sources_preview_and_status_are_claude_only(self) -> None:
        code, preview = run("install", "--only", "sources", "--home", self.home)
        self.assertEqual(code, 0)
        self.assertIn("preview only", preview)
        self.assertEqual(preview.count(f"{self.command} hooks run sources"), 5)
        self.assertFalse((self.home / ".claude" / "settings.json").exists())
        _, pending, _ = bkf_hooks.report(self.home, "sources")
        self.assertEqual([target.name for target, _, _ in pending], ["claude"])
        _, path, config = pending[0]
        hooks = config["hooks"]
        self.assertEqual(set(hooks), {"PreToolUse", "PostToolUse", "PostToolUseFailure", "Stop", "SubagentStop"})
        for event in ("PreToolUse", "PostToolUse"):
            self.assertEqual(hooks[event][0]["matcher"], "WebFetch|WebSearch")
        self.assertEqual(hooks["PostToolUseFailure"][0]["matcher"], "WebFetch")
        for event in ("Stop", "SubagentStop"):
            self.assertNotIn("matcher", hooks[event][0])
        path.write_text(json.dumps(config))
        code, status = run("status", "--only", "sources", "--home", self.home)
        self.assertEqual(code, 0)
        self.assertEqual(status.count(f"{self.command} hooks run sources"), 5)
        self.assertNotIn("broken", status)
        self.assertFalse((self.home / ".codex" / "hooks.json").exists())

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

    TASK_EVENTS = {
        "claude": ("SessionStart", "UserPromptSubmit", "Stop", "PostToolUse", "SessionEnd"),
        "codex": ("SessionStart", "UserPromptSubmit", "Stop", "PostToolUse"),
    }

    def test_install_task_registers_its_events_for_both_tools(self) -> None:
        code, output = run("install", "--only", "task", "--home", self.home)
        self.assertEqual(code, 0)
        for tool, events in self.TASK_EVENTS.items():
            for event in events:
                self.assertIn(f"missing  {tool:<7} {event}", output)
        self.assertIn("preview only", output)
        self.assertFalse((self.home / ".claude" / "settings.json").exists())
        code, _ = run("install", "--write", "--only", "task", "--home", self.home)
        self.assertEqual(code, 0)
        for directory, name, tool in ((".claude", "settings.json", "claude"), (".codex", "hooks.json", "codex")):
            hooks = self.config(directory, name)["hooks"]
            self.assertEqual(set(hooks), set(self.TASK_EVENTS[tool]))
            for event in self.TASK_EVENTS[tool]:
                self.assertEqual(hooks[event][0]["hooks"][0]["command"], f"{self.command} hooks run task")
                self.assertNotIn("matcher", hooks[event][0])
        self.assertEqual(run("status", "--only", "task", "--home", self.home)[0], 0)

    def test_task_hook_is_not_registered_for_the_attention_only_events(self) -> None:
        run("install", "--write", "--only", "task", "--home", self.home)
        claude = self.config(".claude", "settings.json")["hooks"]
        self.assertNotIn("PermissionRequest", claude)
        self.assertNotIn("StopFailure", claude)
        self.assertNotIn("StopFailure", self.config(".codex", "hooks.json")["hooks"])

    def test_task_hook_status_reports_the_new_events_as_missing_then_ok(self) -> None:
        code, output = run("status", "--only", "task", "--home", self.home)
        self.assertEqual(code, 1)
        self.assertIn("missing  claude  UserPromptSubmit", output)
        self.assertIn("missing  codex   Stop", output)
        self.assertIn("missing  codex   PostToolUse", output)
        run("install", "--write", "--only", "task", "--home", self.home)
        code, output = run("status", "--only", "task", "--home", self.home)
        self.assertEqual(code, 0)
        self.assertIn("ok       claude  UserPromptSubmit", output)
        self.assertIn("ok       codex   Stop", output)
        self.assertIn("ok       codex   PostToolUse", output)

    def test_task_hook_is_not_registered_for_codex_permission_requests(self) -> None:
        run("install", "--write", "--only", "task", "--home", self.home)
        self.assertNotIn("PermissionRequest", self.config(".codex", "hooks.json")["hooks"])

    def test_task_install_keeps_other_hooks_on_the_same_events(self) -> None:
        settings = self.home / ".claude" / "settings.json"
        other = {"type": "command", "command": "echo mine"}
        settings.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [other]}]}}))
        run("install", "--write", "--only", "task", "--home", self.home)
        stop = self.config(".claude", "settings.json")["hooks"]["Stop"]
        self.assertEqual(stop[0]["hooks"], [other])
        self.assertEqual(stop[1]["hooks"][0]["command"], f"{self.command} hooks run task")

    def test_task_install_removes_its_entries_on_events_it_no_longer_registers(self) -> None:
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
        code, output = run("status", "--only", "task", "--home", self.home)
        self.assertEqual(code, 1)
        self.assertIn("remove   claude  PermissionRequest", output)
        self.assertIn("remove   codex   PreToolUse", output)
        code, _ = run("install", "--write", "--only", "task", "--home", self.home)
        self.assertEqual(code, 0)
        hooks = self.config(".claude", "settings.json")["hooks"]
        self.assertNotIn("PermissionRequest", hooks)
        self.assertNotIn("StopFailure", hooks)
        self.assertEqual(hooks["PreToolUse"], [{"matcher": "AskUserQuestion", "hooks": [mine]}])
        self.assertEqual(self.config(".codex", "hooks.json")["hooks"]["PreToolUse"], [{"hooks": [mine]}])

    def test_a_second_task_install_after_the_removal_changes_nothing(self) -> None:
        owned = {"type": "command", "command": f"{self.command} hooks run task"}
        settings = self.home / ".claude" / "settings.json"
        settings.write_text(json.dumps({"hooks": {"StopFailure": [{"hooks": [owned]}]}}))
        run("install", "--write", "--only", "task", "--home", self.home)
        before = settings.read_text(encoding="utf-8")
        code, output = run("status", "--only", "task", "--home", self.home)
        self.assertEqual(code, 0)
        self.assertNotIn("remove", output)
        code, output = run("install", "--write", "--only", "task", "--home", self.home)
        self.assertEqual((code, "remove" in output), (0, False))
        self.assertEqual(settings.read_text(encoding="utf-8"), before)

    def test_installing_another_group_leaves_stale_task_entries_alone(self) -> None:
        owned = {"type": "command", "command": f"{self.command} hooks run task"}
        settings = self.home / ".claude" / "settings.json"
        settings.write_text(json.dumps({"hooks": {"StopFailure": [{"hooks": [owned]}]}}))
        run("install", "--write", "--only", "modes", "--home", self.home)
        self.assertIn("StopFailure", self.config(".claude", "settings.json")["hooks"])

    def test_task_hook_is_probed_with_empty_input_and_no_task(self) -> None:
        run("install", "--write", "--only", "task", "--home", self.home)
        with patch.dict(os.environ, {"TMUX_PANE": "%1"}):
            code, output = run("status", "--only", "task", "--home", self.home)
        self.assertEqual(code, 0)
        self.assertIn("ok       claude  SessionStart", output)

    def test_task_hook_is_listed_in_the_group_choices(self) -> None:
        self.assertIn("task", bkf_hooks.HOOK_NAMES)
        self.assertEqual(bkf_hooks.build_parser().parse_args(["status", "--only", "task"]).only, "task")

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
        self.assertEqual(set(self.config(".claude", "settings.json")["hooks"]), {"SessionStart"})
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

    def test_context_is_registered_for_claude_only(self) -> None:
        self.assertIn("context", bkf_hooks.HOOK_NAMES)
        code, output = run("install", "--write", "--only", "context", "--home", self.home)
        self.assertEqual(code, 0, output)
        claude = self.config(".claude", "settings.json")["hooks"]
        for event in ("PostToolUse", "UserPromptSubmit", "SessionStart"):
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

    def test_only_guard_registers_read_and_bash_pre_tool_use(self) -> None:
        run("install", "--write", "--only", "guard", "--home", self.home)
        hooks = self.config(".claude", "settings.json")["hooks"]
        self.assertEqual(set(hooks), {"PreToolUse"})
        self.assertEqual(hooks["PreToolUse"][0]["matcher"], "Read|Bash|Monitor|Agent")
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


if __name__ == "__main__":
    unittest.main()
