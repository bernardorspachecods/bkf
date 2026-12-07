from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

TOOLING = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLING))
import context_hook
import hook_events
import mission_hook


class ContextHookTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.transcript = self.home / "transcript.jsonl"

    def assistant(self, tokens: int, **usage: int) -> dict:
        totals = {"input_tokens": tokens, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
        totals.update(usage)
        return {"type": "assistant", "message": {"usage": totals}}

    def warning(self, **extra) -> dict | None:
        data = {
            "hook_event_name": "PostToolUse",
            "session_id": "session/one",
            "transcript_path": str(self.transcript),
        }
        data.update(extra)
        return context_hook.handle(data, self.home)

    def write_transcript(self, *entries: dict) -> None:
        self.transcript.write_text("".join(json.dumps(item) + "\n" for item in entries), encoding="utf-8")

    def test_config_defaults_and_overrides_independently(self) -> None:
        self.assertEqual(context_hook.load_config(self.home), {
            "warn_percent": 45, "compact_percent": 55, "window_tokens": 1_000_000,
        })
        config = self.home / ".agent-hooks" / "context.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"warn_percent": 30, "compact_percent": "bad", "window_tokens": 1000}))
        self.assertEqual(context_hook.load_config(self.home), {
            "warn_percent": 30, "compact_percent": 55, "window_tokens": 1000,
        })

    def test_below_threshold_is_silent_and_threshold_warns_once(self) -> None:
        self.write_transcript(self.assistant(449_999))
        self.assertIsNone(self.warning())
        self.write_transcript(self.assistant(450_000))
        output = self.warning()
        self.assertEqual(output["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        message = output["hookSpecificOutput"]["additionalContext"]
        self.assertIn("45%", message)
        self.assertIn("55%", message)
        self.assertIn(str(self.home / ".agent-hooks" / "continue" / "session_one.md"), message)
        self.assertNotIn("bkf plan", message)
        self.assertIsNone(self.warning())

    def test_usage_adds_cache_tokens_and_subagent_is_ignored(self) -> None:
        self.write_transcript(self.assistant(350_000, cache_creation_input_tokens=50_000, cache_read_input_tokens=50_000))
        self.assertIsNone(self.warning(agent_id="subagent"))
        self.assertFalse((self.home / ".agent-hooks" / "state").exists())
        output = self.warning()
        self.assertIn("45%", output["hookSpecificOutput"]["additionalContext"])

    def test_sidechain_and_precompact_assistant_are_ignored(self) -> None:
        self.write_transcript(
            self.assistant(750_000),
            {"type": "system", "subtype": "compact_boundary"},
            {**self.assistant(900_000), "isSidechain": True},
        )
        self.assertIsNone(self.warning())
        self.write_transcript(
            self.assistant(750_000),
            {"type": "system", "subtype": "compact_boundary"},
            {**self.assistant(350_000), "isSidechain": True},
            self.assistant(450_000),
        )
        self.assertIsNotNone(self.warning())

    def test_final_warning_comes_three_points_before_compaction_once(self) -> None:
        self.write_transcript(self.assistant(450_000))
        self.assertIn("BKF context hook", self.warning()["hookSpecificOutput"]["additionalContext"])
        self.write_transcript(self.assistant(519_999))
        self.assertIsNone(self.warning())
        self.write_transcript(self.assistant(520_000))
        message = self.warning()["hookSpecificOutput"]["additionalContext"]
        self.assertIn("rewrite the continuation message", message)
        self.assertIn(str(self.home / ".agent-hooks" / "continue" / "session_one.md"), message)
        self.assertIn("If you coordinate an agentic-work plan, first update it with bkf plan decide and bkf plan resume", message)
        self.assertIn("bkf plan resume", message)
        self.assertIn("bkf plan status", message)
        self.write_transcript(self.assistant(530_000))
        self.assertIsNone(self.warning())

    def test_a_jump_past_both_thresholds_sends_only_the_first_warning(self) -> None:
        self.write_transcript(self.assistant(530_000))
        self.assertIn("read ~/.claude/skills/before-context-loss", self.warning()["hookSpecificOutput"]["additionalContext"])
        self.write_transcript(self.assistant(540_000))
        self.assertIsNone(self.warning())

    def test_compaction_clears_both_warnings(self) -> None:
        self.write_transcript(self.assistant(450_000))
        self.warning()
        self.write_transcript(self.assistant(520_000))
        self.warning()
        context_hook.handle({"hook_event_name": "SessionStart", "source": "compact", "session_id": "session/one"}, self.home)
        self.write_transcript(self.assistant(450_000))
        self.assertIsNotNone(self.warning())
        self.write_transcript(self.assistant(520_000))
        self.assertIsNotNone(self.warning())

    def test_resume_injects_content_moves_file_and_clears_mark(self) -> None:
        continue_dir = self.home / ".agent-hooks" / "continue"
        continue_dir.mkdir(parents=True)
        continuation = continue_dir / "session_one.md"
        continuation.write_text("Continue by finishing the parser.", encoding="utf-8")
        state = self.home / ".agent-hooks" / "state"
        mark = hook_events._state("session/one", "context-warned", state)
        mark.parent.mkdir(parents=True)
        mark.write_text("warned\n")
        output = context_hook.handle({"hook_event_name": "SessionStart", "source": "compact", "session_id": "session/one"}, self.home)
        payload = output["hookSpecificOutput"]
        self.assertEqual(payload["hookEventName"], "SessionStart")
        self.assertIn("just compacted", payload["additionalContext"])
        self.assertIn("Continue by finishing the parser.", payload["additionalContext"])
        moved = list((continue_dir / "used").glob("session_one.*.md"))
        self.assertEqual(len(moved), 1)
        self.assertFalse(continuation.exists())
        self.assertFalse(mark.exists())

    def test_resume_without_continuation_after_warning_reports_system_message(self) -> None:
        state = self.home / ".agent-hooks" / "state"
        mark = hook_events._state("s", "context-warned", state)
        mark.parent.mkdir(parents=True)
        mark.write_text("warned\n")
        output = context_hook.handle({"hook_event_name": "SessionStart", "source": "compact", "session_id": "s"}, self.home)
        self.assertEqual(output, {"systemMessage": "bkf context: compacted without a continuation message"})
        self.assertFalse(mark.exists())

    def prompt(self, text: str, **extra) -> dict | None:
        data = {"hook_event_name": "UserPromptSubmit", "session_id": "s", "prompt": text}
        data.update(extra)
        return context_hook.handle(data, self.home)

    def compact(self, session_id: str = "s") -> dict | None:
        return context_hook.handle({"hook_event_name": "SessionStart", "source": "compact", "session_id": session_id}, self.home)

    claude_reminder = mission_hook.reminder(mission_hook.CLAUDE_SKILLS)

    def test_mission_command_is_reminded_after_every_compaction(self) -> None:
        self.prompt("  /mission fix the login bug")
        for _ in range(2):
            payload = self.compact()["hookSpecificOutput"]
            self.assertEqual(payload["hookEventName"], "SessionStart")
            self.assertEqual(payload["additionalContext"], self.claude_reminder)
        self.assertIsNone(self.compact("other"))

    def test_only_the_mission_command_typed_by_the_user_starts_mission_mode(self) -> None:
        self.prompt("/missionary work")
        self.prompt("please /mission")
        self.prompt("/mission", agent_id="sub")
        self.assertIsNone(self.compact())
        self.prompt("/mission")
        self.assertIsNotNone(self.compact())

    def test_mission_reminder_follows_continuation_and_keeps_missing_note_message(self) -> None:
        self.prompt("/mission")
        continue_dir = self.home / ".agent-hooks" / "continue"
        continue_dir.mkdir(parents=True)
        (continue_dir / "s.md").write_text("Finish the parser.", encoding="utf-8")
        context = self.compact()["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Finish the parser.", context)
        self.assertTrue(context.endswith(self.claude_reminder))
        warned = hook_events._state("s", "context-warned", self.home / ".agent-hooks" / "state")
        warned.write_text("warned\n")
        output = self.compact()
        self.assertEqual(output["systemMessage"], "bkf context: compacted without a continuation message")
        self.assertEqual(output["hookSpecificOutput"]["additionalContext"], self.claude_reminder)

    def test_noncompact_session_start_and_malformed_transcript_are_silent(self) -> None:
        self.assertIsNone(context_hook.handle({"hook_event_name": "SessionStart", "source": "startup", "session_id": "s"}, self.home))
        self.transcript.write_text('{"type":"assistant"}\nnot json\n')
        self.assertIsNone(self.warning())

    def subagent_file(self, agent_id: str, *entries: dict) -> None:
        path = self.home / "transcript" / "subagents" / f"agent-{agent_id}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(item) + "\n" for item in entries), encoding="utf-8")

    def agent_call(self, tool_response: object = {"agentId": "a1b2c3"}, tool_name: str = "Agent", **extra) -> dict | None:
        data = {
            "hook_event_name": "PostToolUse",
            "session_id": "session/one",
            "transcript_path": str(self.transcript),
            "tool_name": tool_name,
            "tool_response": tool_response,
        }
        data.update(extra)
        return context_hook.handle(data, self.home)

    @staticmethod
    def compact_line(pre_tokens: object = 600_000) -> dict:
        line = {"type": "system", "subtype": "compact_boundary"}
        if pre_tokens is not None:
            line["compactMetadata"] = {"preTokens": pre_tokens, "postTokens": 20_000, "trigger": "auto"}
        return line

    @staticmethod
    def notice_text(agent_id: str, count: int, detail: str) -> str:
        return (
            f"BKF context hook: subagent {agent_id} was compacted {count} time(s) before it handed back{detail}. "
            'Unit was probably too big, learn from it for the next units. "Keep units small"'
        )

    def test_compacted_subagent_gives_notice_with_count_and_largest_pre(self) -> None:
        self.write_transcript(self.assistant(10_000))
        self.subagent_file("a1b2c3", self.compact_line(600_000), {"type": "assistant"}, self.compact_line(700_000))
        output = self.agent_call()
        self.assertEqual(output["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        self.assertEqual(
            output["hookSpecificOutput"]["additionalContext"],
            self.notice_text("a1b2c3", 2, " (largest context before compaction: 700000 tokens)"),
        )

    def test_task_tool_gives_notice_too(self) -> None:
        self.write_transcript(self.assistant(10_000))
        self.subagent_file("a1b2c3", self.compact_line(600_000))
        output = self.agent_call(tool_name="Task")
        self.assertEqual(
            output["hookSpecificOutput"]["additionalContext"],
            self.notice_text("a1b2c3", 1, " (largest context before compaction: 600000 tokens)"),
        )

    def test_missing_pre_tokens_drops_the_detail(self) -> None:
        self.write_transcript(self.assistant(10_000))
        self.subagent_file("a1b2c3", self.compact_line(None), self.compact_line("big"))
        output = self.agent_call()
        self.assertEqual(output["hookSpecificOutput"]["additionalContext"], self.notice_text("a1b2c3", 2, ""))

    def test_uncompacted_subagent_gives_nothing(self) -> None:
        self.write_transcript(self.assistant(10_000))
        self.subagent_file("a1b2c3", {"type": "assistant", "message": {}})
        self.assertIsNone(self.agent_call())

    def test_other_tools_bad_ids_and_subagent_calls_give_nothing(self) -> None:
        self.write_transcript(self.assistant(10_000))
        self.subagent_file("a1b2c3", self.compact_line(600_000))
        self.assertIsNone(self.agent_call(tool_name="Bash"))
        for response in ({"agentId": "../a1b2c3"}, {"agentId": "a1b2c3\n"}, {"agentId": None}, {"agentId": 12}, {}, "a1b2c3"):
            with self.subTest(response=response):
                self.assertIsNone(self.agent_call(tool_response=response))
        self.assertIsNone(self.agent_call(agent_id="parent"))

    def test_missing_subagent_file_gives_nothing(self) -> None:
        self.write_transcript(self.assistant(10_000))
        self.assertIsNone(self.agent_call())

    def test_notice_and_warning_on_one_call_are_joined(self) -> None:
        self.write_transcript(self.assistant(450_000))
        self.subagent_file("a1b2c3", self.compact_line(600_000))
        message = self.agent_call()["hookSpecificOutput"]["additionalContext"]
        notice, warning = message.split("\n\n", 1)
        self.assertEqual(notice, self.notice_text("a1b2c3", 1, " (largest context before compaction: 600000 tokens)"))
        self.assertIn("BKF context hook: context is at 45% of the window.", warning)
        self.assertTrue((self.home / ".agent-hooks" / "state" / "session_one.context-warned").exists())

    def test_notice_alone_leaves_warning_state_untouched(self) -> None:
        self.write_transcript(self.assistant(10_000))
        self.subagent_file("a1b2c3", self.compact_line(600_000))
        self.assertIsNotNone(self.agent_call())
        state = self.home / ".agent-hooks" / "state"
        self.assertFalse((state / "session_one.context-warned").exists())
        self.assertFalse((state / "session_one.context-final").exists())

    def test_dispatch_routes_context_event_and_probe_imports(self) -> None:
        self.assertIn("context", hook_events.EVENTS)
        with patch.object(context_hook, "handle", return_value={"systemMessage": "routed"}) as handle:
            with patch.object(hook_events, "STATE_DIR", self.home / ".agent-hooks" / "state"):
                from io import StringIO
                import contextlib

                out = StringIO()
                with patch.object(sys, "stdin", StringIO(json.dumps({"hook_event_name": "SessionStart", "source": "other"}))), contextlib.redirect_stdout(out):
                    self.assertEqual(hook_events.main(["context"]), 0)
                self.assertEqual(json.loads(out.getvalue()), {"systemMessage": "routed"})
                handle.assert_called_once()
        with patch("importlib.import_module", wraps=__import__("importlib").import_module) as importer:
            hook_events._probe("context")
            importer.assert_called_once_with("context_hook")

    def agy_planner(self, tokens: int, cache_read: int | None = 0, **extra) -> dict:
        entry: dict = {"type": "PLANNER_RESPONSE", "input_tokens": tokens}
        if cache_read is not None:
            entry["cache_read_tokens"] = cache_read
        entry.update(extra)
        return entry

    def agy_pre_invocation(self, **extra) -> dict | None:
        data = {
            "hookEventName": "PreInvocation",
            "conversationId": "agy/session-1",
            "transcriptPath": str(self.transcript),
        }
        data.update(extra)
        return context_hook.handle(data, self.home)

    def test_agy_ignores_non_pre_invocation_events(self) -> None:
        self.write_transcript(self.agy_planner(500_000))
        self.assertIsNone(context_hook.handle({"hookEventName": "PostInvocation", "conversationId": "agy/session-1", "transcriptPath": str(self.transcript)}, self.home))
        self.assertIsNone(context_hook.handle({"conversationId": "agy/session-1", "transcriptPath": str(self.transcript)}, self.home))

    def test_agy_sums_input_and_cache_read_and_ignores_pre_checkpoint(self) -> None:
        self.write_transcript(
            self.agy_planner(800_000),
            {"type": "CONTEXT_CHECKPOINT", "step_index": 3},
            {"type": "USER_MESSAGE", "content": "hi"},
            self.agy_planner(200_000, cache_read=250_000),
        )
        self.assertIsNone(self.agy_pre_invocation())
        output = self.agy_pre_invocation()
        self.assertIsNotNone(output)
        self.assertNotIn("hookSpecificOutput", output)
        self.assertNotIn("systemMessage", output)
        message = output["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("45%", message)
        self.assertIn("~/.agents/skills/before-context-loss/SKILL.md", message)

    def test_agy_optional_cache_read_and_malformed_usage_ignored(self) -> None:
        self.write_transcript(self.agy_planner(450_000, cache_read=None))
        output = self.agy_pre_invocation()
        self.assertIn("45%", output["injectSteps"][0]["systemMessage"]["systemMessage"])

        for bad in (
            {"type": "PLANNER_RESPONSE"},
            {"type": "PLANNER_RESPONSE", "input_tokens": True},
            {"type": "PLANNER_RESPONSE", "input_tokens": -1},
            {"type": "PLANNER_RESPONSE", "input_tokens": 500_000, "cache_read_tokens": False},
            {"type": "PLANNER_RESPONSE", "input_tokens": 500_000, "cache_read_tokens": -5},
        ):
            with self.subTest(bad=bad):
                self.write_transcript(bad)
                self.assertIsNone(self.agy_pre_invocation())

    def test_agy_first_and_final_warnings_and_peak_tracking(self) -> None:
        self.write_transcript(self.agy_planner(449_999))
        self.assertIsNone(self.agy_pre_invocation())

        self.write_transcript(self.agy_planner(450_000))
        output = self.agy_pre_invocation()
        msg1 = output["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("45%", msg1)
        self.assertIn("~/.agents/skills/before-context-loss/SKILL.md", msg1)
        self.assertIn(str(self.home / ".agent-hooks" / "continue" / "agy_session-1.md"), msg1)
        self.assertNotIn("bkf plan", msg1)

        warned = hook_events._state("agy/session-1", "context-warned", self.home / ".agent-hooks" / "state")
        self.assertEqual(json.loads(warned.read_text(encoding="utf-8")), {"peak": 450_000})

        self.write_transcript(self.agy_planner(490_000))
        self.assertIsNone(self.agy_pre_invocation())
        self.assertEqual(json.loads(warned.read_text(encoding="utf-8")), {"peak": 490_000})

        self.write_transcript(self.agy_planner(520_000))
        output2 = self.agy_pre_invocation()
        msg2 = output2["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("rewrite the continuation message", msg2)
        self.assertIn("bkf plan decide", msg2)
        self.assertIn("bkf plan resume", msg2)
        self.assertIn("bkf plan status", msg2)
        self.assertEqual(json.loads(warned.read_text(encoding="utf-8")), {"peak": 520_000})

        self.write_transcript(self.agy_planner(540_000))
        self.assertIsNone(self.agy_pre_invocation())
        self.assertEqual(json.loads(warned.read_text(encoding="utf-8")), {"peak": 540_000})

    def test_agy_jump_past_both_thresholds_sends_only_first_warning(self) -> None:
        self.write_transcript(self.agy_planner(530_000))
        output = self.agy_pre_invocation()
        msg = output["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("~/.agents/skills/before-context-loss/SKILL.md", msg)
        self.write_transcript(self.agy_planner(540_000))
        self.assertIsNone(self.agy_pre_invocation())

    def test_agy_checkpoint_restores_archives_and_does_not_refire(self) -> None:
        continue_dir = self.home / ".agent-hooks" / "continue"
        continue_dir.mkdir(parents=True)
        continuation = continue_dir / "agy_session-1.md"
        continuation.write_text("Resume from step 4.", encoding="utf-8")

        state = self.home / ".agent-hooks" / "state"
        warned = hook_events._state("agy/session-1", "context-warned", state)
        final = hook_events._state("agy/session-1", "context-final", state)
        warned.parent.mkdir(parents=True)
        warned.write_text(json.dumps({"peak": 530_000}))
        final.write_text("warned\n")

        self.write_transcript(
            self.agy_planner(530_000),
            {"type": "CHECKPOINT", "step_index": 7},
            self.agy_planner(50_000),
        )
        output = self.agy_pre_invocation()
        restored = output["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("just compacted", restored)
        self.assertIn("Resume from step 4.", restored)
        self.assertFalse(continuation.exists())
        self.assertEqual(len(list((continue_dir / "used").glob("agy_session-1.*.md"))), 1)
        self.assertFalse(warned.exists())
        self.assertFalse(final.exists())

        compacted = hook_events._state("agy/session-1", "context-compacted", state)
        self.assertEqual(compacted.read_text(encoding="utf-8").strip(), "7")

        self.assertIsNone(self.agy_pre_invocation())

    def test_agy_checkpoint_fallback_index_and_compact_type(self) -> None:
        continue_dir = self.home / ".agent-hooks" / "continue"
        continue_dir.mkdir(parents=True)
        (continue_dir / "agy_session-1.md").write_text("Continue after compact.", encoding="utf-8")

        self.write_transcript(
            self.agy_planner(500_000),
            {"type": "auto_compact_boundary"},
            self.agy_planner(40_000),
        )
        output = self.agy_pre_invocation()
        self.assertIn("Continue after compact.", output["injectSteps"][0]["systemMessage"]["systemMessage"])
        self.assertIsNone(self.agy_pre_invocation())

    def test_agy_token_drop_detects_compaction_and_missing_note_uses_user_markdown(self) -> None:
        self.write_transcript(self.agy_planner(500_000))
        self.assertIsNotNone(self.agy_pre_invocation())

        self.write_transcript(self.agy_planner(249_999))
        output = self.agy_pre_invocation()
        self.assertEqual(
            output,
            {
                "injectSteps": [
                    {
                        "systemMessage": {
                            "systemMessage": "",
                            "metadata": {"user_markdown": "bkf context: compacted without a continuation message"},
                        }
                    }
                ]
            },
        )
        warned = hook_events._state("agy/session-1", "context-warned", self.home / ".agent-hooks" / "state")
        self.assertFalse(warned.exists())

    def test_agy_mission_is_reminded_with_the_agy_skill_path_after_compaction(self) -> None:
        reminder = mission_hook.reminder(mission_hook.AGY_SKILLS)
        self.write_transcript(self.agy_planner(10_000))
        self.assertIsNone(self.agy_pre_invocation(lastUserInput="/mission fix the parser"))
        self.write_transcript(self.agy_planner(10_000), {"type": "CHECKPOINT", "step_index": 2}, self.agy_planner(5_000))
        self.assertEqual(
            self.agy_pre_invocation(lastUserInput="continue"),
            {"injectSteps": [{"systemMessage": {"systemMessage": reminder}}]},
        )

        self.write_transcript(self.agy_planner(500_000))
        self.assertIsNotNone(self.agy_pre_invocation())
        self.write_transcript(self.agy_planner(500_000), {"type": "CHECKPOINT", "step_index": 9}, self.agy_planner(5_000))
        self.assertEqual(
            self.agy_pre_invocation()["injectSteps"][0]["systemMessage"],
            {"systemMessage": reminder, "metadata": {"user_markdown": "bkf context: compacted without a continuation message"}},
        )

    def test_agy_without_mission_compaction_without_warning_is_silent(self) -> None:
        self.write_transcript(self.agy_planner(10_000))
        self.agy_pre_invocation(lastUserInput="/missionary")
        self.write_transcript(self.agy_planner(10_000), {"type": "CHECKPOINT", "step_index": 2}, self.agy_planner(5_000))
        self.assertIsNone(self.agy_pre_invocation())

    def test_agy_rearms_warnings_after_compaction(self) -> None:
        self.write_transcript(self.agy_planner(450_000))
        self.assertIsNotNone(self.agy_pre_invocation())
        self.write_transcript(self.agy_planner(520_000))
        self.assertIsNotNone(self.agy_pre_invocation())

        continue_dir = self.home / ".agent-hooks" / "continue"
        continue_dir.mkdir(parents=True)
        (continue_dir / "agy_session-1.md").write_text("Next phase.", encoding="utf-8")
        self.write_transcript(
            self.agy_planner(520_000),
            {"type": "CHECKPOINT", "step_index": 10},
            self.agy_planner(450_000),
        )
        restored = self.agy_pre_invocation()
        self.assertIn("Next phase.", restored["injectSteps"][0]["systemMessage"]["systemMessage"])

        warn_again = self.agy_pre_invocation()
        self.assertIn("45%", warn_again["injectSteps"][0]["systemMessage"]["systemMessage"])
        self.write_transcript(
            self.agy_planner(520_000),
            {"type": "CHECKPOINT", "step_index": 10},
            self.agy_planner(520_000),
        )
        final_again = self.agy_pre_invocation()
        self.assertIn("rewrite the continuation message", final_again["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_agy_tolerant_of_legacy_plain_text_warned_file(self) -> None:
        state = self.home / ".agent-hooks" / "state"
        warned = hook_events._state("agy/session-1", "context-warned", state)
        warned.parent.mkdir(parents=True)
        warned.write_text("warned\n", encoding="utf-8")

        self.write_transcript(self.agy_planner(480_000))
        self.assertIsNone(self.agy_pre_invocation())
        self.assertEqual(json.loads(warned.read_text(encoding="utf-8")), {"peak": 480_000})


if __name__ == "__main__":
    unittest.main()
