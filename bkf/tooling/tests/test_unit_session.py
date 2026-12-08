import json
import pathlib
import tempfile
import unittest
from unittest import mock

import unit_agent as agent
import unit_session as session
from unit_hermetic import pin_backend


class FakeBackend:
    started_result = False
    quota = None
    identifier = None

    def started(self, events_path):
        return self.started_result

    def quota_text(self, events_path):
        return self.quota

    def session_id(self, events_path):
        return self.identifier


class SessionTests(unittest.TestCase):
    def setUp(self):
        pin_backend(self)
        self.temp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp.name)
        self.path = str(self.root / "session.json")
        self.events = str(self.root / "run.events.jsonl")
        self.directory = str(self.root)
        self.note = mock.Mock()

    def tearDown(self):
        self.temp.cleanup()

    def test_save_then_load_round_trips(self):
        session.save(self.path, "codex", self.directory, "abc")
        self.assertEqual(session.load(self.path, "codex", self.directory), "abc")

    def test_load_returns_none_when_missing_or_unreadable(self):
        self.assertIsNone(session.load(self.path, "codex", self.directory))
        pathlib.Path(self.path).write_text("{not json", encoding="utf-8")
        self.assertIsNone(session.load(self.path, "codex", self.directory))

    def test_load_returns_none_for_empty_id(self):
        session.save(self.path, "codex", self.directory, "")
        self.assertFalse(pathlib.Path(self.path).exists())
        pathlib.Path(self.path).write_text(
            json.dumps({"backend": "codex", "id": "", "directory": self.directory}), encoding="utf-8"
        )
        self.assertIsNone(session.load(self.path, "codex", self.directory))

    def test_load_returns_none_for_other_backend_or_directory(self):
        session.save(self.path, "codex", self.directory, "abc")
        self.assertIsNone(session.load(self.path, "agy", self.directory))
        self.assertIsNone(session.load(self.path, "codex", str(self.root / "other")))

    def test_save_ignores_os_error(self):
        session.save(str(self.root / "missing" / "session.json"), "codex", self.directory, "abc")

    def test_resume_succeeds_first_time(self):
        run = mock.Mock(return_value=0)
        status, resumed = session.resume_or_start(
            run, "abc", FakeBackend, self.events, self.note, "review"
        )
        self.assertEqual((status, resumed), (0, True))
        run.assert_called_once_with("abc")
        self.note.assert_not_called()

    def test_lost_resume_is_retried_then_starts_new_session(self):
        run = mock.Mock(side_effect=[3, 3, 0])
        status, resumed = session.resume_or_start(
            run, "abc", FakeBackend, self.events, self.note, "review"
        )
        self.assertEqual((status, resumed), (0, False))
        self.assertEqual(run.call_args_list, [mock.call("abc"), mock.call("abc"), mock.call(None)])
        self.assertEqual(self.note.call_args_list, [
            mock.call("review: resuming the conversation abc failed (attempt 1 of 2); trying again"),
            mock.call("review: the conversation abc could not be resumed; starting a new one"),
        ])

    def test_stalled_resume_is_not_retried(self):
        run = mock.Mock(return_value=agent.STALLED_EXIT)
        status, resumed = session.resume_or_start(
            run, "abc", FakeBackend, self.events, self.note, "review"
        )
        self.assertEqual((status, resumed), (agent.STALLED_EXIT, True))
        run.assert_called_once_with("abc")
        self.note.assert_not_called()

    def test_quota_limited_resume_is_not_retried(self):
        backend = type("QuotaBackend", (FakeBackend,), {"quota": "retry tomorrow"})
        run = mock.Mock(return_value=5)
        status, resumed = session.resume_or_start(
            run, "abc", backend, self.events, self.note, "review"
        )
        self.assertEqual((status, resumed), (5, True))
        run.assert_called_once_with("abc")
        self.note.assert_not_called()

    def test_without_identifier_starts_new_session(self):
        run = mock.Mock(return_value=0)
        status, resumed = session.resume_or_start(
            run, None, FakeBackend, self.events, self.note, "review"
        )
        self.assertEqual((status, resumed), (0, False))
        run.assert_called_once_with(None)
        self.note.assert_not_called()


if __name__ == "__main__":
    unittest.main()
