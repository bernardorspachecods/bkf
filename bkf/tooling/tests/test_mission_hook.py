from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import context_hook
import mission_hook


def claude_text(text: str, sidechain: bool = False) -> dict:
    return {"type": "assistant", "isSidechain": sidechain, "message": {"content": [{"type": "text", "text": text}]}}


def claude_tool_use(name: str = "Read", sidechain: bool = False) -> dict:
    return {"type": "assistant", "isSidechain": sidechain, "message": {"content": [{"type": "tool_use", "id": "t1", "name": name, "input": {}}]}}


def claude_user_result(tool_use_result: dict) -> dict:
    return {
        "type": "user",
        "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]},
        "toolUseResult": tool_use_result,
    }


def claude_notification(task_id: str, status: str = "completed") -> dict:
    return {
        "type": "user",
        "message": {"content": f"<task-notification><task-id>{task_id}</task-id><status>{status}</status></task-notification>"},
    }


def claude_human(text: str) -> dict:
    return {"type": "user", "message": {"content": text}}


class MissionHookTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.transcript = self.home / "transcript.jsonl"
        self.transcript.write_text("", encoding="utf-8")
        self.report = self.home / ".agent-hooks" / "reports" / "mission.jsonl"

    def append(self, *entries: dict) -> None:
        with self.transcript.open("a", encoding="utf-8") as handle:
            for entry in entries:
                handle.write(json.dumps(entry) + "\n")

    def prompt(self, text: str) -> None:
        context_hook.handle(
            {"hook_event_name": "UserPromptSubmit", "session_id": "s", "prompt": text, "transcript_path": str(self.transcript)},
            self.home,
        )

    def stop(self, last: str, **extra) -> dict | None:
        data = {"hook_event_name": "Stop", "session_id": "s", "transcript_path": str(self.transcript), "last_assistant_message": last}
        data.update(extra)
        return context_hook.handle(data, self.home)

    def outcomes(self) -> list[dict]:
        return [json.loads(line) for line in self.report.read_text(encoding="utf-8").splitlines()]

    def test_no_mission_never_blocks(self) -> None:
        self.append(claude_text("All done, want me to continue?"))
        self.assertIsNone(self.stop("All done, want me to continue?"))
        self.assertFalse(self.report.exists())

    def test_alignment_stops_freely_until_the_start_lines(self) -> None:
        self.append(claude_text("**Stops for good:** old text before the mission"))
        self.prompt("/mission fix the parser")
        self.append(claude_text("What should happen to empty input?"))
        self.assertIsNone(self.stop("What should happen to empty input?"))
        self.assertFalse(self.report.exists())

    def test_work_stops_only_on_report_or_decision_and_records_narration(self) -> None:
        self.prompt("/mission")
        self.append(
            claude_text("**Stops for good:** a schema change.\n**Needed now:** nothing."),
            claude_text("Now reading the parser files."),
            claude_text("subagent chatter", sidechain=True),
            claude_text("Done with the parser, shall I go on?"),
        )
        blocked = self.stop("Done with the parser, shall I go on?")
        self.assertEqual(blocked, {"decision": "block", "reason": mission_hook.BLOCK_REASON})

        self.append(claude_text("**Goal met:** yes."))
        self.assertIsNone(self.stop("**Goal met:** yes."))
        self.append(claude_text("**Decision:** keep the old flag?"))
        self.assertIsNone(self.stop("**Decision:** keep the old flag?"))
        self.append(claude_text("Here is the answer to your question."))
        self.assertIsNone(self.stop("Here is the answer to your question.", stop_hook_active=True))

        outcomes = self.outcomes()
        self.assertEqual([entry["outcome"] for entry in outcomes], ["blocked", "report", "decision", "forced"])
        self.assertEqual(outcomes[0]["narration_words"], 5)
        self.assertEqual(outcomes[1]["narration_words"], 0)
        self.assertEqual(outcomes[1]["final_words"], 3)

    def test_start_lines_that_need_the_user_end_the_turn(self) -> None:
        self.prompt("/mission")
        start = "**Stops for good:** a schema change.\n**Needed now:** the staging password."
        self.append(claude_text(start))
        self.assertIsNone(self.stop(start))
        self.assertEqual(self.outcomes()[0]["outcome"], "start")
        self.append(claude_text("Working on it."))
        self.assertIsNotNone(self.stop("Working on it."))

    def test_start_lines_that_need_nothing_do_not_end_the_turn(self) -> None:
        self.prompt("/mission")
        for needed in ("nothing", "**nada**.", "", "None"):
            start = f"**Stops for good:** none.\n**Needed now:** {needed}\n\ndone"
            self.append(claude_text(start))
            self.assertIsNotNone(self.stop(start), needed)

    def test_agy_reads_planner_responses_and_continues(self) -> None:
        context_hook.handle(
            {"hookEventName": "PreInvocation", "conversationId": "agy/1", "lastUserInput": "/mission",
             "transcriptPath": str(self.transcript)},
            self.home,
        )
        self.append(
            {"type": "PLANNER_RESPONSE", "content": "**Stops for good:** x\n**Needed now:** nothing"},
            {"type": "PLANNER_RESPONSE", "content": "status update"},
        )
        data = {"hookEventName": "Stop", "conversationId": "agy/1", "transcriptPath": str(self.transcript)}
        self.assertIsNone(context_hook.handle({**data, "terminationReason": "USER_CANCELLED"}, self.home))
        self.assertEqual(
            context_hook.handle({**data, "terminationReason": "NO_TOOL_CALL"}, self.home),
            {"decision": "continue", "reason": mission_hook.BLOCK_REASON},
        )
        self.append({"type": "PLANNER_RESPONSE", "content": "still going"})
        self.assertIsNone(context_hook.handle({**data, "continuationActive": True}, self.home))

    def _start_work(self) -> None:
        self.prompt("/mission")
        self.append(claude_text("**Stops for good:** done.\n**Needed now:** nothing."))

    def test_pending_bash_launch_allows_stop(self) -> None:
        self._start_work()
        self.append(
            claude_tool_use("Bash"),
            claude_user_result({"backgroundTaskId": "bash-1"}),
            claude_text("Waiting for the build."),
        )
        self.assertIsNone(self.stop("Waiting for the build."))
        self.assertEqual(self.outcomes()[-1]["outcome"], "waiting")

    def test_pending_agent_launch_allows_stop(self) -> None:
        self._start_work()
        self.append(
            claude_tool_use("Agent"),
            claude_user_result({"status": "async_launched", "agentId": "agent-1"}),
            claude_text("Waiting for the subagent."),
        )
        self.assertIsNone(self.stop("Waiting for the subagent."))
        self.assertEqual(self.outcomes()[-1]["outcome"], "waiting")

    def test_launch_followed_by_notification_blocks_again(self) -> None:
        self._start_work()
        self.append(
            claude_tool_use("Bash"),
            claude_user_result({"backgroundTaskId": "bash-1"}),
            claude_notification("bash-1", "failed"),
            claude_text("Build failed, checking logs."),
        )
        self.assertEqual(
            self.stop("Build failed, checking logs."),
            {"decision": "block", "reason": mission_hook.BLOCK_REASON},
        )
        self.assertEqual(self.outcomes()[-1]["outcome"], "blocked")

    def test_launch_read_in_earlier_stop_remains_pending_in_later_stop(self) -> None:
        self._start_work()
        self.append(
            claude_tool_use("Bash"),
            claude_user_result({"backgroundTaskId": "bash-1"}),
            claude_text("Waiting."),
        )
        self.assertIsNone(self.stop("Waiting."))
        self.append(claude_text("Still waiting."))
        self.assertIsNone(self.stop("Still waiting."))
        self.append(claude_notification("bash-1", "stopped"), claude_text("Status update."))
        self.assertIsNotNone(self.stop("Status update."))
        self.assertEqual([entry["outcome"] for entry in self.outcomes()], ["waiting", "waiting", "blocked"])

    def test_monitor_result_does_not_count_as_background_launch(self) -> None:
        self._start_work()
        self.append(
            claude_tool_use("Monitor"),
            claude_user_result({"monitorId": "mon-1"}),
            claude_text("Watching logs."),
        )
        self.assertEqual(
            self.stop("Watching logs."),
            {"decision": "block", "reason": mission_hook.BLOCK_REASON},
        )
        self.assertEqual(self.outcomes()[-1]["outcome"], "blocked")

    def test_human_prompt_answered_without_tool_calls_is_allowed(self) -> None:
        self._start_work()
        self.assertIsNotNone(self.stop("Starting now."))
        self.append(claude_human("Why did you pick that module?"), claude_text("Because it owns the parser."))
        self.assertIsNone(self.stop("Because it owns the parser."))
        self.assertEqual(self.outcomes()[-1]["outcome"], "answer")

    def test_human_prompt_with_tool_call_and_status_is_blocked(self) -> None:
        self._start_work()
        self.assertIsNotNone(self.stop("Starting now."))
        self.append(
            claude_human("Check the config."),
            claude_tool_use("Read"),
            claude_user_result({"type": "text"}),
            claude_text("Reading the config now."),
        )
        self.assertEqual(
            self.stop("Reading the config now."),
            {"decision": "block", "reason": mission_hook.BLOCK_REASON},
        )
        self.assertEqual(self.outcomes()[-1]["outcome"], "blocked")

    def test_task_notification_alone_is_not_human_prompt(self) -> None:
        self._start_work()
        self.assertIsNotNone(self.stop("Starting now."))
        self.append(
            claude_notification("bash-99", "killed"),
            claude_text("Task bash-99 finished."),
        )
        self.assertEqual(
            self.stop("Task bash-99 finished."),
            {"decision": "block", "reason": mission_hook.BLOCK_REASON},
        )
        self.assertEqual(self.outcomes()[-1]["outcome"], "blocked")

    def test_agy_is_unaffected_by_waiting_and_answer_rules(self) -> None:
        context_hook.handle(
            {"hookEventName": "PreInvocation", "conversationId": "agy/2", "lastUserInput": "/mission",
             "transcriptPath": str(self.transcript)},
            self.home,
        )
        self.append(
            {"type": "PLANNER_RESPONSE", "content": "**Stops for good:** x\n**Needed now:** nothing"},
            claude_user_result({"backgroundTaskId": "bash-1"}),
            claude_human("Question?"),
            {"type": "PLANNER_RESPONSE", "content": "status update"},
        )
        data = {"hookEventName": "Stop", "conversationId": "agy/2", "transcriptPath": str(self.transcript)}
        self.assertEqual(
            context_hook.handle({**data, "terminationReason": "NO_TOOL_CALL"}, self.home),
            {"decision": "continue", "reason": mission_hook.BLOCK_REASON},
        )
        self.assertEqual(self.outcomes()[-1]["outcome"], "blocked")

    def test_old_state_file_without_pending_loads(self) -> None:
        self.append(claude_text("old message"))
        offset = self.transcript.stat().st_size
        mission_hook._save(mission_hook.flag("s", self.home), {"phase": "work", "offset": offset})
        self.append(claude_text("status update"))
        self.assertEqual(
            self.stop("status update"),
            {"decision": "block", "reason": mission_hook.BLOCK_REASON},
        )
        state = mission_hook._load(mission_hook.flag("s", self.home))
        self.assertEqual(state, {"phase": "work", "offset": self.transcript.stat().st_size, "pending": []})


if __name__ == "__main__":
    unittest.main()
