"""Tests task_session through the task hook, on a throwaway tmux server: the window holds one task through its sessions."""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import task_hook
import task_store
import task_window
from task_store import Task
from throwaway_tmux import ThrowawayTmux


SESSION = "11111111-1111-4111-8111-111111111111"
LATER = "22222222-2222-4222-8222-222222222222"


@unittest.skipUnless(shutil.which("tmux"), "tmux is not on PATH")
class TaskSessionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name).resolve()
        self.store = base / "tasks"
        self.repo = base / "work" / "agentic"
        self.repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.plain = base / "plain"
        self.plain.mkdir()
        self.tmux = ThrowawayTmux()
        self.addCleanup(self.tmux.close)
        self.window, self.pane = self.tmux.new_window(str(self.repo), "Agentic work")
        self.env = self.tmux.env_for(self.pane, BKF_TASKS_DIR=self.store, HOME=self.tmp.name,
                                     CLAUDE_CODE_ENTRYPOINT="cli")

    def fire(self, event: str, *, environ: dict | None = None, cwd: Path | None = None, **fields: object) -> str:
        data = {"hook_event_name": event, "session_id": SESSION, "cwd": str(cwd or self.repo),
                "transcript_path": str(self.tmp.name) + "/claude/session.jsonl", **fields}
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = task_hook.run(environ=self.env if environ is None else environ, stream=io.StringIO(json.dumps(data)))
        self.assertEqual(code, 0)
        return output.getvalue()

    def cards(self) -> list[Task]:
        return task_store.list_tasks(self.store).tasks

    def card(self) -> Task:
        tasks = self.cards()
        self.assertEqual(len(tasks), 1, [task.id for task in tasks])
        return tasks[0]

    def start(self) -> Task:
        self.fire("SessionStart", source="startup")
        return self.card()

    def test_session_start_tags_the_untagged_window_with_a_working_task(self) -> None:
        self.assertEqual(self.fire("SessionStart", source="startup"), "")
        card = self.card()
        self.assertEqual((card.kind, card.status, card.source), ("task", "working", "session"))
        self.assertEqual(card.repo, task_store.repo_identity(self.repo))
        self.assertEqual(card.title, "Agentic work")
        self.assertEqual(card.session["agent"], "claude")
        self.assertEqual(card.session["claude_session_id"], SESSION)
        self.assertEqual((card.session["tmux_session"], card.session["tmux_window"]), ("main", self.window))
        self.assertEqual(task_window.current_task(self.env), card.id)

    def test_clear_keeps_one_task_under_a_new_session_id(self) -> None:
        card = self.start()
        self.fire("SessionEnd", reason="clear")
        self.assertEqual(self.card().status, "working")
        self.fire("SessionStart", source="clear", session_id=LATER)
        again = self.card()
        self.assertEqual((again.id, again.status), (card.id, "working"))
        self.assertEqual(again.session["claude_session_id"], LATER)

    def test_exit_ends_the_task_and_a_resume_in_the_same_window_takes_it_back(self) -> None:
        card = self.start()
        self.fire("SessionEnd", reason="prompt_input_exit")
        self.assertEqual(self.card().status, "ended")
        self.assertEqual(task_window.current_task(self.env), card.id)
        self.fire("SessionStart", source="resume", session_id=LATER)
        again = self.card()
        self.assertEqual((again.id, again.status, again.note), (card.id, "working", None))
        self.assertEqual(again.session["claude_session_id"], LATER)

    def test_a_new_window_gets_a_new_task(self) -> None:
        first = self.start()
        window2, pane2 = self.tmux.new_window(str(self.repo), "Second")
        self.fire("SessionStart", environ=self.tmux.env_for(pane2, BKF_TASKS_DIR=self.store, HOME=self.tmp.name,
                                                            CLAUDE_CODE_ENTRYPOINT="cli"), session_id=LATER)
        tasks = self.cards()
        self.assertEqual(len(tasks), 2)
        other = next(task for task in tasks if task.id != first.id)
        self.assertEqual((other.title, other.session["tmux_window"]), ("Second", window2))
        self.assertEqual(task_window.current_task(self.tmux.env_for(self.pane)), first.id)

    def test_compact_keeps_the_task_and_its_status(self) -> None:
        card = self.start()
        self.fire("SessionStart", source="compact")
        self.assertEqual((self.card().id, self.card().status), (card.id, "working"))

    def test_session_end_leaves_a_merge_failed_task_working(self) -> None:
        card = self.start()
        task_store.update(self.store, card.id, lambda current: task_store.merge_failed(current, note="x", now=None))
        self.fire("SessionEnd", reason="prompt_input_exit")
        self.assertEqual(self.card().status, "working")

    def test_session_end_leaves_a_task_in_to_merge_alone(self) -> None:
        card = self.start()
        task_store.update(self.store, card.id, task_store.enter_merge)
        self.fire("SessionEnd", reason="prompt_input_exit")
        self.assertEqual(self.card().status, "to-merge")

    def test_the_first_prompt_names_the_task_once(self) -> None:
        self.start()
        self.fire("UserPromptSubmit", prompt="# Fix the board\n\nmore detail")
        self.assertEqual(self.card().title, "Fix the board")
        self.assertIsNone(task_window.read_default_title(self.env))
        self.fire("UserPromptSubmit", prompt="Something else")
        self.assertEqual(self.card().title, "Fix the board")

    def test_the_hook_makes_no_task_for_sdk_cli_no_pane_or_outside_git(self) -> None:
        self.fire("SessionStart", environ={**self.env, "CLAUDE_CODE_ENTRYPOINT": "sdk-cli"})
        self.fire("SessionStart", environ={k: v for k, v in self.env.items() if k != "TMUX_PANE"})
        self.fire("SessionStart", cwd=self.plain)
        self.assertEqual(self.cards(), [])

    def test_without_a_pane_the_hook_never_calls_tmux(self) -> None:
        environ = {k: v for k, v in self.env.items() if k != "TMUX_PANE"}
        with patch("task_tmux.default_runner", side_effect=AssertionError("tmux was called")):
            self.fire("SessionStart", environ=environ)
            self.fire("Stop", environ=environ)
            self.fire("SessionEnd", environ=environ, reason="prompt_input_exit")

    def test_a_codex_exec_payload_changes_nothing(self) -> None:
        transcript = Path(self.tmp.name) / ".codex" / "sessions" / "rollout.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text(json.dumps({"payload": {"source": "exec"}}) + "\n", encoding="utf-8")
        self.fire("SessionStart", source="startup", transcript_path=str(transcript), model="gpt-5")
        self.fire("Stop", transcript_path=str(transcript), model="gpt-5")
        self.assertEqual(self.cards(), [])

    def test_a_payload_with_no_transcript_is_ignored_so_a_codex_exec_cannot_take_the_window(self) -> None:
        self.start()
        before = self.card().session["claude_session_id"]
        self.fire("SessionStart", source="startup", session_id=LATER, transcript_path=None)
        self.fire("Stop", transcript_path=None)
        self.assertEqual(self.card().session["claude_session_id"], before)
        self.assertEqual(self.card().status, "working")
        empty = Path(self.tmp.name) / "fresh"
        empty.mkdir()
        self.fire("SessionStart", environ=self.env, cwd=empty, transcript_path=None)
        self.assertEqual(len(self.cards()), 1)

    def test_a_codex_payload_whose_transcript_cannot_be_read_is_ignored(self) -> None:
        self.fire("SessionStart", source="startup", transcript_path=str(Path(self.tmp.name) / ".codex" / "gone.jsonl"))
        self.assertEqual(self.cards(), [])


if __name__ == "__main__":
    unittest.main()
