import os
import pathlib
import tempfile
import unittest
from unittest import mock

import unit_agentstep as agentstep
from unit_hermetic import pin_backend


class AgentStepTests(unittest.TestCase):
    def setUp(self):
        pin_backend(self)
        self.temp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_run_agent_step_reports_quota_and_records_note(self):
        events = self.root / "run.events.jsonl"
        events.write_text("quota event\n", encoding="utf-8")
        run = mock.Mock()
        with mock.patch("unit_agentstep.agent.run_agent", return_value=42), mock.patch(
            "unit_agent.CodexBackend.quota_text", return_value="retry tomorrow\r\n"
        ) as quota_text:
            result = agentstep.run_agent_step(
                run, "review", str(self.root), "brief.md", str(self.root / "run"),
                "model", "high", "workspace-write", "fast", "ordinary failure",
            )
        self.assertEqual(
            result,
            agentstep.StepResult(
                False,
                "review: usage limit reached. QUOTA: retry tomorrow (see {0})".format(events),
                "retry tomorrow",
            ),
        )
        quota_text.assert_called_once_with(str(events))
        run.note.assert_called_once_with("QUOTA: retry tomorrow")

    def test_run_agent_step_names_a_stalled_agent(self):
        run = mock.Mock()
        with mock.patch(
            "unit_agentstep.agent.run_agent", return_value=agentstep.agent.STALLED_EXIT
        ), mock.patch.dict(os.environ, {"BKF_AGENT_STALL_TIMEOUT": "600"}):
            result = agentstep.run_agent_step(
                run, "review", str(self.root), "brief.md", str(self.root / "run"),
                "model", "high", "read-only", "fast", "review exit=<exit>",
            )
        self.assertFalse(result.ok)
        self.assertIn("review: STALLED", result.reason)
        self.assertIn("10 minutes", result.reason)
        self.assertIn("run.events.jsonl", result.reason)
        run.note.assert_called_once_with(result.reason)

    def test_run_agent_step_replaces_exit_placeholder(self):
        run = mock.Mock()
        with mock.patch("unit_agentstep.agent.run_agent", return_value=7), mock.patch(
            "unit_agent.CodexBackend.quota_text", return_value=None
        ):
            result = agentstep.run_agent_step(
                run, "review", str(self.root), "brief.md", str(self.root / "run"),
                "model", "high", "read-only", "fast",
                "review exit=<exit> (see review.stderr.log)",
            )
        self.assertEqual(
            result,
            agentstep.StepResult(False, "review exit=7 (see review.stderr.log)", None),
        )
        run.note.assert_not_called()

    def test_run_agent_step_keeps_non_quota_reason_and_success(self):
        run = mock.Mock()
        with mock.patch("unit_agentstep.agent.run_agent", return_value=9), mock.patch(
            "unit_agent.CodexBackend.quota_text", return_value=None
        ):
            result = agentstep.run_agent_step(
                run, "implement", str(self.root), "brief.md", str(self.root / "run"),
                "model", "high", "workspace-write", "fast", "given reason",
            )
        self.assertEqual(result, agentstep.StepResult(False, "given reason", None))
        run.note.assert_not_called()
        with mock.patch("unit_agentstep.agent.run_agent", return_value=0):
            result = agentstep.run_agent_step(
                run, "implement", str(self.root), "brief.md", str(self.root / "run"),
                "model", "high", "workspace-write", "fast", "given reason",
            )
        self.assertEqual(result, agentstep.StepResult(True, "", None))


if __name__ == "__main__":
    unittest.main()
