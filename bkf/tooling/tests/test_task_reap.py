"""Tests task_reap: a working task ends when its window, or its repository, is gone."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import bkf_task
import merge_store
import task_reap
import task_store
import task_tmux
from task_tmux import Result


NOW = datetime(2026, 11, 25, 12, 0, 0, tzinfo=timezone.utc)
SERVER_START = int(datetime(2026, 11, 25, 8, 0, 0, tzinfo=timezone.utc).timestamp())
LONG_AGO = datetime(2026, 11, 20, 12, 0, 0, tzinfo=timezone.utc)
BEFORE_SERVER = datetime(2026, 11, 25, 7, 0, 0, tzinfo=timezone.utc)
SINCE_SERVER = datetime(2026, 11, 25, 9, 0, 0, tzinfo=timezone.utc)
NO_SERVER = Result(1, "", "no server running on /tmp/tmux-501/default\n")


def listing(*windows: tuple[str, str]) -> Result:
    return Result(0, "".join(f"{name}\t{window}\t{SERVER_START}\n" for name, window in windows), "")


class ReapTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name).resolve()
        self.store = base / "tasks"
        self.repo = base / "repo"
        self.repo.mkdir()

    def make(self, *, window: tuple[str, str] | None = ("s", "@1"), at: datetime = SINCE_SERVER, repo: Path | None = None,
             attention: str | None = None, status: str = "working") -> str:
        task = task_store.create(self.store, repo=str(repo or self.repo), title="t", now=at)
        session = {"agent": "claude", "tmux_session": window[0], "tmux_window": window[1]} if window else None
        task_store.update(self.store, task.id, lambda card: task_store.start(card, session=session), now=at)
        if attention:
            task_store.update(self.store, task.id, lambda card: task_store.set_attention(
                card, attention, note="x", now=at), now=at)
        if status == "to-merge":
            task_store.update(self.store, task.id, task_store.enter_merge, now=at)
        return task.id

    def reap(self, result: Result, **kwargs):
        return task_reap.reap(self.store, {}, runner=lambda args, stdin=None: result, now=NOW, **kwargs)

    def status(self, task_id: str) -> str:
        return task_store.read(self.store, task_id).status

    def test_a_live_window_keeps_the_task(self) -> None:
        task = self.make()
        self.assertEqual(self.reap(listing(("s", "@1"))).ended, [])
        self.assertEqual(self.status(task), "working")

    def test_a_missing_window_ends_the_task_and_keeps_its_last_sign_of_life(self) -> None:
        task = self.make()
        result = self.reap(listing(("s", "@2")))
        self.assertEqual([item.id for item in result.ended], [task])
        card = task_store.read(self.store, task)
        self.assertEqual((card.status, card.note), ("ended", task_reap.WINDOW_GONE))
        self.assertEqual(card.updated, "2026-11-25T09:00:00Z")

    def test_the_same_id_in_another_session_is_another_window(self) -> None:
        task = self.make(window=("old", "@1"))
        self.reap(listing(("new", "@1")))
        self.assertEqual(self.status(task), "ended")

    def test_a_window_id_from_before_a_tmux_restart_is_not_the_task_window(self) -> None:
        task = self.make(at=BEFORE_SERVER)
        self.reap(listing(("s", "@1")))
        self.assertEqual(self.status(task), "ended")

    def test_no_tmux_server_ends_every_task_with_a_window(self) -> None:
        task = self.make()
        self.reap(NO_SERVER)
        self.assertEqual(self.status(task), "ended")

    def test_a_tmux_that_cannot_be_asked_ends_nothing_with_a_window(self) -> None:
        task = self.make()
        for result in (Result(task_tmux.TMUX_MISSING, "", "not installed"), Result(1, "", "operation not permitted"),
                       Result(0, "garbage\n", "")):
            outcome = self.reap(result)
            self.assertTrue(outcome.unknown)
            self.assertEqual(self.status(task), "working")

    def test_a_failed_merge_ends_once_its_window_is_gone_and_stays_while_it_has_one(self) -> None:
        failed = self.make(attention="merge-failed")
        self.reap(listing(("s", "@1")))
        self.assertEqual(self.status(failed), "working")
        self.reap(listing())
        card = task_store.read(self.store, failed)
        self.assertEqual((card.status, card.note), ("ended", task_reap.WINDOW_GONE))

    def test_a_to_merge_task_without_a_queue_entry_ends_with_its_window(self) -> None:
        waiting = self.make(status="to-merge")
        self.reap(listing())
        self.assertEqual(self.status(waiting), "ended")

    def test_a_queued_task_stays_to_merge_whatever_its_window(self) -> None:
        queued = self.make(status="to-merge")
        queue = merge_store.new_queue(str(self.repo), "main")
        merge_store.add(queue, queued, "branch", None, NOW)
        merge_store.save(self.store, merge_store.queue_path(self.store, str(self.repo)), queue)
        self.reap(NO_SERVER)
        self.assertEqual(self.status(queued), "to-merge")

    def test_a_task_without_a_window_ends_when_its_repository_is_gone(self) -> None:
        gone = Path(self.tmp.name) / "gone"
        task = self.make(window=None, repo=gone, at=NOW)
        self.reap(listing())
        card = task_store.read(self.store, task)
        self.assertEqual((card.status, card.note), ("ended", task_reap.REPO_GONE))

    def test_a_task_without_a_window_ends_after_a_quiet_day_not_before(self) -> None:
        recent, old = self.make(window=None, at=SINCE_SERVER), self.make(window=None, at=LONG_AGO)
        self.reap(listing())
        self.assertEqual((self.status(recent), self.status(old)), ("working", "ended"))

    def test_dry_run_changes_nothing(self) -> None:
        task = self.make()
        before = task_store.generation(self.store)
        outcome = self.reap(NO_SERVER, dry_run=True)
        self.assertEqual([item.id for item in outcome.ended], [task])
        self.assertEqual((self.status(task), task_store.generation(self.store)), ("working", before))

    def test_a_task_that_changed_after_it_was_read_is_left_alone(self) -> None:
        task = self.make()
        real = task_tmux.list_windows

        def changing(**kwargs):
            task_store.update(self.store, task, task_store.clear_attention)  # any write moves `updated`
            return real(**kwargs)

        with patch.object(task_tmux, "list_windows", changing):
            self.reap(NO_SERVER)
        self.assertEqual(self.status(task), "working")

    def test_an_ended_task_starts_again(self) -> None:
        task = self.make()
        self.reap(NO_SERVER)
        task_store.update(self.store, task, task_store.start)
        self.assertEqual(self.status(task), "working")

    def test_only_a_working_task_ends(self) -> None:
        todo = task_store.create(self.store, repo=str(self.repo), title="t").id
        with self.assertRaises(task_store.InvalidTransition):
            task_store.update(self.store, todo, lambda card: task_store.end(card, note="x"))


class ReapCommandTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Path(self.tmp.name).resolve() / "tasks"
        patcher = patch.dict("os.environ", {"BKF_TASKS_DIR": str(self.store)})
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(task_tmux, "default_runner", lambda args, stdin=None: NO_SERVER)
        patcher.start()
        self.addCleanup(patcher.stop)
        repo = Path(self.tmp.name) / "repo"
        repo.mkdir()
        task = task_store.create(self.store, repo=str(repo), title="t")
        task_store.update(self.store, task.id, lambda card: task_store.start(
            card, session={"agent": "claude", "tmux_session": "s", "tmux_window": "@1"}))
        self.id = task.id

    def run_cli(self, *argv: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(bkf_task.main(list(argv)), 0)
        return out.getvalue()

    def test_ended_tasks_stay_out_of_the_default_listing(self) -> None:
        self.run_cli("reap")
        self.assertEqual(json.loads(self.run_cli("list", "--json"))["tasks"], [])
        self.assertEqual(self.id, json.loads(self.run_cli("list", "--json", "--all"))["tasks"][0]["id"])
        self.assertEqual(self.id, json.loads(self.run_cli("list", "--json", "--status", "ended"))["tasks"][0]["id"])

    def test_reap_prints_what_it_ended(self) -> None:
        self.assertIn(f"{self.id}  ended  {task_reap.WINDOW_GONE}", self.run_cli("reap"))
        self.assertEqual(self.run_cli("reap"), "")


if __name__ == "__main__":
    unittest.main()
