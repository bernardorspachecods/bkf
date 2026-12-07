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


if __name__ == "__main__":
    unittest.main()
