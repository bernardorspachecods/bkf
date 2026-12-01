from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


TOOLING = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLING))
import notice_hook


AGENT = "reviewer-7"
TASK = "task-4f2"
RESULT = (
    'This agent\'s report was delivered to you as a message from "reviewer-7" (its SubagentHandback call). '
    "Read it there; it is not repeated here."
)


def notice(
    result: str = RESULT,
    status: str = "completed",
    summary: str | None = None,
    task: str = TASK,
    name: str = AGENT,
) -> str:
    summary = f'Agent "{name}" finished' if summary is None else summary
    return (
        "<task-notification>\n"
        f"<task-id>{task}</task-id>\n"
        f"<status>{status}</status>\n"
        f"<summary>{summary}</summary>\n"
        f"<result>{result}</result>\n"
        "<usage>tokens: 12</usage>\n"
        "</task-notification>"
    )


def hand_back(sender: str, marker: str = "Subagent hand-back", sent: str = "agent-message from=") -> dict:
    return {"type": "system", "subtype": marker, "content": f'{sent}"{sender}" carried a report'}


class NoticeRepeatTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.transcript = self.base / "session.jsonl"
        self.write_transcript([{"type": "user", "message": "unrelated"}, hand_back(AGENT)])

    def write_transcript(self, records: list[dict]) -> None:
        self.transcript.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")

    def data(self, prompt: object, **fields: object) -> dict:
        return {
            "hook_event_name": "UserPromptSubmit",
            "session_id": "s",
            "cwd": str(self.base),
            "transcript_path": str(self.transcript),
            "prompt": prompt,
            **fields,
        }

    def test_repeat_of_a_delivered_report_is_a_repeat(self) -> None:
        self.assertTrue(notice_hook.is_repeat(self.data(notice())))

    def test_hand_back_matched_by_task_id_alone_is_enough(self) -> None:
        self.write_transcript([hand_back(TASK)])
        self.assertTrue(notice_hook.is_repeat(self.data(notice())))

    def test_surrounding_whitespace_around_the_block_is_allowed(self) -> None:
        self.assertTrue(notice_hook.is_repeat(self.data(f"\n  {notice()}\n")))

    def test_each_condition_failing_on_its_own_passes_the_prompt(self) -> None:
        cases = {
            "text before the block": "Here: " + notice(),
            "text after the block": notice() + " thanks",
            "a second block": notice() + notice(),
            "a block quoted inside a message": "Look at this: " + notice() + " what does it mean?",
            "no block at all": "hello",
            "status failed": notice(status="failed"),
            "status killed": notice(status="killed"),
            "summary without the agent quote": notice(summary="Agent reviewer-7 finished"),
            "summary not about an agent": notice(summary="Subagent reviewer-7 finished"),
            "result with an extra sentence": notice(result=RESULT + " Extra."),
            "result with another sentence": notice(result="Report: all checks passed."),
            "result without the quoted name": notice(result=RESULT.replace('"reviewer-7"', "reviewer-7")),
            "result with the report repeated": notice(result=RESULT + "\n\nThe report: all checks passed."),
        }
        for label, prompt in cases.items():
            with self.subTest(case=label):
                self.assertFalse(notice_hook.is_repeat(self.data(prompt)))

    def test_transcript_without_the_hand_back_passes(self) -> None:
        cases = {
            "no hand-back line": [{"type": "user", "message": "unrelated"}],
            "hand-back of another agent": [hand_back("other-agent")],
            "hand-back of an agent whose name starts the same": [hand_back(AGENT + "0")],
            "hand-back marker missing": [hand_back(AGENT, marker="Subagent report")],
            "sender marker missing": [hand_back(AGENT, sent="carried from=")],
            "empty transcript": [],
        }
        for label, records in cases.items():
            with self.subTest(case=label):
                self.write_transcript(records)
                self.assertFalse(notice_hook.is_repeat(self.data(notice())))

    def test_missing_or_unusable_transcript_passes(self) -> None:
        for label, path in (
            ("missing file", str(self.base / "absent.jsonl")),
            ("a folder", str(self.base)),
            ("empty path", ""),
        ):
            with self.subTest(case=label):
                self.assertFalse(notice_hook.is_repeat(self.data(notice(), transcript_path=path)))
        data = self.data(notice())
        del data["transcript_path"]
        self.assertFalse(notice_hook.is_repeat(data))
        self.assertFalse(notice_hook.is_repeat(self.data(notice(), transcript_path=5)))

    def test_non_string_prompt_passes(self) -> None:
        for prompt in (None, 3, ["x"], {"text": notice()}):
            with self.subTest(prompt=prompt):
                self.assertFalse(notice_hook.is_repeat(self.data(prompt)))

    def test_other_events_are_never_repeats(self) -> None:
        self.assertFalse(notice_hook.is_repeat(self.data(notice(), hook_event_name="Stop")))
        self.assertFalse(notice_hook.is_repeat({"prompt": notice(), "transcript_path": str(self.transcript)}))

    def test_ordinary_prompts_never_open_the_transcript(self) -> None:
        cases = ["hello", "i: an idea", notice(status="failed"), "Here: " + notice(), notice(result="Other.")]
        with patch.object(Path, "open", side_effect=AssertionError("transcript opened")):
            for prompt in cases:
                with self.subTest(prompt=prompt[:30]):
                    self.assertFalse(notice_hook.is_repeat(self.data(prompt)))

    def test_failure_inside_the_check_raises_for_the_notice_hook_and_passes_for_the_others(self) -> None:
        with patch.object(notice_hook, "_hand_back_in", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                notice_hook.is_repeat(self.data(notice()))
            self.assertFalse(notice_hook.is_repeat_quietly(self.data(notice())))

    def test_handle_blocks_a_repeat_with_a_reason_and_passes_everything_else(self) -> None:
        output = notice_hook.handle(self.data(notice()))
        self.assertEqual(output, {"decision": "block", "reason": notice_hook.REASON})
        self.assertTrue(notice_hook.REASON)
        self.assertIsNone(notice_hook.handle(self.data("hello")))


if __name__ == "__main__":
    unittest.main()
