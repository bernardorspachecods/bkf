from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


TOOLING = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLING))
import bkf_comments
import comments_hook
import generate_inventory
import hook_events
import task_hook
import task_store
import validate_bundle

MAP = (
    '---\nbkf_version: "0.2"\ndescription: A test bundle.\n---\n\n# Map\n\n## Member inventory\n\n'
    "<!-- BKF:GENERATED-MEMBER-INVENTORY:START -->\n"
    "<!-- BKF:GENERATED-MEMBER-INVENTORY:END -->\n"
)
DOC = "---\nbkf: document\ndescription: A guide.\ntags: [test]\n---\n\n# Guide\n"


def run_in_window(task_id: str | None, environ: dict, stream: io.StringIO) -> int:
    with patch("task_window.current_task", return_value=task_id):
        return task_hook.run(environ=environ, stream=stream)


class HookEventsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.state = self.base / "state"
        self.root = self.base / "bundle"
        self.root.mkdir()
        (self.root / "MAP.md").write_text(MAP)
        (self.root / "guide.md").write_text(DOC)
        (self.root / "ideas.md").write_text("---\nbkf: ideas\ndescription: User ideas.\n---\n\n# Ideas\n")
        (self.root / "feedback.md").write_text("---\nbkf: feedback\ndescription: User feedback.\n---\n\n# Feedback\n")
        self.write_inventory()

    def write_inventory(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(generate_inventory.main([str(self.root), "--write"]), 0)

    def touch(self, *paths: Path, session: str = "s") -> None:
        for path in paths:
            hook_events.record(
                {"session_id": session, "cwd": str(self.base), "tool_name": "Edit", "tool_input": {"file_path": str(path)}},
                self.state,
            )

    def stop(self, session: str = "s", cwd: Path | None = None) -> dict | None:
        return hook_events.stop({"session_id": session, "cwd": str(cwd or self.base)}, self.state)

    def init_git(self) -> None:
        subprocess.run(["git", "init"], cwd=self.base, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=self.base, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=self.base, check=True)
        subprocess.run(["git", "add", "."], cwd=self.base, check=True)
        subprocess.run(["git", "commit", "-m", "initial"], cwd=self.base, check=True, capture_output=True)

    def snapshot(self, session: str = "s") -> None:
        hook_events.snapshot({"session_id": session, "cwd": str(self.base)}, self.state)

    def invoke(self, event: str, data: dict) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(hook_events, "STATE_DIR", self.state), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            stdin, sys.stdin = sys.stdin, io.StringIO(json.dumps(data))
            try:
                code = hook_events.main([event])
            finally:
                sys.stdin = stdin
        return code, stdout.getvalue(), stderr.getvalue()

    def test_last_saves_and_overwrites_and_ignores_empty_input(self) -> None:
        touched = self.state / "s.touched"
        touched.parent.mkdir(parents=True)
        touched.write_text("keep")
        hook_events.last({"session_id": "s", "last_assistant_message": "first"}, self.state)
        hook_events.last({"session_id": "s", "last_assistant_message": "second"}, self.state)
        hook_events.last({"session_id": "s", "last_assistant_message": "  "}, self.state)
        self.assertEqual((self.state / "s.last").read_text(), "second")
        self.assertEqual(touched.read_text(), "keep")

    def test_i_logs_and_returns_continue_false_using_saved_last_message(self) -> None:
        hook_events.last({"session_id": "s", "last_assistant_message": "Previous answer"}, self.state)
        code, output, _ = self.invoke("log", {"session_id": "s", "cwd": str(self.root), "prompt": "i: A new idea"})
        self.assertEqual(code, 0)
        result = json.loads(output)
        self.assertFalse(result["continue"])
        self.assertIn("Logged idea in", result["stopReason"])
        self.assertIn("> Previous answer", (self.root / "ideas.md").read_text())

    def test_i_uses_transcript_when_saved_message_is_missing(self) -> None:
        transcript = self.base / "transcript.jsonl"
        transcript.write_text(
            json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "Earlier"}, {"type": "text", "text": "response"}]}}) + "\n"
        )
        self.invoke("log", {"session_id": "s", "cwd": str(self.root), "prompt": "i: Idea", "transcript_path": str(transcript)})
        self.assertIn("> Earlier\n> \n> response", (self.root / "ideas.md").read_text())

    def test_i_works_without_context(self) -> None:
        code, output, _ = self.invoke("log", {"session_id": "s", "cwd": str(self.root), "prompt": "i: No context"})
        self.assertEqual(code, 0)
        self.assertFalse((self.root / "ideas.md").read_text().count("Just before"))
        self.assertIn("Logged idea", json.loads(output)["stopReason"])

    def test_dash_prefixes_log_without_the_last_message(self) -> None:
        hook_events.last({"session_id": "s", "last_assistant_message": "Previous answer"}, self.state)
        for prompt, name, label in (("i-: Unrelated idea", "ideas.md", "idea"), ("F- : Unrelated feedback", "feedback.md", "feedback")):
            code, output, _ = self.invoke("log", {"session_id": "s", "cwd": str(self.root), "prompt": prompt})
            self.assertEqual(code, 0)
            self.assertIn(f"Logged {label} in", json.loads(output)["stopReason"])
            text = (self.root / name).read_text()
            self.assertIn(prompt.split(":", 1)[1].strip(), text)
            self.assertNotIn("Previous answer", text)

    def test_log_drops_pasted_content_tags(self) -> None:
        prompt = 'f-: <pasted_content id="ab12">\nFirst line\nSecond line\n</pasted_content id="ab12">'
        self.invoke("log", {"session_id": "s", "cwd": str(self.root), "prompt": prompt})
        text = (self.root / "feedback.md").read_text()
        self.assertIn(": First line\n\n> First line\n> Second line\n", text)
        self.assertNotIn("pasted_content", text)

    def test_f_logs_silently_and_does_not_reach_the_model(self) -> None:
        code, output, _ = self.invoke("log", {"session_id": "s", "cwd": str(self.root), "prompt": "f: Fix the answer"})
        self.assertEqual(code, 0)
        result = json.loads(output)
        self.assertFalse(result["continue"])
        self.assertIn("Logged feedback in", result["stopReason"])
        self.assertNotIn("hookSpecificOutput", result)
        self.assertIn(": Fix the answer\n", (self.root / "feedback.md").read_text())

    def test_log_failures_use_the_requested_output_formats(self) -> None:
        with patch("log_entry.write_entry", side_effect=ValueError("no matching file")):
            code, output, _ = self.invoke("log", {"session_id": "s", "cwd": str(self.root), "prompt": "i: idea"})
            self.assertEqual(code, 0)
            result = json.loads(output)
            self.assertFalse(result["continue"])
            self.assertEqual(result["stopReason"], "Not logged: no matching file")
            self.assertIn("systemMessage", result)
            code, output, _ = self.invoke("log", {"session_id": "s", "cwd": str(self.root), "prompt": "f: correction"})
            self.assertEqual(code, 0)
            result = json.loads(output)
            self.assertFalse(result["continue"])
            self.assertEqual(result["stopReason"], "Not logged: no matching file")
            self.assertIn("systemMessage", result)

    def test_prefix_matching_is_case_insensitive_and_rejects_other_text(self) -> None:
        code, output, _ = self.invoke("log", {"session_id": "s", "cwd": str(self.root), "prompt": "I: Uppercase"})
        self.assertEqual(code, 0)
        self.assertIn("Logged idea", json.loads(output)["stopReason"])
        for prompt in ("name: x", "nothing", "Please i: idea", "i:   ", "i-:  ", "i--: x", "w: implement", "t: talk"):
            before = (self.root / "ideas.md").read_text()
            code, output, _ = self.invoke("log", {"session_id": "s", "cwd": str(self.root), "prompt": prompt})
            self.assertEqual((code, output), (0, ""))
            self.assertEqual((self.root / "ideas.md").read_text(), before)

    def test_n_prefix_no_longer_logs_or_emits_output(self) -> None:
        before = (self.root / "ideas.md").read_text()
        code, output, _ = self.invoke("log", {"session_id": "s", "cwd": str(self.root), "prompt": "n: not an idea hook"})
        self.assertEqual((code, output), (0, ""))
        self.assertEqual((self.root / "ideas.md").read_text(), before)

    def test_edited_paths_from_each_tool_shape(self) -> None:
        self.assertEqual(hook_events.edited_paths({"tool_name": "Write", "tool_input": {"file_path": "/a.md"}}), ["/a.md"])
        self.assertEqual(hook_events.edited_paths({"tool_name": "NotebookEdit", "tool_input": {"notebook_path": "/n.ipynb"}}), ["/n.ipynb"])
        patch = "*** Begin Patch\n*** Update File: a.md\n*** Move to: b.md\n*** Add File: c.md\n*** Delete File: d.md\n*** End Patch"
        self.assertEqual(
            hook_events.edited_paths({"tool_name": "apply_patch", "tool_input": {"command": patch}}),
            ["a.md", "b.md", "c.md", "d.md"],
        )
        self.assertEqual(hook_events.edited_paths({"tool_name": "Bash", "tool_input": {"command": "ls"}}), [])

    def test_record_resolves_relative_paths_against_cwd(self) -> None:
        hook_events.record(
            {"session_id": "s", "cwd": str(self.root), "tool_name": "Edit", "tool_input": {"file_path": "guide.md"}},
            self.state,
        )
        self.assertEqual((self.state / "s.touched").read_text().strip(), str(self.root / "guide.md"))

    def test_nothing_touched_does_nothing(self) -> None:
        self.assertIsNone(self.stop())

    def test_clean_bundle_passes_and_clears_the_list(self) -> None:
        self.touch(self.root / "guide.md")
        self.assertIsNone(self.stop())
        self.assertFalse((self.state / "s.touched").exists())

    def test_files_outside_any_bundle_are_ignored(self) -> None:
        outside = self.base / "notes.txt"
        outside.write_text("x")
        self.touch(outside)
        self.assertIsNone(self.stop())

    def test_stale_inventory_blocks_with_the_fix(self) -> None:
        (self.root / "new.md").write_text(DOC.replace("A guide.", "A new guide."))
        self.touch(self.root / "new.md")
        result = self.stop()
        self.assertEqual(result["decision"], "block")
        self.assertIn("bkf inventory", result["reason"])
        self.assertIn("--write", result["reason"])

    def test_invalid_document_blocks_via_the_validator(self) -> None:
        (self.root / "guide.md").write_text("---\nbkf: document\ntags: [test]\n---\n\n# Guide\n")
        self.touch(self.root / "guide.md")
        result = self.stop()
        self.assertEqual(result["decision"], "block")
        self.assertIn("bkf validate", result["reason"])

    def warnings_prompt(self, session: str = "s") -> dict | None:
        return hook_events.pending_warnings({"session_id": session}, self.state)

    def test_warning_for_a_changed_file_reaches_the_model_with_the_next_prompt(self) -> None:
        (self.root / "guide.md").write_text(DOC + "line\n" * 400)
        (self.root / "other.md").write_text(DOC.replace("A guide.", "Another.") + "line\n" * 400)
        self.write_inventory()
        self.touch(self.root / "guide.md")
        self.assertIsNone(self.stop())
        self.assertFalse((self.state / "s.touched").exists())

        prompt = self.warnings_prompt()
        output = prompt["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "UserPromptSubmit")
        context = output["additionalContext"]
        self.assertIn("NAVIGATION_MAP_REVIEW guide.md", context)
        self.assertNotIn("other.md", context)
        self.assertIn("the first column of a row should say", context)
        self.assertIn("NAVIGATION_MAP_REVIEW guide.md", prompt["systemMessage"])
        self.assertNotIn("first column", prompt["systemMessage"])
        self.assertIsNone(self.warnings_prompt())

    def test_the_same_warning_is_given_once_per_session(self) -> None:
        (self.root / "guide.md").write_text(DOC + "line\n" * 400)
        self.write_inventory()
        self.touch(self.root / "guide.md")
        self.assertIsNone(self.stop())
        self.assertIsNotNone(self.warnings_prompt())

        self.touch(self.root / "guide.md")
        self.assertIsNone(self.stop())
        self.assertIsNone(self.warnings_prompt())

    def test_only_navigation_map_warnings_bring_the_map_guidance(self) -> None:
        pending = hook_events._state("s", "warnings", self.state)
        pending.parent.mkdir(parents=True, exist_ok=True)
        pending.write_text(json.dumps(["DESCRIPTION_REVIEW guide.md: odd"]))
        context = self.warnings_prompt()["hookSpecificOutput"]["additionalContext"]
        self.assertIn("DESCRIPTION_REVIEW guide.md", context)
        self.assertNotIn("first column", context)

    def test_no_pending_warnings_adds_nothing(self) -> None:
        self.assertIsNone(self.warnings_prompt())

    def test_warnings_event_prints_the_context_for_the_session(self) -> None:
        pending = hook_events._state("w", "warnings", self.state)
        pending.parent.mkdir(parents=True, exist_ok=True)
        pending.write_text(json.dumps(["NAVIGATION_MAP_STALE a.md: x"]))
        code, stdout, stderr = self.invoke("warnings", {"session_id": "w"})
        self.assertEqual((code, stderr), (0, ""))
        self.assertIn("NAVIGATION_MAP_STALE a.md", json.loads(stdout)["hookSpecificOutput"]["additionalContext"])

    def test_blocks_once_then_lets_the_session_stop(self) -> None:
        (self.root / "new.md").write_text(DOC.replace("A guide.", "A new guide."))
        self.touch(self.root / "new.md")
        self.assertEqual(self.stop()["decision"], "block")
        self.assertIsNone(self.stop())
        self.assertFalse((self.state / "s.touched").exists())

    def test_fixing_the_problem_passes(self) -> None:
        (self.root / "new.md").write_text(DOC.replace("A guide.", "A new guide."))
        self.touch(self.root / "new.md")
        self.assertEqual(self.stop()["decision"], "block")
        self.write_inventory()
        self.assertIsNone(self.stop())

    def test_deleted_file_still_finds_its_bundle(self) -> None:
        (self.root / "guide.md").unlink()
        self.touch(self.root / "guide.md")
        result = self.stop()
        self.assertEqual(result["decision"], "block")

    def test_sessions_are_independent(self) -> None:
        (self.root / "new.md").write_text(DOC.replace("A guide.", "A new guide."))
        self.touch(self.root / "new.md", session="a")
        self.assertIsNone(self.stop(session="b"))
        self.assertEqual(self.stop(session="a")["decision"], "block")

    def test_run_entrypoint_reads_stdin_and_prints_the_block(self) -> None:
        (self.root / "new.md").write_text(DOC.replace("A guide.", "A new guide."))
        self.touch(self.root / "new.md")
        original = hook_events.STATE_DIR
        hook_events.STATE_DIR = self.state
        self.addCleanup(setattr, hook_events, "STATE_DIR", original)
        stdin, stdout = sys.stdin, io.StringIO()
        sys.stdin = io.StringIO(json.dumps({"session_id": "s", "cwd": str(self.base)}))
        try:
            with contextlib.redirect_stdout(stdout):
                code = hook_events.main(["stop"])
        finally:
            sys.stdin = stdin
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue())["decision"], "block")

    def test_garbage_input_never_fails_the_host(self) -> None:
        stdin, sys.stdin = sys.stdin, io.StringIO("not json")
        stdout, stderr = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                self.assertEqual(hook_events.main(["record"]), 0)
        finally:
            sys.stdin = stdin
        self.assertIn("systemMessage", json.loads(stdout.getvalue()))
        self.assertIn("record", stderr.getvalue())

    def test_handler_exceptions_are_reported_once_and_never_block(self) -> None:
        cases = (
            ("record", {"session_id": "s"}, "record"),
            ("snapshot", {"session_id": "s"}, "snapshot"),
            ("last", {"session_id": "s"}, "last"),
            ("stop", {"session_id": "s"}, "stop"),
        )
        for event, data, message in cases:
            with self.subTest(event=event):
                with patch.object(hook_events, event, side_effect=OSError(message)):
                    code, output, stderr = self.invoke(event, data)
                self.assertEqual(code, 0)
                self.assertEqual(len(output.splitlines()), 1)
                self.assertIn(event, json.loads(output)["systemMessage"])
                self.assertIn(event, stderr)

    def test_crashing_bundle_check_keeps_recorded_state_for_retry(self) -> None:
        touched = self.state / "s.touched"
        touched.parent.mkdir(parents=True)
        touched.write_text(str(self.root / "guide.md"))
        with patch.object(hook_events, "problems", side_effect=OSError("validator crashed")):
            code, output, stderr = self.invoke("stop", {"session_id": "s", "cwd": str(self.base)})
        self.assertEqual(code, 0)
        self.assertIn("validation did not run", json.loads(output)["systemMessage"])
        self.assertTrue(touched.exists())
        self.assertIn("stop", stderr)

    def test_stop_validates_each_bundle_once(self) -> None:
        touched = self.state / "s.touched"
        touched.parent.mkdir(parents=True)
        touched.write_text(str(self.root / "guide.md"))
        with patch.object(validate_bundle.Validator, "validate", autospec=True, side_effect=validate_bundle.Validator.validate) as validate:
            hook_events.stop({"session_id": "s", "cwd": str(self.base)}, self.state)
        self.assertEqual(validate.call_count, 1)

    def test_unknown_event_is_reported_without_blocking(self) -> None:
        stdin, sys.stdin = sys.stdin, io.StringIO("{}")
        stdout, stderr = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = hook_events.main(["mystery"])
        finally:
            sys.stdin = stdin
        self.assertEqual(code, 0)
        self.assertIn("mystery", json.loads(stdout.getvalue())["systemMessage"])
        self.assertIn("mystery", stderr.getvalue())

    def test_probe_imports_and_answers_without_writing_state(self) -> None:
        for event in hook_events.EVENTS:
            with self.subTest(event=event):
                code, output, stderr = self.invoke(event, {"hook_event_name": "BKFProbe", "probe": True})
                self.assertEqual(code, 0)
                self.assertEqual(output.strip(), '{"probe":"ok"}')
                self.assertEqual(stderr, "")
                self.assertFalse(self.state.exists())

    def test_guard_event_emits_pre_tool_use_deny(self) -> None:
        target = self.root / "large.md"
        target.write_text(
            "## Navigation map\n\n| Need | See |\n| --- | --- |\n| Purpose | [Purpose](#purpose) |\n\n"
            "## Purpose\n" + "content\n" * 1200,
            encoding="utf-8",
        )
        code, output, stderr = self.invoke(
            "guard",
            {"session_id": "s", "cwd": str(self.root), "hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {"file_path": str(target)}},
        )
        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        result = json.loads(output)
        self.assertEqual(result["hookSpecificOutput"]["hookEventName"], "PreToolUse")
        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_guard_event_denies_a_background_agent_launch(self) -> None:
        code, output, stderr = self.invoke(
            "guard",
            {"session_id": "s", "cwd": str(self.root), "hook_event_name": "PreToolUse", "tool_name": "Agent", "tool_input": {"prompt": "p", "run_in_background": True}},
        )
        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        result = json.loads(output)
        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("run_in_background: false", result["hookSpecificOutput"]["permissionDecisionReason"])

    def test_shell_change_blocks_without_a_recorder_call(self) -> None:
        self.init_git()
        self.snapshot()
        (self.root / "new.md").write_text(DOC.replace("A guide.", "A new guide."))
        self.assertEqual(self.stop()["decision"], "block")

    def test_dirty_unchanged_at_baseline_does_not_trigger_a_check(self) -> None:
        self.init_git()
        (self.root / "guide.md").write_text(DOC.replace("# Guide", "# Changed Guide"))
        self.snapshot()
        self.assertIsNone(self.stop())

    def test_baseline_dirty_file_changed_later_is_checked(self) -> None:
        self.init_git()
        (self.root / "guide.md").write_text(DOC.replace("A guide.", "A changed guide."))
        self.snapshot()
        (self.root / "guide.md").write_text("---\nbkf: document\ntags: [test]\n---\n\n# Guide\n")
        self.assertEqual(self.stop()["decision"], "block")

    def test_subagent_edits_are_not_recorded(self) -> None:
        (self.root / "new.md").write_text(DOC.replace("A guide.", "A new guide."))
        hook_events.record(
            {"session_id": "s", "cwd": str(self.base), "agent_id": "x", "tool_name": "Edit", "tool_input": {"file_path": str(self.root / "new.md")}},
            self.state,
        )
        self.assertIsNone(self.stop())

    def test_edits_in_another_worktree_are_not_checked(self) -> None:
        self.init_git()
        other = self.base.parent / (self.base.name + "-wt")
        self.addCleanup(shutil.rmtree, other, True)
        subprocess.run(["git", "worktree", "add", "-b", "other", str(other)], cwd=self.base, check=True, capture_output=True)
        broken = other / "bundle" / "guide.md"
        broken.write_text("---\nbkf: document\ntags: [test]\n---\n\n# Guide\n")
        self.touch(broken, session="a")
        self.touch(broken, session="b")
        self.assertIsNone(self.stop(session="a"))
        self.assertEqual(self.stop(session="b", cwd=other)["decision"], "block")

    def test_deleted_tracked_file_is_checked(self) -> None:
        self.init_git()
        self.snapshot()
        (self.root / "guide.md").unlink()
        self.assertEqual(self.stop()["decision"], "block")

    def test_commit_after_baseline_is_checked_by_head_comparison(self) -> None:
        self.init_git()
        self.snapshot()
        (self.root / "new.md").write_text(DOC.replace("A guide.", "A new guide."))
        subprocess.run(["git", "add", "bundle/new.md"], cwd=self.base, check=True)
        subprocess.run(["git", "commit", "-m", "add document"], cwd=self.base, check=True, capture_output=True)
        self.assertEqual(self.stop()["decision"], "block")

    def test_committed_rename_checks_both_bundle_inventories(self) -> None:
        other = self.base / "b2"
        other.mkdir()
        (other / "MAP.md").write_text(MAP)
        (other / "guide.md").write_text(DOC.replace("A guide.", "A different guide."))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(generate_inventory.main([str(other), "--write"]), 0)

        self.init_git()
        self.snapshot()
        subprocess.run(["git", "mv", "bundle/guide.md", "b2/moved-guide.md"], cwd=self.base, check=True)
        subprocess.run(["git", "commit", "-m", "move guide"], cwd=self.base, check=True, capture_output=True)

        result = self.stop()
        self.assertEqual(result["decision"], "block")
        self.assertIn(str(self.base / "bundle"), result["reason"])
        self.assertIn(str(self.base / "b2"), result["reason"])

    def test_passing_stop_refreshes_baseline(self) -> None:
        self.init_git()
        self.snapshot()
        (self.root / "guide.md").write_text(DOC.replace("# Guide", "# Changed Guide"))
        self.assertIsNone(self.stop())
        self.assertIsNone(self.stop())

    def test_block_leaves_baseline_unchanged(self) -> None:
        self.init_git()
        self.snapshot()
        baseline = (self.state / "s.base.json").read_bytes()
        (self.root / "new.md").write_text(DOC.replace("A guide.", "A new guide."))
        self.assertEqual(self.stop()["decision"], "block")
        self.assertEqual((self.state / "s.base.json").read_bytes(), baseline)

    def test_second_snapshot_does_not_overwrite_baseline(self) -> None:
        self.init_git()
        self.snapshot()
        baseline = (self.state / "s.base.json").read_bytes()
        (self.root / "guide.md").write_text(DOC.replace("A guide.", "A changed guide."))
        self.snapshot()
        self.assertEqual((self.state / "s.base.json").read_bytes(), baseline)

    def test_more_than_2000_dirty_paths_skips_snapshot(self) -> None:
        self.init_git()
        for index in range(2001):
            (self.base / f"dirty-{index}.txt").write_text("x")
        self.snapshot()
        self.assertFalse((self.state / "s.base.json").exists())

    def test_no_repo_skips_baseline_and_recorder_still_works(self) -> None:
        self.snapshot()
        self.assertFalse((self.state / "s.base.json").exists())
        self.touch(self.root / "new.md")
        self.assertEqual((self.state / "s.touched").read_text().strip(), str(self.root / "new.md"))

    def test_recorded_paths_are_unioned_with_snapshot_changes(self) -> None:
        self.init_git()
        self.snapshot()
        (self.root / "new.md").write_text(DOC.replace("A guide.", "A new guide."))
        self.touch(self.root / "guide.md")
        self.assertEqual(self.stop()["decision"], "block")

    def test_recorder_alone_selects_a_bundle_when_git_comparison_is_unavailable(self) -> None:
        self.init_git()
        self.snapshot()
        outside = self.base / "outside-repo"
        bundle = outside / "bundle"
        bundle.mkdir(parents=True)
        (bundle / "MAP.md").write_text(MAP)
        (bundle / "guide.md").write_text(DOC)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(generate_inventory.main([str(bundle), "--write"]), 0)
        (bundle / "guide.md").write_text("---\nbkf: document\ntags: [test]\n---\n\n# Guide\n")
        hook_events.record(
            {"session_id": "s", "cwd": str(outside), "tool_name": "Edit", "tool_input": {"file_path": str(bundle / "guide.md")}},
            self.state,
        )
        self.assertEqual(self.stop(cwd=outside)["decision"], "block")

    def audit(self, prompt: str) -> dict | None:
        return hook_events.audit({"prompt": prompt, "cwd": str(self.root)}, self.base / "reports")

    def test_prompt_without_the_prefix_is_ignored(self) -> None:
        self.init_git()
        self.assertIsNone(self.audit("what is bkf: a format"))
        self.assertFalse((self.base / "reports").exists())

    def test_prefix_adds_a_summary_and_writes_the_full_report(self) -> None:
        self.init_git()
        (self.root / "stray.md").write_text("loose\n")
        output = self.audit("BKF: check the structure")["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "UserPromptSubmit")
        context = output["additionalContext"]
        self.assertIn("1 untracked", context)
        self.assertIn("bundle/stray.md", context)
        report = next((self.base / "reports").glob("bkf-audit-*.md"))
        self.assertIn(str(report), context)
        self.assertIn("`bundle/stray.md`", report.read_text())

    def test_bundle_errors_and_stale_inventory_are_reported(self) -> None:
        self.init_git()
        (self.root / "guide.md").write_text("---\nbkf: document\ntags: [test]\n---\n\n# Guide\n")
        context = self.audit("bkf:")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("errors", context)
        self.assertIn("modified", context)

    def test_outside_git_the_audit_is_skipped(self) -> None:
        context = self.audit("bkf:")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("not inside a git repository", context)

    def test_only_the_latest_reports_are_kept(self) -> None:
        import audit as audit_report

        reports = self.base / "reports"
        reports.mkdir()
        for index in range(audit_report.REPORT_KEEP + 3):
            (reports / f"bkf-audit-2000{index:04d}-000000.md").write_text("old")
        self.init_git()
        self.audit("bkf:")
        self.assertEqual(len(list(reports.glob("bkf-audit-*.md"))), audit_report.REPORT_KEEP)

    def test_classify_maps_porcelain_codes_to_states(self) -> None:
        import audit as audit_report

        self.assertEqual(audit_report.classify("??"), ["untracked"])
        self.assertEqual(audit_report.classify("A "), ["staged"])
        self.assertEqual(audit_report.classify("MM"), ["staged", "modified"])
        self.assertEqual(audit_report.classify(" D"), ["deleted"])
        self.assertEqual(audit_report.classify("D "), ["deleted"])


class TabNameTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.transcript = Path(self.tmp.name) / "t.jsonl"

    def write(self, *entries: dict) -> None:
        self.transcript.write_text("\n".join(json.dumps(entry) for entry in entries) + "\n")

    def test_custom_title_wins_over_generated_title(self) -> None:
        self.write({"type": "ai-title", "aiTitle": "Generated"}, {"type": "custom-title", "customTitle": "Mine"}, {"type": "ai-title", "aiTitle": "Later"})
        self.assertEqual(hook_events.session_title(self.transcript), "Mine")

    def test_last_generated_title_without_rename(self) -> None:
        self.write({"type": "ai-title", "aiTitle": "First"}, {"type": "user"}, {"type": "ai-title", "aiTitle": "Second"})
        self.assertEqual(hook_events.session_title(self.transcript), "Second")

    def test_no_title_or_no_file(self) -> None:
        self.write({"type": "user"})
        self.assertIsNone(hook_events.session_title(self.transcript))
        self.assertIsNone(hook_events.session_title(Path(self.tmp.name) / "missing.jsonl"))

    def test_renames_window_only_when_name_differs(self) -> None:
        self.write({"type": "ai-title", "aiTitle": "Nomes de tabs"})
        calls: list[list[str]] = []

        def current(name: str):
            def fake(cmd, **kwargs):
                calls.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, stdout=name + "\n")
            return fake

        with patch.dict("os.environ", {"TMUX_PANE": "%3"}), patch.object(hook_events.subprocess, "run", current("2.1.314")):
            hook_events.tab_name({"transcript_path": str(self.transcript)})
        self.assertEqual(calls[-1], ["tmux", "rename-window", "-t", "%3", "Nomes de tabs"])

        calls.clear()
        with patch.dict("os.environ", {"TMUX_PANE": "%3"}), patch.object(hook_events.subprocess, "run", current("Nomes de tabs")):
            hook_events.tab_name({"transcript_path": str(self.transcript)})
        self.assertEqual(len(calls), 1)

    def test_outside_tmux_does_nothing(self) -> None:
        self.write({"type": "ai-title", "aiTitle": "X"})
        with patch.dict("os.environ", {}, clear=True), patch.object(hook_events.subprocess, "run") as run:
            hook_events.tab_name({"transcript_path": str(self.transcript)})
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class TaskHookTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Path(self.tmp.name) / "tasks"
        self.env = {"BKF_TASKS_DIR": str(self.store), "HOME": self.tmp.name}

    def make(self, kind: str = "task", status: str | None = None) -> str:
        task = task_store.create(self.store, repo="/repo", title="Fix the parser", kind=kind)
        if status == "to-merge":
            task_store.update(self.store, task.id, task_store.start)
            task_store.update(self.store, task.id, task_store.enter_merge)
        return task.id

    def run_hook(self, task_id: str) -> tuple[int, str]:
        output = io.StringIO()
        with patch.dict(os.environ, {**self.env, "TMUX_PANE": "%1"}), contextlib.redirect_stdout(output):
            with patch("task_window.current_task", return_value=task_id):
                code = task_hook.run(environ=None, stream=io.StringIO(""))
        return code, output.getvalue()

    def test_session_start_prints_nothing_for_any_kind_or_status(self) -> None:
        for task_id in (self.make(), self.make(status="to-merge"), self.make(kind="handoff"), self.make(kind="unit")):
            self.assertEqual(self.run_hook(task_id), (0, ""))

    def test_hook_exits_zero_and_prints_nothing_for_a_corrupt_task(self) -> None:
        task_id = self.make()
        (self.store / task_id / "task.json").write_text("[]", encoding="utf-8")
        self.assertEqual(self.run_hook(task_id), (0, ""))


class TaskTurnHookTest(unittest.TestCase):
    NOTE = "waiting for your reply"

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Path(self.tmp.name) / "tasks"
        self.env = {"BKF_TASKS_DIR": str(self.store), "HOME": self.tmp.name}

    def make(self, kind: str = "task", status: str = "working", attention: tuple[str, str | None] | None = None) -> str:
        task = task_store.create(self.store, repo="/repo", title="Fix the parser", kind=kind)
        if status in ("working", "to-merge", "failed"):
            task_store.update(self.store, task.id, task_store.start)
        if status == "to-merge":
            task_store.update(self.store, task.id, task_store.enter_merge)
        elif status == "failed":
            task_store.update(self.store, task.id, task_store.mark_failed)
        if attention is not None:
            reason, note = attention
            task_store.update(self.store, task.id, lambda t: task_store.set_attention(t, reason, note=note, now=None))
        return task.id

    def fire(self, event: str, task_id: str | None, raw: str | None = None) -> tuple[int, str]:
        env = dict(self.env)
        if task_id is not None:
            env["TMUX_PANE"] = "%1"
        text = raw if raw is not None else json.dumps({"hook_event_name": event, "session_id": "s", "transcript_path": "/claude/s.jsonl"})
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = run_in_window(task_id, env, io.StringIO(text))
        return code, output.getvalue()

    def attention(self, task_id: str) -> dict | None:
        return task_store.read(self.store, task_id).attention

    def test_stop_on_working_task_sets_prompt_attention_with_the_note(self) -> None:
        task_id = self.make()
        code, output = self.fire("Stop", task_id)
        self.assertEqual(code, 0)
        self.assertEqual(output, "")
        attention = self.attention(task_id)
        self.assertEqual(attention["reason"], "prompt")
        self.assertEqual(attention["note"], self.NOTE)
        self.assertRegex(attention["since"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_stop_on_working_handoff_sets_the_attention(self) -> None:
        task_id = self.make(kind="handoff")
        self.fire("Stop", task_id)
        self.assertEqual(self.attention(task_id)["note"], self.NOTE)

    def test_stop_keeps_any_existing_attention(self) -> None:
        for attention in (("prompt", "another note"), ("quota", None), ("escalated", "look")):
            task_id = self.make(attention=attention)
            before = task_store.read(self.store, task_id).to_json()
            self.fire("Stop", task_id)
            self.assertEqual(task_store.read(self.store, task_id).to_json(), before)

    def test_stop_leaves_to_merge_failed_and_todo_alone(self) -> None:
        for status in ("to-merge", "failed", "todo"):
            task_id = self.make(status=status)
            before = task_store.read(self.store, task_id).to_json()
            code, output = self.fire("Stop", task_id)
            self.assertEqual((code, output), (0, ""))
            self.assertEqual(task_store.read(self.store, task_id).to_json(), before, status)

    def test_stop_leaves_unit_tasks_alone(self) -> None:
        task_id = self.make(kind="unit")
        before = task_store.read(self.store, task_id).to_json()
        self.fire("Stop", task_id)
        self.assertEqual(task_store.read(self.store, task_id).to_json(), before)

    def test_user_prompt_clears_only_the_waiting_mark(self) -> None:
        task_id = self.make(attention=("prompt", self.NOTE))
        code, output = self.fire("UserPromptSubmit", task_id)
        self.assertEqual((code, output), (0, ""))
        self.assertIsNone(self.attention(task_id))
        self.assertEqual(task_store.read(self.store, task_id).status, "working")

    def test_user_prompt_keeps_prompt_with_another_note(self) -> None:
        task_id = self.make(attention=("prompt", "another note"))
        before = task_store.read(self.store, task_id).to_json()
        self.fire("UserPromptSubmit", task_id)
        self.assertEqual(task_store.read(self.store, task_id).to_json(), before)

    def test_user_prompt_keeps_other_reasons_and_no_attention(self) -> None:
        for attention in (("escalated", self.NOTE), ("quota", None), None):
            task_id = self.make(attention=attention)
            before = task_store.read(self.store, task_id).to_json()
            code, output = self.fire("UserPromptSubmit", task_id)
            self.assertEqual((code, output), (0, ""))
            self.assertEqual(task_store.read(self.store, task_id).to_json(), before)

    def test_stop_then_prompt_round_trip(self) -> None:
        task_id = self.make()
        self.fire("Stop", task_id)
        self.assertIsNotNone(self.attention(task_id))
        self.fire("UserPromptSubmit", task_id)
        self.assertIsNone(self.attention(task_id))

    def test_stop_and_prompt_print_nothing_even_for_a_text_task(self) -> None:
        task_id = self.make()
        for event in ("Stop", "UserPromptSubmit"):
            self.assertEqual(self.fire(event, task_id), (0, ""))

    def test_session_start_prints_nothing(self) -> None:
        task_id = self.make()
        code, output = self.fire("SessionStart", task_id)
        self.assertEqual((code, output), (0, ""))
        self.assertIsNone(self.attention(task_id))

    def test_empty_or_invalid_input_prints_nothing(self) -> None:
        task_id = self.make()
        for raw in ("", "not json", "[1, 2]", json.dumps({"no": "event"})):
            self.assertEqual(self.fire("", task_id, raw=raw), (0, ""), raw)
        self.assertIsNone(self.attention(task_id))

    def test_unknown_or_missing_task_is_silent_and_exits_zero(self) -> None:
        for task_id in (None, "", "t20990101-000000-ffff", "../escape"):
            for event in ("Stop", "UserPromptSubmit", "SessionStart"):
                self.assertEqual(self.fire(event, task_id), (0, ""), (event, task_id))
        self.assertEqual(task_store.list_tasks(self.store).tasks, [])

    def test_corrupt_task_is_swallowed_on_stop(self) -> None:
        task_id = self.make()
        (self.store / task_id / "task.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(self.fire("Stop", task_id), (0, ""))
        self.assertEqual(self.fire("UserPromptSubmit", task_id), (0, ""))

    def test_stop_goes_through_the_store_lock_and_bumps_the_generation(self) -> None:
        task_id = self.make()
        before = task_store.generation(self.store)
        self.fire("Stop", task_id)
        self.assertEqual(task_store.generation(self.store), before + 1)
        self.fire("Stop", task_id)
        self.assertEqual(task_store.generation(self.store), before + 1)


class TaskAttentionEventsTest(unittest.TestCase):
    REPLY = "waiting for your reply"
    APPROVAL = "waiting for your approval"
    ANSWER = "waiting for your answer"
    ERROR = "stopped on an error"

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Path(self.tmp.name) / "tasks"
        self.env = {"BKF_TASKS_DIR": str(self.store), "HOME": self.tmp.name}

    def make(self, kind: str = "task", status: str = "working", attention: tuple[str, str | None] | None = None) -> str:
        task = task_store.create(self.store, repo="/repo", title="Fix the parser", kind=kind)
        if status in ("working", "to-merge", "failed"):
            task_store.update(self.store, task.id, task_store.start)
        if status == "to-merge":
            task_store.update(self.store, task.id, task_store.enter_merge)
        elif status == "failed":
            task_store.update(self.store, task.id, task_store.mark_failed)
        if attention is not None:
            reason, note = attention
            task_store.update(self.store, task.id, lambda t: task_store.set_attention(t, reason, note=note, now=None))
        return task.id

    def fire(self, event: str, task_id: str | None, **fields: object) -> tuple[int, str]:
        env = dict(self.env)
        if task_id is not None:
            env["TMUX_PANE"] = "%1"
        text = json.dumps({"hook_event_name": event, "session_id": "s", "transcript_path": "/claude/s.jsonl", **fields})
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = run_in_window(task_id, env, io.StringIO(text))
        return code, output.getvalue()

    def attention(self, task_id: str) -> dict | None:
        return task_store.read(self.store, task_id).attention

    def note(self, task_id: str) -> str | None:
        attention = self.attention(task_id)
        return None if attention is None else attention["note"]

    def test_stop_with_background_tasks_only_sets_nothing(self) -> None:
        task_id = self.make()
        self.assertEqual(self.fire("Stop", task_id, background_tasks=[{"id": "b1"}]), (0, ""))
        self.assertIsNone(self.attention(task_id))

    def test_stop_with_session_crons_only_sets_nothing(self) -> None:
        task_id = self.make()
        self.assertEqual(self.fire("Stop", task_id, session_crons=[{"id": "c1"}]), (0, ""))
        self.assertIsNone(self.attention(task_id))

    def test_stop_with_work_in_flight_clears_the_hooks_own_mark(self) -> None:
        task_id = self.make(attention=("prompt", self.REPLY))
        self.fire("Stop", task_id, background_tasks=[{"id": "b1"}])
        self.assertIsNone(self.attention(task_id))

    def test_stop_with_work_in_flight_keeps_a_foreign_mark(self) -> None:
        task_id = self.make(attention=("prompt", "crew says hi"))
        before = task_store.read(self.store, task_id).to_json()
        self.fire("Stop", task_id, session_crons=[{"id": "c1"}])
        self.assertEqual(task_store.read(self.store, task_id).to_json(), before)

    def test_stop_with_empty_or_absent_in_flight_lists_sets_the_reply_mark(self) -> None:
        for fields in ({"background_tasks": [], "session_crons": []}, {}, {"background_tasks": None}):
            task_id = self.make()
            self.fire("Stop", task_id, **fields)
            self.assertEqual(self.note(task_id), self.REPLY, fields)
            self.assertEqual(self.attention(task_id)["reason"], "prompt", fields)

    def test_stop_with_work_in_flight_after_a_reply_clears_it_then_resumes_on_stop(self) -> None:
        task_id = self.make()
        self.fire("Stop", task_id)
        self.fire("Stop", task_id, background_tasks=[{"id": "b1"}])
        self.assertIsNone(self.attention(task_id))
        self.fire("Stop", task_id)
        self.assertEqual(self.note(task_id), self.REPLY)

    def test_permission_request_sets_the_approval_mark(self) -> None:
        task_id = self.make()
        self.assertEqual(self.fire("PermissionRequest", task_id, tool_name="Bash"), (0, ""))
        self.assertEqual(self.note(task_id), self.APPROVAL)
        self.assertEqual(self.attention(task_id)["reason"], "prompt")

    def test_permission_request_replaces_the_reply_mark(self) -> None:
        task_id = self.make()
        self.fire("Stop", task_id)
        self.fire("PermissionRequest", task_id, tool_name="Bash")
        self.assertEqual(self.note(task_id), self.APPROVAL)

    def test_stop_replaces_an_approval_mark_with_the_reply_mark(self) -> None:
        task_id = self.make()
        self.fire("PermissionRequest", task_id, tool_name="Bash")
        self.fire("Stop", task_id)
        self.assertEqual(self.note(task_id), self.REPLY)

    def test_permission_request_leaves_foreign_attention_alone(self) -> None:
        for attention in (("prompt", "crew says hi"), ("quota", self.REPLY), ("escalated", None)):
            task_id = self.make(attention=attention)
            before = task_store.read(self.store, task_id).to_json()
            self.fire("PermissionRequest", task_id, tool_name="Bash")
            self.assertEqual(task_store.read(self.store, task_id).to_json(), before, attention)

    def test_ask_user_question_sets_the_answer_mark(self) -> None:
        task_id = self.make()
        self.assertEqual(self.fire("PreToolUse", task_id, tool_name="AskUserQuestion"), (0, ""))
        self.assertEqual(self.note(task_id), self.ANSWER)

    def test_other_pre_tool_use_clears_the_reply_mark_when_the_tool_starts(self) -> None:
        for note in (self.REPLY, self.APPROVAL, self.ANSWER, self.ERROR):
            task_id = self.make(attention=("prompt", note))
            self.assertEqual(self.fire("PreToolUse", task_id, tool_name="Bash"), (0, ""))
            self.assertIsNone(self.attention(task_id), note)

    def test_other_pre_tool_use_keeps_foreign_attention(self) -> None:
        for attention in (("prompt", "crew says hi"), ("quota", self.REPLY)):
            task_id = self.make(attention=attention)
            before = task_store.read(self.store, task_id).to_json()
            self.fire("PreToolUse", task_id, tool_name="Bash")
            self.assertEqual(task_store.read(self.store, task_id).to_json(), before, attention)

    def test_long_tool_after_a_reply_is_not_shown_as_waiting(self) -> None:
        task_id = self.make()
        self.fire("Stop", task_id)
        self.fire("PreToolUse", task_id, tool_name="Bash")
        self.assertIsNone(self.attention(task_id))

    def test_stop_failure_sets_the_error_mark(self) -> None:
        task_id = self.make()
        self.assertEqual(self.fire("StopFailure", task_id, error="rate_limit"), (0, ""))
        self.assertEqual(self.note(task_id), self.ERROR)
        self.assertEqual(self.attention(task_id)["reason"], "prompt")

    def test_stop_failure_replaces_the_hooks_other_marks(self) -> None:
        for note in (self.REPLY, self.APPROVAL, self.ANSWER):
            task_id = self.make(attention=("prompt", note))
            self.fire("StopFailure", task_id, error="server_error")
            self.assertEqual(self.note(task_id), self.ERROR, note)

    def test_stop_failure_leaves_foreign_attention_alone(self) -> None:
        for attention in (("prompt", "crew says hi"), ("quota", self.REPLY), ("escalated", None)):
            task_id = self.make(attention=attention)
            before = task_store.read(self.store, task_id).to_json()
            self.fire("StopFailure", task_id, error="server_error")
            self.assertEqual(task_store.read(self.store, task_id).to_json(), before, attention)

    def test_stop_failure_clears_on_the_next_prompt_or_tool_call(self) -> None:
        task_id = self.make()
        self.fire("StopFailure", task_id, error="server_error")
        self.fire("PreToolUse", task_id, tool_name="Read")
        self.assertIsNone(self.attention(task_id))
        self.fire("StopFailure", task_id, error="server_error")
        self.fire("UserPromptSubmit", task_id)
        self.assertIsNone(self.attention(task_id))

    def test_post_tool_use_clears_the_hooks_own_mark_of_any_note(self) -> None:
        for note in (self.REPLY, self.APPROVAL, self.ANSWER):
            task_id = self.make(attention=("prompt", note))
            self.assertEqual(self.fire("PostToolUse", task_id, tool_name="Read"), (0, ""))
            self.assertIsNone(self.attention(task_id), note)

    def test_post_tool_use_keeps_foreign_attention(self) -> None:
        for attention in (("prompt", "crew says hi"), ("quota", self.REPLY)):
            task_id = self.make(attention=attention)
            before = task_store.read(self.store, task_id).to_json()
            self.fire("PostToolUse", task_id, tool_name="Read")
            self.assertEqual(task_store.read(self.store, task_id).to_json(), before, attention)

    def test_post_tool_use_without_a_mark_does_not_touch_the_store(self) -> None:
        task_id = self.make()
        before = task_store.generation(self.store)
        self.fire("PostToolUse", task_id, tool_name="Read")
        self.assertEqual(task_store.generation(self.store), before)

    def test_user_prompt_clears_the_approval_and_answer_marks(self) -> None:
        for note in (self.APPROVAL, self.ANSWER):
            task_id = self.make(attention=("prompt", note))
            self.fire("UserPromptSubmit", task_id)
            self.assertIsNone(self.attention(task_id), note)

    def test_mark_events_on_a_resumed_task_clear_at_the_first_tool_call(self) -> None:
        task_id = self.make()
        self.fire("PermissionRequest", task_id, tool_name="Bash")
        self.fire("PostToolUse", task_id, tool_name="Bash")
        self.assertIsNone(self.attention(task_id))

    def test_mark_events_leave_non_working_and_other_kind_tasks_alone(self) -> None:
        cases = (
            ("to-merge", "task"), ("failed", "task"), ("working", "unit"),
        )
        for status, kind in cases:
            task_id = self.make(kind=kind, status=status)
            before = task_store.read(self.store, task_id).to_json()
            events = (
                ("Stop", {}), ("StopFailure", {}), ("PermissionRequest", {"tool_name": "Bash"}),
                ("PreToolUse", {"tool_name": "AskUserQuestion"}), ("PostToolUse", {"tool_name": "Read"}),
                ("UserPromptSubmit", {}),
            )
            for event, fields in events:
                self.assertEqual(self.fire(event, task_id, **fields), (0, ""), (status, kind, event))
            self.assertEqual(task_store.read(self.store, task_id).to_json(), before, (status, kind))

    def test_mark_events_print_nothing_for_a_text_task(self) -> None:
        task_id = self.make()
        for event, fields in (
            ("PermissionRequest", {"tool_name": "Bash"}), ("PreToolUse", {"tool_name": "AskUserQuestion"}),
            ("PostToolUse", {"tool_name": "Read"}),
        ):
            self.assertEqual(self.fire(event, task_id, **fields), (0, ""), event)

    def test_without_a_pane_the_hook_reads_no_input_and_touches_no_store(self) -> None:
        class Unreadable(io.StringIO):
            def read(self, size: int = -1) -> str:
                raise AssertionError("the hook read its input without a tmux pane")

        environ = {**self.env, "CLAUDE_CODE_ENTRYPOINT": "cli"}
        environ.pop("TMUX_PANE", None)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            code = task_hook.run(environ=environ, stream=Unreadable(""))
        self.assertEqual((code, output.getvalue()), (0, ""))
        self.assertFalse(self.store.exists())


def _git(cwd: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.email=test@example.invalid", "-c", "user.name=test",
         "-c", "commit.gpgsign=false", *arguments],
        check=True, capture_output=True,
    )


class CommentsHookTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.home = self.base / "home"
        self.home.mkdir()
        patcher = patch.dict(os.environ, {"HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-q")
        bkf_comments.set_enforcement(True)

    def write(self, name: str, text: str, root: Path | None = None) -> Path:
        path = (root or self.repo) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def edit(self, path: Path, cwd: Path | None = None, **extra: object) -> dict:
        return {
            "hook_event_name": "PostToolUse", "session_id": "s", "cwd": str(cwd or self.repo),
            "tool_name": "Edit", "tool_input": {"file_path": str(path)}, **extra,
        }

    def patch_edit(self, names: list[str], cwd: Path | None = None) -> dict:
        command = "*** Begin Patch\n" + "".join(f"*** Update File: {name}\n@@\n+x\n" for name in names) + "*** End Patch\n"
        return {
            "hook_event_name": "PostToolUse", "session_id": "s", "cwd": str(cwd or self.repo),
            "tool_name": "apply_patch", "tool_input": {"command": command},
        }

    def run_hook(self, data: dict) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.stdin", io.StringIO(json.dumps(data))), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = hook_events.main(["comments"])
        return code, out.getvalue(), err.getvalue()

    def test_off_prints_nothing_and_imports_no_parser_and_calls_no_git(self) -> None:
        bkf_comments.set_enforcement(False)
        path = self.write("a.py", "x = 1  # note\n")
        with patch.dict(sys.modules, {"tree_sitter_python": None}), \
                patch("bkf_comments._git", side_effect=AssertionError("git was called")):
            self.assertIsNone(comments_hook.handle(self.edit(path)))
            self.assertEqual(self.run_hook(self.edit(path)), (0, "", ""))

    def test_on_blocks_with_the_findings_of_the_edited_file(self) -> None:
        path = self.write("a.py", "x = 1  # note\n")
        code, out, err = self.run_hook(self.edit(path))
        self.assertEqual((code, err), (0, ""))
        decision = json.loads(out)
        self.assertEqual(decision["decision"], "block")
        reason = decision["reason"]
        self.assertIn("a.py: 1 comment", reason)
        self.assertIn("  1: # note", reason)
        self.assertIn("fix: delete it;", reason)
        self.assertIn("does not land while a comment remains", reason)

    def test_on_without_findings_prints_nothing(self) -> None:
        path = self.write("a.py", "x = 1\n")
        self.assertEqual(self.run_hook(self.edit(path)), (0, "", ""))

    def test_a_subagent_edit_is_checked_too(self) -> None:
        path = self.write("a.py", "x = 1  # note\n")
        output = comments_hook.handle(self.edit(path, agent_id="agent-1"))
        self.assertEqual(output["decision"], "block")

    def test_two_files_in_one_apply_patch_are_both_named(self) -> None:
        self.write("a.py", "x = 1  # one\n")
        self.write("b.py", "y = 2  # two\n")
        reason = comments_hook.handle(self.patch_edit(["a.py", "b.py"]))["reason"]
        self.assertIn("a.py: 1 comment", reason)
        self.assertIn("b.py: 1 comment", reason)

    def test_a_file_in_a_linked_worktree_is_named_relative_to_that_worktree(self) -> None:
        self.write("seed.txt", "seed\n")
        _git(self.repo, "add", "seed.txt")
        _git(self.repo, "commit", "-q", "-m", "seed")
        worktree = self.base / "linked"
        _git(self.repo, "worktree", "add", "-q", "-b", "task/linked", str(worktree), "HEAD")
        path = self.write("pkg/c.py", "# note\n", root=worktree)
        reason = comments_hook.handle(self.edit(path, cwd=worktree))["reason"]
        self.assertIn("pkg/c.py: 1 comment", reason)
        self.assertNotIn(str(self.repo), reason)

    def test_an_ignored_file_is_passed_over(self) -> None:
        self.write(".gitignore", "ignored.py\n")
        path = self.write("ignored.py", "# note\n")
        self.assertIsNone(comments_hook.handle(self.edit(path)))

    def test_a_skipped_file_is_passed_over(self) -> None:
        self.write(".plan-run.json", json.dumps({"comments": {"skip": ["skipped.py"]}}))
        path = self.write("skipped.py", "# note\n")
        self.assertIsNone(comments_hook.handle(self.edit(path)))

    def test_a_file_in_no_repository_is_passed_over(self) -> None:
        loose = self.base / "loose"
        path = self.write("d.py", "# note\n", root=loose)
        self.assertIsNone(comments_hook.handle(self.edit(path, cwd=loose)))

    def test_a_deleted_or_non_code_file_is_passed_over(self) -> None:
        text = self.write("notes.txt", "# note\n")
        self.assertIsNone(comments_hook.handle(self.edit(text)))
        self.assertIsNone(comments_hook.handle(self.edit(self.repo / "gone.py")))

    def test_more_than_ten_comments_in_a_file_show_ten_and_the_total(self) -> None:
        path = self.write("a.py", "".join(f"# n{number}\n" for number in range(1, 13)))
        reason = comments_hook.handle(self.edit(path))["reason"]
        self.assertIn("a.py: 12 comments", reason)
        self.assertIn("  10: # n10", reason)
        self.assertNotIn("  11: # n11", reason)
        self.assertIn("  ... 2 more", reason)

    def test_a_settings_error_is_reported_without_blocking_the_host(self) -> None:
        path = self.write("a.py", "x = 1  # note\n")
        self.write(".plan-run.json", "{not json")
        code, out, err = self.run_hook(self.edit(path))
        self.assertEqual(code, 0)
        self.assertIn("bkf hook comments failed", out)
        self.assertNotIn('"decision"', out)
        self.assertIn("bkf hook comments failed", err)

    def test_probe_answers_without_checking_anything(self) -> None:
        path = self.write("a.py", "x = 1  # note\n")
        code, out, _ = self.run_hook({"hook_event_name": "BKFProbe", "probe": True, "cwd": str(self.repo)})
        self.assertEqual((code, out), (0, '{"probe":"ok"}\n'))
        self.assertTrue(path.exists())


class StopCommentsTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.state = self.base / "state"
        self.home = self.base / "home"
        self.home.mkdir()
        patcher = patch.dict(os.environ, {"HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        _git(self.base, "init", "-q")
        self.root = self.base / "bundle"
        self.root.mkdir()
        (self.root / "MAP.md").write_text(MAP)
        (self.root / "guide.md").write_text(DOC)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(generate_inventory.main([str(self.root), "--write"]), 0)
        self.commit()
        bkf_comments.set_enforcement(True)

    def commit(self) -> None:
        _git(self.base, "add", "-A")
        _git(self.base, "commit", "-q", "-m", "change")

    def snapshot(self, session: str = "s", cwd: Path | None = None) -> None:
        hook_events.snapshot({"session_id": session, "cwd": str(cwd or self.base)}, self.state)

    def write(self, name: str, text: str, root: Path | None = None) -> Path:
        path = (root or self.base) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def stop(self, session: str = "s", cwd: Path | None = None) -> dict | None:
        return hook_events.stop({"session_id": session, "cwd": str(cwd or self.base)}, self.state)

    def stale_document(self) -> None:
        (self.root / "new.md").write_text(DOC.replace("A guide.", "A new guide."))

    def test_a_file_written_without_the_edit_tools_is_reported(self) -> None:
        self.snapshot()
        self.write("pkg/a.py", "x = 1  # note\n")
        result = self.stop()
        self.assertEqual(result["decision"], "block")
        self.assertIn("pkg/a.py: 1 comment", result["reason"])
        self.assertIn("  1: # note", result["reason"])
        self.assertTrue(result["reason"].endswith(bkf_comments.FIX_LINE))

    def test_an_untouched_file_with_comments_is_not_reported(self) -> None:
        self.write("old.py", "# committed before the session\n")
        self.commit()
        self.snapshot()
        self.write("new.py", "x = 1\n")
        self.assertIsNone(self.stop())

    def test_a_committed_change_of_the_session_is_reported(self) -> None:
        self.snapshot()
        self.write("c.py", "# note\n")
        self.commit()
        result = self.stop()
        self.assertEqual(result["decision"], "block")
        self.assertIn("c.py: 1 comment", result["reason"])

    def test_a_session_that_changed_only_code_in_a_repository_without_a_bundle_is_checked(self) -> None:
        plain = self.base / "plain"
        plain.mkdir()
        _git(plain, "init", "-q")
        self.snapshot(session="p", cwd=plain)
        self.write("x.py", "# note\n", root=plain)
        result = self.stop(session="p", cwd=plain)
        self.assertEqual(result["decision"], "block")
        self.assertIn("x.py: 1 comment", result["reason"])

    def test_a_bundle_problem_and_comments_are_reported_together(self) -> None:
        self.snapshot()
        self.stale_document()
        self.write("a.py", "# note\n")
        reason = self.stop()["reason"]
        self.assertIn("bkf inventory", reason)
        self.assertIn("a.py: 1 comment", reason)
        self.assertLess(reason.index("bkf inventory"), reason.index("a.py: 1 comment"))

    def test_a_long_bundle_problem_keeps_the_comments_total_and_fix_line(self) -> None:
        self.snapshot()
        self.stale_document()
        self.write("a.py", "# note\n")
        with patch.object(hook_events, "problems", return_value=["x" * 5000]):
            reason = self.stop()["reason"]
        self.assertLessEqual(len(reason), hook_events.REASON_LIMIT)
        self.assertIn("BKF comments: 1 comment in 1 file", reason)
        self.assertTrue(reason.endswith(bkf_comments.FIX_LINE))

    def test_at_most_ten_comments_per_file_and_twenty_in_all_are_listed(self) -> None:
        self.snapshot()
        for name in ("a.py", "b.py", "c.py"):
            self.write(name, "".join(f"# n{number}\n" for number in range(1, 13)))
        reason = self.stop()["reason"]
        self.assertIn("BKF comments: 36 comments in 3 files", reason)
        self.assertEqual(len(re.findall(r"^  \d+: ", reason, re.MULTILINE)), 20)
        self.assertIn("a.py: 12 comments", reason)
        self.assertIn("  ... 2 more", reason)
        self.assertIn("c.py: 12 comments\n  ... 12 more", reason)

    def test_the_second_stop_does_not_block_again(self) -> None:
        self.snapshot()
        self.write("a.py", "# note\n")
        self.assertEqual(self.stop()["decision"], "block")
        self.assertIsNone(self.stop())
        self.assertFalse((self.state / "s.touched").exists())

    def test_off_reports_no_comments(self) -> None:
        bkf_comments.set_enforcement(False)
        self.snapshot()
        self.write("a.py", "# note\n")
        self.assertIsNone(self.stop())

    def test_off_with_the_module_missing_reports_only_the_bundle_problems(self) -> None:
        self.snapshot()
        self.stale_document()
        self.write("a.py", "# note\n")
        with patch.dict(sys.modules, {"bkf_comments": None}):
            reason = self.stop()["reason"]
        self.assertIn("bkf inventory", reason)
        self.assertNotIn("a.py", reason)
        self.assertNotIn("BKF comments", reason)

    def test_off_with_the_parser_missing_does_not_import_it(self) -> None:
        bkf_comments.set_enforcement(False)
        self.snapshot()
        self.write("a.py", "# note\n")
        with patch.dict(sys.modules, {"tree_sitter_python": None}):
            self.assertIsNone(self.stop())

    def test_on_with_bad_settings_still_reports_the_bundle_problem(self) -> None:
        self.snapshot()
        self.stale_document()
        self.write(".plan-run.json", "{not json")
        reason = self.stop()["reason"]
        self.assertIn("bkf inventory", reason)
        self.assertIn("BKF comments were not checked", reason)
        self.assertIn(".plan-run.json cannot be read as JSON", reason)

    def test_on_with_an_unexpected_scanner_error_still_reports_the_bundle_problem(self) -> None:
        self.snapshot()
        self.stale_document()
        self.write("a.py", "# note\n")
        with patch.object(bkf_comments, "find_comments", side_effect=RuntimeError("boom")):
            reason = self.stop()["reason"]
        self.assertIn("bkf inventory", reason)
        self.assertIn("BKF comments were not checked: boom", reason)

    def test_on_with_the_parser_missing_still_reports_the_bundle_problem(self) -> None:
        self.snapshot()
        self.stale_document()
        self.write("a.py", "# note\n")
        with patch.dict(sys.modules, {"tree_sitter_python": None}):
            reason = self.stop()["reason"]
        self.assertIn("bkf inventory", reason)
        self.assertIn("BKF comments were not checked", reason)
        self.assertIn("not installed", reason)


if __name__ == "__main__":
    unittest.main()
