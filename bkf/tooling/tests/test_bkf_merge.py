"""`bkf merge` against throwaway git repositories and the store's real lock: the turn protocol and its exit statuses."""

from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import bkf_comments
import bkf_merge
import bkf_task
import merge_store
import task_hook
import task_reap
import task_store
import task_window
from task_tmux import Result
from throwaway_tmux import ThrowawayTmux


TOOLING = Path(__file__).resolve().parents[1]
GIT_IDENTITY = ["-c", "user.email=e2e@example.invalid", "-c", "user.name=test", "-c", "commit.gpgsign=false"]


class MergeFixture(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.store = self.root / "tasks"
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git(self.repo, "init", "-q", "-b", "main")
        self.commit(self.repo, "seed.txt", "seed")
        self.env = {"BKF_TASKS_DIR": str(self.store), "HOME": str(self.root)}
        home = self.root / "home"
        home.mkdir()
        patcher = patch.dict(os.environ, {"HOME": str(home)})
        patcher.start()
        self.addCleanup(patcher.stop)

    # helpers

    def git(self, cwd: Path, *arguments: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(cwd), *GIT_IDENTITY, *arguments], capture_output=True, text=True, check=True,
        )
        return result.stdout.strip()

    def commit(self, cwd: Path, name: str, text: str) -> None:
        (cwd / name).write_text(text + "\n", encoding="utf-8")
        self.git(cwd, "add", name)
        self.git(cwd, "commit", "-q", "-m", f"add {name}")

    def session(self, title: str, branch: str) -> tuple[str, Path]:
        """A task for a session on its own branch and worktree, as `bkf task worktree` and `start` leave it."""
        worktree = self.root / "worktrees" / branch.replace("/", "-")
        self.git(self.repo, "worktree", "add", "-q", "-b", branch, str(worktree), "main")
        card = task_store.create(self.store, repo=task_store.repo_identity(self.repo), title=title)
        task_store.update(
            self.store, card.id, lambda task: task_store.start(task, worktree={"path": str(worktree), "branch": branch}),
        )
        return card.id, worktree

    def merge(self, *arguments: str, task: str | None = None, environ: dict[str, str] | None = None,
              cwd: Path | None = None) -> tuple[int, str, str]:
        """Run bkf merge from the task's worktree (the session's folder), or from cwd when given."""
        argv = list(arguments)
        if task is not None:
            argv += ["--task", task]
        folder = cwd or self.worktree_of(task) or self.repo
        stdout, stderr = io.StringIO(), io.StringIO()
        previous = os.getcwd()
        os.chdir(folder)
        try:
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = bkf_merge.main(argv, environ=environ or self.env, store=self.store)
        finally:
            os.chdir(previous)
        return code, stdout.getvalue(), stderr.getvalue()

    def worktree_of(self, task: str | None) -> Path | None:
        if task is None or not self.exists(task):
            return None
        path = (self.card(task).worktree or {}).get("path")
        return Path(path) if path else None

    def queue_file(self) -> Path:
        return merge_store.queue_path(self.store, task_store.repo_identity(self.repo))

    def queue(self) -> dict:
        queue = merge_store.load(self.queue_file())
        assert queue is not None
        return queue

    def edit_queue(self, change) -> None:
        queue = self.queue()
        change(queue)
        merge_store.save(self.store, self.queue_file(), queue)

    def card(self, task: str) -> task_store.Task:
        return task_store.read(self.store, task)

    def exists(self, task: str) -> bool:
        try:
            task_store.read(self.store, task)
        except task_store.TaskError:
            return False
        return True

    def states(self) -> list[tuple[str, str]]:
        return [(entry["task"], entry["state"]) for entry in self.queue()["entries"]]

    def minutes_ago(self, minutes: int) -> str:
        return merge_store.stamp(datetime.now(timezone.utc) - timedelta(minutes=minutes))


class TwoSessionQueueTests(MergeFixture):
    def test_two_sessions_land_one_after_the_other_and_the_second_merges_the_first(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        b, wb = self.session("beta", "task/beta")
        self.commit(wa, "alpha.txt", "alpha")
        self.commit(wb, "beta.txt", "beta")

        self.assertEqual(self.merge("enter", task=a)[0], 0)
        code, out, _ = self.merge("enter", task=b)
        self.assertEqual(code, 0)
        self.assertIn("Position 2, 1 ahead", out)
        self.assertEqual(self.card(a).status, "to-merge")
        self.assertEqual(self.card(b).status, "to-merge")
        self.assertEqual(self.merge("wait", "--timeout", "0", task=b)[0], 75)
        self.assertEqual(self.merge("wait", "--timeout", "0", task=a)[0], 0)

        self.assertEqual(self.merge("verify", task=a)[0], 0)
        code, out, _ = self.merge("land", task=a)
        self.assertEqual(code, 0, out)
        self.assertIn("Landed task/alpha on main", out)
        self.assertEqual(self.states(), [(b, "turn")])

        self.assertEqual(self.merge("wait", "--timeout", "0", task=b)[0], 0)
        self.git(wb, "merge", "-q", "main", "-m", "merge main into beta")
        self.assertEqual(self.merge("verify", task=b)[0], 0)
        self.assertEqual(self.merge("land", task=b)[0], 0)

        self.assertEqual(self.git(self.repo, "show", "main:alpha.txt"), "alpha")
        self.assertEqual(self.git(self.repo, "show", "main:beta.txt"), "beta")
        self.assertEqual(self.queue()["entries"], [])
        landed = [event["task"] for event in self.queue()["events"] if event["event"] == "landed"]
        self.assertEqual(landed, [a, b])
        self.assertEqual(self.card(a).status, "working", "a land leaves the task working")

    def test_enter_is_idempotent_and_wait_joins_a_task_that_is_not_queued(self) -> None:
        a, _ = self.session("alpha", "task/alpha")
        self.assertEqual(self.merge("enter", task=a)[0], 0)
        self.assertEqual(self.merge("enter", task=a)[0], 0)
        self.assertEqual(self.states(), [(a, "turn")])
        b, _ = self.session("beta", "task/beta")
        code, out, _ = self.merge("wait", "--timeout", "0", task=b)
        self.assertEqual(code, 75)
        self.assertIn("Entered the merge queue", out)
        self.assertEqual(self.states(), [(a, "turn"), (b, "waiting")])

    def test_wait_takes_the_worktree_it_is_given_when_it_joins(self) -> None:
        card = task_store.create(self.store, repo=task_store.repo_identity(self.repo), title="loose")
        self.git(self.repo, "worktree", "add", "-q", "-b", "task/loose", str(self.root / "loose"), "main")
        code, out, err = self.merge("wait", "--timeout", "0", "--worktree", str(self.root / "loose"), task=card.id)
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(self.queue()["entries"][0]["branch"], "task/loose")
        self.assertIn("Your turn", out)


class FailureAndLeaveTests(MergeFixture):
    def test_a_failed_turn_passes_to_the_next_and_the_task_says_why(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        b, _ = self.session("beta", "task/beta")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", task=a)
        self.merge("enter", task=b)

        code, out, _ = self.merge("fail", "--reason", "tests break on main", task=a)

        self.assertEqual(code, 0, out)
        card = self.card(a)
        self.assertEqual((card.status, card.attention["reason"], card.attention["note"]),
                         ("working", "merge-failed", "tests break on main"))
        self.assertEqual(self.states(), [(b, "turn")])
        self.assertEqual(self.merge("wait", "--timeout", "0", task=b)[0], 0)
        self.assertEqual(self.merge("enter", task=a)[0], 0)
        self.assertEqual(self.card(a).attention, None, "entering again clears the merge-failed mark")
        self.assertEqual(self.states(), [(b, "turn"), (a, "waiting")])

    def test_leave_gives_the_turn_on_and_the_task_goes_back_to_working(self) -> None:
        a, _ = self.session("alpha", "task/alpha")
        b, _ = self.session("beta", "task/beta")
        self.merge("enter", task=a)
        self.merge("enter", task=b)

        self.assertEqual(self.merge("leave", task=b)[0], 0)
        self.assertEqual(self.states(), [(a, "turn")])
        self.assertEqual((self.card(b).status, self.card(b).attention), ("working", None))

        self.assertEqual(self.merge("leave", task=a)[0], 0)
        self.assertEqual(self.queue()["entries"], [])
        code, out, _ = self.merge("leave", task=a)
        self.assertEqual(code, 0)
        self.assertIn("not in the merge queue", out)


class LandRefusalTests(MergeFixture):
    def test_landing_without_a_verify_is_refused_with_exit_three(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", task=a)
        code, _, err = self.merge("land", task=a)
        self.assertEqual(code, 3)
        self.assertIn("not verified", err)

    def test_the_target_moving_after_verify_is_refused_with_exit_three_and_recorded(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", task=a)
        self.assertEqual(self.merge("verify", task=a)[0], 0)
        self.commit(self.repo, "other.txt", "other")

        code, _, err = self.merge("land", task=a)

        self.assertEqual(code, 3)
        self.assertIn("main moved after verify", err)
        self.assertIn("main-moved", [event["event"] for event in self.queue()["events"]])
        self.assertEqual(self.states(), [(a, "turn")], "the entry keeps the turn")
        self.git(wa, "merge", "-q", "main", "-m", "merge main")
        self.assertEqual(self.merge("verify", task=a)[0], 0)
        self.assertEqual(self.merge("land", task=a)[0], 0)
        self.assertEqual(self.git(self.repo, "show", "main:alpha.txt"), "alpha")

    def test_a_branch_without_the_target_is_refused_with_exit_three(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        self.commit(self.repo, "other.txt", "other")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", task=a)
        self.merge("verify", task=a)
        code, _, err = self.merge("land", task=a)
        self.assertEqual(code, 3)
        self.assertIn("does not contain main", err)

    def test_a_dirty_main_checkout_is_refused_with_exit_four_and_the_turn_is_kept(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", task=a)
        self.merge("verify", task=a)
        (self.repo / "seed.txt").write_text("changed by hand\n", encoding="utf-8")

        code, _, err = self.merge("land", task=a)

        self.assertEqual(code, 4)
        self.assertIn("uncommitted changes", err)
        self.assertEqual(self.queue()["entries"][0]["phase"], "testing")
        self.git(self.repo, "checkout", "--", "seed.txt")
        self.assertEqual(self.merge("land", task=a)[0], 0)

    def test_only_the_holder_may_verify_or_land(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        b, _ = self.session("beta", "task/beta")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", task=a)
        self.merge("enter", task=b)
        code, _, err = self.merge("verify", task=b)
        self.assertEqual((code, "not your turn" in err), (5, True))
        self.assertEqual(self.merge("land", task=b)[0], 5)
        self.assertEqual(self.merge("land", task="t20990101-000000-dead")[0], 1)

    def test_refusals_that_need_no_queue_change(self) -> None:
        self.assertEqual(self.merge("enter")[0], 1, "not in a tmux window")
        main_task = task_store.create(self.store, repo=task_store.repo_identity(self.repo), title="on main")
        task_store.update(
            self.store, main_task.id,
            lambda task: task_store.start(task, worktree={"path": str(self.repo), "branch": "main"}),
        )
        code, _, err = self.merge("enter", task=main_task.id)
        self.assertEqual(code, 1)
        self.assertIn("is the target", err)
        a, _ = self.session("alpha", "task/alpha")
        self.merge("enter", task=a)
        code, _, err = self.merge("enter", "--target", "develop", task=a)
        self.assertEqual(code, 1)
        self.assertIn("lands on main, not develop", err)


class RecoveryTests(MergeFixture):
    def test_a_holder_whose_lease_expired_loses_the_turn_and_the_next_gets_it(self) -> None:
        a, _ = self.session("alpha", "task/alpha")
        b, _ = self.session("beta", "task/beta")
        self.merge("enter", task=a)
        self.merge("enter", task=b)
        self.edit_queue(lambda queue: queue["entries"][0].update(lease_until=self.minutes_ago(5)))

        code, out, err = self.merge("wait", "--timeout", "0", task=b)

        self.assertEqual(code, 0, err)
        self.assertIn("Removed", out)
        self.assertEqual(self.states(), [(b, "turn")])
        card = self.card(a)
        self.assertEqual((card.status, card.attention["reason"]), ("working", "merge-failed"))
        self.assertTrue(card.attention["note"].startswith("lost its place in the merge queue: no sign of life"))
        self.assertIn("lock-recovered", [event["event"] for event in self.queue()["events"]])

    def test_a_waiter_that_stops_polling_is_dropped_and_its_own_wait_ends_with_exit_two(self) -> None:
        a, _ = self.session("alpha", "task/alpha")
        b, _ = self.session("beta", "task/beta")
        self.merge("enter", task=a)
        self.merge("enter", task=b)

        def stop_polling(_seconds: float) -> None:
            self.edit_queue(lambda queue: queue["entries"][1].update(seen=self.minutes_ago(10)))

        with patch.object(bkf_merge.time, "sleep", side_effect=stop_polling):
            code, _, err = self.merge("wait", "--timeout", "30", task=b)

        self.assertEqual(code, 2)
        self.assertIn("did not poll for the turn for 3 minutes", err)
        self.assertEqual(self.states(), [(a, "turn")])
        self.assertIn("did not poll", self.card(b).attention["note"])

    def test_a_dormant_entry_is_dropped_by_any_other_command(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        b, _ = self.session("beta", "task/beta")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", task=a)
        self.merge("enter", task=b)
        self.edit_queue(lambda queue: queue["entries"][1].update(seen=self.minutes_ago(10)))
        self.assertEqual(self.merge("verify", task=a)[0], 0)
        self.assertEqual(self.states(), [(a, "turn")])
        self.assertIn("dropped-dormant", [event["event"] for event in self.queue()["events"]])

    def test_a_crashed_land_whose_branch_reached_the_target_counts_as_landed(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        b, _ = self.session("beta", "task/beta")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", task=a)
        self.merge("verify", task=a)
        self.git(self.repo, "merge", "-q", "--ff-only", "task/alpha")
        self.edit_queue(lambda queue: queue["entries"][0].update(phase="landing"))

        self.assertEqual(self.merge("enter", task=b)[0], 0)

        self.assertEqual(self.states(), [(b, "turn")])
        self.assertEqual(self.card(a).status, "working", "a land settled by recovery leaves the task working")
        landed = [event for event in self.queue()["events"] if event["event"] == "landed" and event["task"] == a]
        self.assertEqual(len(landed), 1)

    def test_a_crashed_land_whose_branch_did_not_reach_the_target_fails_with_the_task_marked(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        b, _ = self.session("beta", "task/beta")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", task=a)
        self.merge("verify", task=a)
        self.edit_queue(lambda queue: queue["entries"][0].update(phase="landing"))

        self.assertEqual(self.merge("enter", task=b)[0], 0)

        self.assertEqual(self.states(), [(b, "turn")])
        card = self.card(a)
        self.assertEqual((card.status, card.attention["reason"]), ("working", "merge-failed"))
        self.assertIn("the land did not finish", card.attention["note"])

    def test_a_holder_whose_task_is_gone_loses_the_turn(self) -> None:
        a, _ = self.session("alpha", "task/alpha")
        b, _ = self.session("beta", "task/beta")
        self.merge("enter", task=a)
        self.merge("enter", task=b)
        task_store.delete(self.store, a)
        self.assertEqual(self.merge("wait", "--timeout", "0", task=b)[0], 0)
        self.assertEqual(self.states(), [(b, "turn")])


class StatusTests(MergeFixture):
    def test_status_json_has_the_documented_shape_and_changes_nothing(self) -> None:
        a, _ = self.session("alpha", "task/alpha")
        b, _ = self.session("beta", "task/beta")
        self.merge("enter", task=a)
        self.merge("enter", task=b)
        before = task_store.generation(self.store)
        before_file = self.queue_file().read_text(encoding="utf-8")

        code, out, _ = self.merge("status", "--json", "--task", b)

        self.assertEqual(code, 0)
        self.assertEqual(task_store.generation(self.store), before)
        self.assertEqual(self.queue_file().read_text(encoding="utf-8"), before_file)
        payload = json.loads(out)
        self.assertEqual(sorted(payload), ["generation", "queues", "schema", "store", "task"])
        self.assertEqual((payload["schema"], payload["store"]), (1, str(self.store.absolute())))
        queue = payload["queues"][0]
        self.assertEqual(sorted(queue), ["entries", "events", "lock", "repo", "target", "target_head"])
        self.assertEqual(queue["repo"], task_store.repo_identity(self.repo))
        self.assertEqual(queue["target"], "main")
        self.assertEqual(queue["target_head"], self.git(self.repo, "rev-parse", "main"))
        self.assertEqual(sorted(queue["lock"]), ["lease_until", "phase", "since", "stale", "task"])
        self.assertEqual((queue["lock"]["task"], queue["lock"]["phase"], queue["lock"]["stale"]), (a, "testing", False))
        self.assertEqual(
            sorted(queue["entries"][1]),
            ["branch", "entered", "position", "stale", "state", "task", "turn_since", "worktree"],
        )
        self.assertEqual((queue["entries"][1]["position"], queue["entries"][1]["state"]), (2, "waiting"))
        self.assertEqual(payload["task"], {"in_queue": True, "position": 2, "state": "waiting", "queue_ahead": 1})

    def test_a_stale_lock_is_reported_without_anyone_polling(self) -> None:
        a, _ = self.session("alpha", "task/alpha")
        b, _ = self.session("beta", "task/beta")
        self.merge("enter", task=a)
        self.merge("enter", task=b)
        self.edit_queue(lambda queue: queue["entries"][0].update(lease_until=self.minutes_ago(5)))
        code, out, _ = self.merge("status", "--json")
        queue = json.loads(out)["queues"][0]
        self.assertTrue(queue["lock"]["stale"])
        self.assertEqual(len(queue["entries"]), 2, "status does not recover the queue")

    def test_status_with_no_queue_is_empty_and_absent_task_is_not_in_queue(self) -> None:
        code, out, _ = self.merge("status", "--json")
        self.assertEqual((code, json.loads(out)["queues"]), (0, []))
        code, out, _ = self.merge("status")
        self.assertEqual((code, out.strip()), (0, "The merge queue is empty."))
        a, _ = self.session("alpha", "task/alpha")
        code, out, _ = self.merge("status", "--json", "--task", a)
        self.assertEqual(json.loads(out)["task"], {"in_queue": False, "position": None, "state": None, "queue_ahead": None})


class HookLeaseTests(MergeFixture):
    def hook(self, task: str, payload: dict) -> None:
        """Run the task hook in a window that holds task."""
        environ = {**self.env, "TMUX_PANE": "%1"}
        payload = {"transcript_path": "/claude/session.jsonl", **payload}
        with patch("task_window.current_task", return_value=task), contextlib.redirect_stdout(io.StringIO()):
            task_hook.run(environ=environ, stream=io.StringIO(json.dumps(payload)))

    def test_the_task_hooks_run_quietly_for_a_task_that_a_land_left_working(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        self.commit(wa, "first.txt", "first")
        for step in ("enter", "wait", "verify"):
            self.assertEqual(self.merge(step, *(["--timeout", "0"] if step == "wait" else []), task=a)[0], 0)
        self.assertEqual(self.merge("land", task=a)[0], 0)
        stdout = io.StringIO()
        with patch("task_window.current_task", return_value=a), contextlib.redirect_stdout(stdout):
            for event in ("UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "StopFailure"):
                task_hook.run(environ={**self.env, "TMUX_PANE": "%1"}, stream=io.StringIO(json.dumps(
                    {"hook_event_name": event, "tool_name": "Bash", "transcript_path": "/claude/s.jsonl"},
                )))
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(self.card(a).status, "working")

    def test_the_task_hook_renews_the_holders_lease_on_tool_calls(self) -> None:
        a, _ = self.session("alpha", "task/alpha")
        b, _ = self.session("beta", "task/beta")
        self.merge("enter", task=a)
        self.merge("enter", task=b)
        almost_out = merge_store.stamp(datetime.now(timezone.utc) + timedelta(minutes=55))
        self.edit_queue(lambda queue: queue["entries"][0].update(lease_until=almost_out))

        self.hook(a, {"hook_event_name": "PostToolUse", "tool_name": "Bash"})
        renewed = self.queue()["entries"][0]["lease_until"]
        self.assertGreater(renewed, almost_out)

        self.hook(b, {"hook_event_name": "Stop"})
        self.assertEqual(self.queue()["entries"][0]["lease_until"], renewed)


class ConcurrencyTests(MergeFixture):
    def test_simultaneous_enters_from_separate_processes_are_all_recorded(self) -> None:
        sessions = [self.session(f"s{index}", f"task/s{index}") for index in range(6)]
        tasks = [task for task, _ in sessions]
        environment = dict(os.environ, PYTHONPATH=str(TOOLING), BKF_TASKS_DIR=str(self.store))
        before = task_store.generation(self.store)
        processes = [
            subprocess.Popen(
                [sys.executable, "-m", "bkf_merge", "enter", "--task", task],
                env=environment, cwd=str(worktree), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            for task, worktree in sessions
        ]
        results = [process.communicate() for process in processes]
        self.assertEqual([process.returncode for process in processes], [0] * 6, results)
        entries = self.queue()["entries"]
        self.assertEqual(sorted(entry["task"] for entry in entries), sorted(tasks))
        self.assertEqual([entry["state"] for entry in entries].count("turn"), 1)
        self.assertGreaterEqual(task_store.generation(self.store) - before, 6)


class CommandShapeTests(MergeFixture):
    def test_each_command_exits_zero_on_the_happy_path_and_the_store_has_one_queue_file(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        self.assertEqual(self.merge("enter", task=a)[0], 0)
        self.assertEqual(self.merge("wait", "--timeout", "0", task=a)[0], 0)
        self.assertEqual(self.merge("verify", task=a)[0], 0)
        self.assertEqual(self.merge("land", task=a)[0], 0)
        self.assertEqual(merge_store.queue_paths(self.store), [self.queue_file()])
        self.assertRegex(self.queue_file().parent.name, r"^[A-Za-z0-9-]+-[0-9a-f]{8}$")


class LandCycleTests(MergeFixture):
    """A land leaves the task working: the session enters again for its next land, and nothing deletes the task."""

    def land_first(self, task: str, worktree: Path) -> None:
        self.commit(worktree, "first.txt", "first")
        self.assertEqual(self.merge("enter", task=task)[0], 0)
        self.assertEqual(self.merge("wait", "--timeout", "0", task=task)[0], 0)
        self.assertEqual(self.merge("verify", task=task)[0], 0)

    def test_a_land_leaves_the_task_working_and_names_the_next_steps(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        self.land_first(a, wa)
        code, out, err = self.merge("land", task=a)
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(out, "Landed task/alpha on main. To land more work, commit and run bkf merge enter again; "
                              "to clean up, use git-worktree-cleanup.\n")
        self.assertEqual((self.card(a).status, self.card(a).attention), ("working", None))
        self.assertEqual(self.states(), [])
        landed = [event for event in self.queue()["events"] if event["event"] == "landed"]
        self.assertEqual(landed[-1]["reason"], f"task/alpha at {self.git(wa, 'rev-parse', 'HEAD')[:12]}")

    def test_the_second_land_runs_the_same_way_after_enter_again(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        b, wb = self.session("beta", "task/beta")
        self.land_first(a, wa)
        self.assertEqual(self.merge("land", task=a)[0], 0)
        self.commit(wb, "beta.txt", "beta")  # another session lands in between, so the target moves
        self.merge("enter", task=b)
        self.assertEqual(self.merge("wait", "--timeout", "0", task=b)[0], 0)
        self.git(wb, "merge", "-q", "main", "-m", "merge main into beta")
        self.assertEqual(self.merge("verify", task=b)[0], 0)
        self.assertEqual(self.merge("land", task=b)[0], 0)
        self.assertEqual(self.card(a).status, "working")

        self.commit(wa, "second.txt", "second")
        self.assertEqual(self.merge("enter", task=a)[0], 0, "re-entry from a working task")
        self.assertEqual(self.card(a).status, "to-merge")
        self.assertEqual(self.merge("wait", "--timeout", "0", task=a)[0], 0)
        self.git(wa, "merge", "-q", "main", "-m", "merge main into alpha again")
        self.assertEqual(self.merge("verify", task=a)[0], 0)
        code, out, err = self.merge("land", task=a)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("To land more work", out)
        self.assertEqual(self.git(self.repo, "show", "main:second.txt"), "second")
        self.assertEqual(self.git(self.repo, "show", "main:beta.txt"), "beta")
        self.assertEqual(self.card(a).status, "working")

    def test_a_second_land_without_merging_a_moved_target_is_refused_with_exit_three(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        b, wb = self.session("beta", "task/beta")
        self.land_first(a, wa)
        self.assertEqual(self.merge("land", task=a)[0], 0)
        self.commit(wb, "beta.txt", "beta")
        self.merge("enter", task=b)
        self.commit(wa, "second.txt", "second")
        self.merge("enter", task=a)
        self.assertEqual(self.merge("wait", "--timeout", "0", task=b)[0], 0)
        self.git(wb, "merge", "-q", "main", "-m", "merge main into beta")
        self.assertEqual(self.merge("verify", task=b)[0], 0)
        self.assertEqual(self.merge("land", task=b)[0], 0)

        self.assertEqual(self.merge("wait", "--timeout", "0", task=a)[0], 0)
        self.assertEqual(self.merge("verify", task=a)[0], 0)
        code, _, err = self.merge("land", task=a)
        self.assertEqual(code, 3)
        self.assertIn("does not contain main", err)
        self.assertEqual(self.states(), [(a, "turn")], "the entry keeps the turn")

    def test_when_the_target_has_not_moved_the_branch_already_contains_it_and_lands_as_it_is(self) -> None:
        """Documents the ancestry rule: the target is an ancestor of the branch, so a land after new commits
        is a plain fast-forward of what was verified. The target is not merged again only because it did not move."""
        a, wa = self.session("alpha", "task/alpha")
        self.land_first(a, wa)
        self.assertEqual(self.merge("land", task=a)[0], 0)
        self.commit(wa, "second.txt", "second")
        self.merge("enter", task=a)
        self.assertEqual(self.merge("wait", "--timeout", "0", task=a)[0], 0)
        self.assertEqual(self.merge("verify", task=a)[0], 0)
        self.assertEqual(self.merge("land", task=a)[0], 0)
        self.assertEqual(self.git(self.repo, "show", "main:second.txt"), "second")


class TakeOutTests(MergeFixture):
    """A take-out (bkf merge leave by the owner, typed into the session) stops the merge flow for good."""

    def test_a_waiter_whose_entry_is_taken_out_gets_exit_two_and_no_instruction_to_re_enter(self) -> None:
        a, _ = self.session("alpha", "task/alpha")
        b, _ = self.session("beta", "task/beta")
        self.merge("enter", task=a)
        self.merge("enter", task=b)

        def take_out(_seconds: float) -> None:
            self.assertEqual(self.merge("leave", task=b)[0], 0)

        with patch.object(bkf_merge.time, "sleep", side_effect=take_out):
            code, _, err = self.merge("wait", "--timeout", "30", task=b)

        self.assertEqual(code, 2)
        self.assertIn("the owner took the branch out of the merge queue", err)
        self.assertIn("do not re-enter on your own", err)
        self.assertNotIn("run bkf merge enter", err)
        self.assertEqual((self.card(b).status, self.card(b).attention), ("working", None))

    def test_verify_and_land_after_a_take_out_are_refused_with_exit_five_and_no_re_enter_instruction(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", task=a)
        self.assertEqual(self.merge("leave", task=a)[0], 0)
        for command in ("verify", "land"):
            with self.subTest(command):
                code, _, err = self.merge(command, task=a)
                self.assertEqual(code, 5)
                self.assertIn("not in the merge queue", err)
                self.assertIn("do not re-enter on your own", err)
                self.assertNotIn("run bkf merge enter", err)

    def test_a_to_merge_task_outside_the_queue_may_start_and_one_inside_it_may_not(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", task=a)
        environ = {**self.env, "BKF_TASKS_DIR": str(self.store)}
        with patch.dict(os.environ, environ, clear=False):
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
                code = bkf_task.main(["start", a])
        self.assertEqual(code, 1)
        self.assertIn("is in the merge queue", stderr.getvalue())
        self.assertEqual(self.card(a).status, "to-merge")

        self.assertEqual(self.merge("leave", task=a)[0], 0)
        self.assertEqual(self.card(a).status, "working")
        self.merge("enter", task=a)
        self.edit_queue(lambda queue: queue["entries"].clear())  # a task left in to-merge with no entry
        self.assertEqual(self.card(a).status, "to-merge")
        with patch.dict(os.environ, environ, clear=False):
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                code = bkf_task.main(["start", a])
        self.assertEqual(code, 0)
        self.assertEqual(self.card(a).status, "working")


class RecoveryDropTests(MergeFixture):
    """A drop by recovery is not the owner's take-out: the session is told so and may enter again."""

    def test_a_holder_that_lost_its_lease_is_told_it_may_enter_again_on_verify(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        b, _ = self.session("beta", "task/beta")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", task=a)
        self.merge("enter", task=b)
        self.edit_queue(lambda queue: queue["entries"][0].update(lease_until=self.minutes_ago(5)))
        self.assertEqual(self.merge("wait", "--timeout", "0", task=b)[0], 0)

        code, _, err = self.merge("verify", task=a)

        self.assertEqual(code, 5)
        self.assertIn("not in the merge queue", err)
        self.assertIn("the queue removed it, not the owner", err)
        self.assertIn("no sign of life for 60 minutes", err)
        self.assertIn("You may run bkf merge enter again", err)
        self.assertNotIn("do not re-enter", err)
        self.assertEqual(self.merge("enter", task=a)[0], 0, "the session re-enters at the back")
        self.assertEqual(self.states(), [(b, "turn"), (a, "waiting")])

    def test_a_dormant_waiter_is_told_it_may_enter_again_when_its_wait_ends(self) -> None:
        a, _ = self.session("alpha", "task/alpha")
        b, _ = self.session("beta", "task/beta")
        self.merge("enter", task=a)
        self.merge("enter", task=b)

        def stop_polling(_seconds: float) -> None:
            self.edit_queue(lambda queue: queue["entries"][1].update(seen=self.minutes_ago(10)))

        with patch.object(bkf_merge.time, "sleep", side_effect=stop_polling):
            code, _, err = self.merge("wait", "--timeout", "30", task=b)

        self.assertEqual(code, 2)
        self.assertIn("did not poll for the turn for 3 minutes", err)
        self.assertIn("the queue removed it, not the owner", err)
        self.assertIn("You may run bkf merge enter again", err)
        self.assertNotIn("tell the owner", err)

    def test_a_task_whose_branch_already_landed_is_not_told_to_enter_again(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", task=a)
        self.merge("verify", task=a)
        self.git(self.repo, "merge", "-q", "--ff-only", "task/alpha")
        self.edit_queue(lambda queue: queue["entries"][0].update(phase="landing"))
        b, _ = self.session("beta", "task/beta")
        self.assertEqual(self.merge("enter", task=b)[0], 0)  # recovery records a's land as landed

        code, _, err = self.merge("verify", task=a)

        self.assertEqual(code, 5)
        self.assertIn("its branch already landed", err)
        self.assertIn("enter again only with new commits", err)
        self.assertNotIn("You may run bkf merge enter again", err)


@unittest.skipUnless(shutil.which("tmux"), "tmux is not on PATH")
class WindowTaskTests(MergeFixture):
    """The task of a window: enter creates it when the window has none, and every command finds it there."""

    def setUp(self) -> None:
        super().setUp()
        self.tmux = ThrowawayTmux()
        self.addCleanup(self.tmux.close)

    def window_env(self, pane: str) -> dict[str, str]:
        return self.tmux.env_for(pane, BKF_TASKS_DIR=self.store, HOME=self.root)

    def test_enter_with_no_id_creates_the_task_and_tags_the_window(self) -> None:
        a, wa = self.session("unused", "task/window-a")
        window, pane = self.tmux.new_window(str(wa), "Window A")
        environ = self.window_env(pane)
        self.assertIsNone(task_window.current_task(environ))
        self.assertEqual(self.merge("enter", environ=environ, cwd=wa)[0], 0)
        tagged = task_window.current_task(environ)
        self.assertIsNotNone(tagged)
        self.assertNotEqual(tagged, a, "the window had no task, so its own task is made")
        self.assertEqual((self.card(tagged).title, self.card(tagged).status), ("Window A", "to-merge"))
        self.assertEqual(self.card(tagged).worktree, None)
        self.assertEqual(self.states(), [(tagged, "turn")], "the queue was idle, so the new entry has the turn")

    def test_enter_wait_verify_land_twice_in_one_window_with_no_id(self) -> None:
        _, wa = self.session("unused", "task/window-a")
        self.commit(wa, "first.txt", "first")
        _, pane = self.tmux.new_window(str(wa), "Window A")
        environ = self.window_env(pane)
        for name in ("first", "second"):
            if name == "second":
                self.commit(wa, "second.txt", "second")
            self.assertEqual(self.merge("enter", environ=environ, cwd=wa)[0], 0, name)
            self.assertEqual(self.merge("wait", "--timeout", "0", environ=environ, cwd=wa)[0], 0, name)
            self.assertEqual(self.merge("verify", environ=environ, cwd=wa)[0], 0, name)
            code, out, err = self.merge("land", environ=environ, cwd=wa)
            self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(self.git(self.repo, "show", "main:second.txt"), "second")
        tagged = task_window.current_task(environ)
        self.assertEqual(self.card(tagged).status, "working")
        self.assertEqual(len(task_store.list_tasks(self.store).tasks), 2, "one task for the window, one for the session")

    def test_enter_in_a_window_whose_task_ended_takes_the_task_back_to_working_first(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        _, pane = self.tmux.new_window(str(wa), "Window A")
        task_window.set_task(pane, a, self.window_env(pane))
        task_store.update(self.store, a, lambda card: task_store.end(card, note="ended: test"))
        self.assertEqual(self.merge("enter", environ=self.window_env(pane), cwd=wa)[0], 0)
        self.assertEqual(self.card(a).status, "to-merge")

    def other_repository(self, name: str, branch: str) -> tuple[Path, Path]:
        """A second repository and a worktree of it on branch, as a session of another project has."""
        other = self.root / name
        other.mkdir()
        self.git(other, "init", "-q", "-b", "main")
        self.commit(other, "seed.txt", "seed")
        worktree = self.root / "worktrees" / f"{name}-{branch.replace('/', '-')}"
        self.git(other, "worktree", "add", "-q", "-b", branch, str(worktree), "main")
        return other, worktree

    def test_a_window_of_one_repository_lands_a_branch_of_another_in_its_own_queue(self) -> None:
        a, _ = self.session("alpha", "task/alpha")  # the window's task belongs to the main fixture's repository
        other, wb = self.other_repository("other", "task/other-branch")
        self.commit(wb, "other.txt", "other")
        _, pane = self.tmux.new_window(str(wb), "Other")
        environ = self.window_env(pane)
        task_window.set_task(pane, a, environ)
        self.assertEqual(self.merge("enter", environ=environ, cwd=wb)[0], 0)
        self.assertEqual(self.merge("wait", "--timeout", "0", environ=environ, cwd=wb)[0], 0)
        self.assertEqual(self.merge("verify", environ=environ, cwd=wb)[0], 0)
        self.assertEqual(self.merge("land", environ=environ, cwd=wb)[0], 0)
        self.assertEqual(self.git(other, "show", "main:other.txt"), "other")
        self.assertFalse(merge_store.queue_path(self.store, task_store.repo_identity(self.repo)).exists(),
                         "the task's own repository has no queue file")
        self.assertEqual(self.card(a).status, "working")

    def test_after_a_land_in_another_repository_verify_reads_the_history_of_that_queue(self) -> None:
        a, _ = self.session("alpha", "task/alpha")
        _, wb = self.other_repository("other", "task/other-branch")
        self.commit(wb, "other.txt", "other")
        _, pane = self.tmux.new_window(str(wb), "Other")
        environ = self.window_env(pane)
        task_window.set_task(pane, a, environ)
        for step in (["enter"], ["wait", "--timeout", "0"], ["verify"], ["land"]):
            self.assertEqual(self.merge(*step, environ=environ, cwd=wb)[0], 0, step)
        code, _, err = self.merge("verify", environ=environ, cwd=wb)
        self.assertNotEqual(code, 0)
        self.assertIn("already landed", err)

    def test_a_broken_queue_file_of_another_repository_stops_neither_merge_nor_reap(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        other, _ = self.other_repository("broken", "task/broken")
        broken = merge_store.queue_path(self.store, task_store.repo_identity(other))
        broken.parent.mkdir(parents=True)
        broken.write_text("{not json", encoding="utf-8")
        self.assertEqual(self.merge("enter", task=a, cwd=wa)[0], 0)
        task_reap.reap(self.store, {}, runner=lambda args, stdin=None: Result(1, "", "no server running"),
                       now=datetime.now(timezone.utc))
        self.assertEqual(self.card(a).status, "to-merge")
        for step in (["wait", "--timeout", "0"], ["verify"], ["land"]):
            self.assertEqual(self.merge(*step, task=a, cwd=wa)[0], 0, step)
        self.assertEqual(self.git(self.repo, "show", "main:alpha.txt"), "alpha")

    def test_the_hook_renews_the_lease_of_the_queue_that_holds_the_task(self) -> None:
        a, _ = self.session("alpha", "task/alpha")
        other, wb = self.other_repository("other", "task/other-branch")
        _, pane = self.tmux.new_window(str(wb), "Other")
        environ = self.window_env(pane)
        task_window.set_task(pane, a, environ)
        self.assertEqual(self.merge("enter", environ=environ, cwd=wb)[0], 0)
        other_queue = merge_store.queue_path(self.store, task_store.repo_identity(other))
        almost_out = merge_store.stamp(datetime.now(timezone.utc) + timedelta(minutes=55))
        queue = merge_store.load(other_queue)
        queue["entries"][0]["lease_until"] = almost_out
        merge_store.save(self.store, other_queue, queue)
        with patch("task_window.current_task", return_value=a), contextlib.redirect_stdout(io.StringIO()):
            task_hook.run(environ={**environ, "TMUX_PANE": pane}, stream=io.StringIO(json.dumps(
                {"hook_event_name": "PostToolUse", "tool_name": "Bash", "transcript_path": "/claude/s.jsonl"})))
        self.assertGreater(merge_store.load(other_queue)["entries"][0]["lease_until"], almost_out)

    def test_reap_leaves_a_queued_task_alone_and_leave_finds_it_from_any_folder(self) -> None:
        a, _ = self.session("alpha", "task/alpha")
        other, wb = self.other_repository("other", "task/other-branch")
        self.assertEqual(self.merge("enter", task=a, cwd=wb)[0], 0)
        task_reap.reap(self.store, {}, runner=lambda args, stdin=None: Result(1, "", "no server running"),
                       now=datetime.now(timezone.utc))
        self.assertEqual(self.card(a).status, "to-merge", "reap leaves a queued task")
        plain = self.root / "plain"
        plain.mkdir()
        code, out, err = self.merge("leave", task=a, cwd=plain)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Left the merge queue", out)
        self.assertEqual(self.card(a).status, "working")

    def test_a_second_enter_from_another_repository_is_refused_and_names_the_first_worktree(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        _, wb = self.other_repository("other", "task/other-branch")
        self.assertEqual(self.merge("enter", task=a, cwd=wb)[0], 0)
        code, _, err = self.merge("enter", task=a, cwd=wa)
        self.assertEqual(code, 1)
        self.assertIn(str(wb), err)

    def test_enter_in_a_window_whose_tagged_task_was_deleted_makes_a_new_one(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        _, pane = self.tmux.new_window(str(wa), "Window A")
        environ = self.window_env(pane)
        task_window.set_task(pane, a, environ)
        task_store.delete(self.store, a)
        self.assertEqual(self.merge("enter", environ=environ, cwd=wa)[0], 0)
        made = task_window.current_task(environ)
        self.assertIsNotNone(made)
        self.assertNotEqual(made, a)
        self.assertEqual(self.card(made).status, "to-merge")

    def test_two_enters_in_one_untagged_window_from_two_processes_make_one_task(self) -> None:
        _, wa = self.session("alpha", "task/alpha")
        _, pane = self.tmux.new_window(str(wa), "Window A")
        environment = {**os.environ, **self.window_env(pane), "PYTHONPATH": str(TOOLING)}
        processes = [
            subprocess.Popen([sys.executable, "-m", "bkf_merge", "enter"], env=environment, cwd=str(wa),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for _ in range(2)
        ]
        results = [process.communicate() for process in processes]
        self.assertEqual([process.returncode for process in processes], [0, 0], results)
        made = [task.id for task in task_store.list_tasks(self.store).tasks if task.title == "Window A"]
        self.assertEqual(len(made), 1, "the store lock lets one process make the window's task")
        self.assertEqual(task_window.current_task(environment), made[0])

    def test_verify_and_land_from_another_worktree_are_refused(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        b, wb = self.session("beta", "task/beta")
        self.commit(wa, "alpha.txt", "alpha")
        self.assertEqual(self.merge("enter", task=a)[0], 0)
        self.assertEqual(self.merge("wait", "--timeout", "0", task=a)[0], 0)
        code, _, err = self.merge("verify", task=a, cwd=wb)
        self.assertEqual(code, 1)
        self.assertIn(str(wa), err)
        self.assertEqual(self.merge("verify", task=a)[0], 0)
        code, _, err = self.merge("land", task=a, cwd=wb)
        self.assertEqual(code, 1)
        self.assertIn(str(wa), err)
        self.assertEqual(self.card(a).status, "to-merge", "nothing was landed")

    def test_enter_of_an_entry_from_another_worktree_is_refused_and_names_its_worktree(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        _, wb = self.session("beta", "task/beta")
        self.assertEqual(self.merge("enter", task=a)[0], 0)
        code, _, err = self.merge("enter", task=a, cwd=wb)
        self.assertEqual(code, 1)
        self.assertIn(str(wa), err)

    def test_no_pane_is_refused_and_tmux_is_never_called(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        with patch("task_tmux.default_runner", side_effect=AssertionError("tmux was called")):
            code, _, err = self.merge("enter", environ=self.env, cwd=wa)
            self.assertEqual(code, 1)
            self.assertIn("not in a tmux window", err)
            code, _, err = self.merge("wait", "--timeout", "0", environ=self.env, cwd=wa)
            self.assertEqual(code, 1)
            self.assertNotEqual(self.merge("verify", environ=self.env, task=a)[0], 0)
        self.assertFalse(self.queue_file().exists(), "no refused call wrote the queue")


class CommentsMergeTests(MergeFixture):
    def setUp(self) -> None:
        super().setUp()
        bkf_comments.set_enforcement(True)

    def clean_session(self, title: str, branch: str, name: str = "alpha.py") -> tuple[str, Path]:
        task, worktree = self.session(title, branch)
        self.commit(worktree, name, "x = 1")
        self.assertEqual(self.merge("enter", task=task)[0], 0)
        return task, worktree

    def test_a_clean_branch_verifies_and_lands_while_enforcement_is_on(self) -> None:
        a, _ = self.clean_session("alpha", "task/alpha")
        self.assertEqual(self.merge("verify", task=a)[0], 0)
        self.assertEqual(self.merge("land", task=a)[0], 0)
        self.assertEqual(self.git(self.repo, "show", "main:alpha.py"), "x = 1")

    def test_a_branch_with_a_comment_is_refused_and_nothing_is_recorded(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        self.commit(wa, "alpha.py", "x = 1  # note")
        self.merge("enter", task=a)
        code, _, err = self.merge("verify", task=a)
        self.assertEqual(code, 1)
        self.assertIn("alpha.py:1: # note", err)
        self.assertIn("1 comment in 1 file", err)
        self.assertIn("fix: delete it;", err)
        self.assertIn("bkf comments", err)
        self.assertIsNone(self.queue()["entries"][0]["verified"])
        self.assertEqual(self.states(), [(a, "turn")], "the entry keeps the turn")

    def test_a_refusal_lists_at_most_twenty_comments_and_the_total(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        self.commit(wa, "alpha.py", "".join(f"# note {number}\n" for number in range(25)))
        self.merge("enter", task=a)
        code, _, err = self.merge("verify", task=a)
        self.assertEqual(code, 1)
        self.assertEqual(err.count("alpha.py:"), 20)
        self.assertIn("... and 5 more", err)
        self.assertIn("25 comments in 1 file", err)

    def test_a_fixed_branch_verifies_and_lands_on_the_same_turn(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        self.commit(wa, "alpha.py", "x = 1  # note")
        self.merge("enter", task=a)
        self.assertEqual(self.merge("verify", task=a)[0], 1)
        self.commit(wa, "alpha.py", "x = 1")
        self.assertEqual(self.merge("verify", task=a)[0], 0)
        self.assertEqual(self.merge("land", task=a)[0], 0)

    def test_a_settings_file_that_is_not_json_refuses_verify(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        self.commit(wa, ".plan-run.json", "{not json")
        self.merge("enter", task=a)
        code, _, err = self.merge("verify", task=a)
        self.assertEqual(code, 1)
        self.assertIn(".plan-run.json cannot be read as JSON", err)
        self.assertIsNone(self.queue()["entries"][0]["verified"])

    def test_a_missing_parser_package_refuses_verify_and_says_to_reinstall(self) -> None:
        a, _ = self.clean_session("alpha", "task/alpha")
        with patch.dict(sys.modules, {"tree_sitter_swift": None}):
            code, _, err = self.merge("verify", task=a)
        self.assertEqual(code, 1)
        self.assertIn("reinstall bkf", err)
        self.assertIsNone(self.queue()["entries"][0]["verified"])

    def test_an_install_that_does_not_know_the_new_module_still_merges(self) -> None:
        bkf_comments.set_enforcement(False)
        code = "import sys; sys.modules['bkf_comments'] = None; import bkf_merge"
        loaded = subprocess.run([sys.executable, "-c", code], cwd=Path(bkf_merge.__file__).parent,
                                capture_output=True, text=True)
        self.assertEqual((loaded.returncode, loaded.stderr), (0, ""))
        a, wa = self.session("alpha", "task/alpha")
        self.commit(wa, "alpha.py", "x = 1  # note")
        self.merge("enter", task=a)
        with patch.dict(sys.modules, {"bkf_comments": None}):
            self.assertEqual(self.merge("verify", task=a)[0], 0)
        self.assertEqual(self.merge("land", task=a)[0], 0)

    def test_with_enforcement_off_verify_ignores_comments_and_a_missing_parser(self) -> None:
        bkf_comments.set_enforcement(False)
        a, wa = self.session("alpha", "task/alpha")
        self.commit(wa, "alpha.py", "x = 1  # note")
        self.merge("enter", task=a)
        with patch.dict(sys.modules, {"tree_sitter_swift": None}):
            self.assertEqual(self.merge("verify", task=a)[0], 0)
        self.assertEqual(self.merge("land", task=a)[0], 0)

    def test_a_head_that_moves_during_the_scan_is_refused_and_verify_runs_again(self) -> None:
        a, wa = self.clean_session("alpha", "task/alpha")
        scan = bkf_comments.find_comments

        def scan_then_commit(root, paths=None):
            found = scan(root, paths)
            self.commit(wa, "late.py", "y = 2")
            return found

        with patch("bkf_comments.find_comments", side_effect=scan_then_commit):
            code, _, err = self.merge("verify", task=a)
        self.assertEqual(code, 1)
        self.assertIn("changed while bkf comments checked it", err)
        self.assertIsNone(self.queue()["entries"][0]["verified"])
        self.assertEqual(self.merge("verify", task=a)[0], 0)

    def test_the_scan_runs_while_the_store_lock_is_free(self) -> None:
        a, _ = self.clean_session("alpha", "task/alpha")
        free: list[bool] = []
        scan = bkf_comments.find_comments

        def probe(root, paths=None):
            descriptor = os.open(self.store / ".lock", os.O_RDWR | os.O_CREAT, 0o644)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(descriptor, fcntl.LOCK_UN)
                free.append(True)
            except BlockingIOError:
                free.append(False)
            finally:
                os.close(descriptor)
            return scan(root, paths)

        with patch("bkf_comments.find_comments", side_effect=probe):
            self.assertEqual(self.merge("verify", task=a)[0], 0)
        self.assertEqual(free, [True])

    def test_not_your_turn_and_a_dirty_tree_are_refused_first_while_comments_remain(self) -> None:
        a, wa = self.session("alpha", "task/alpha")
        b, wb = self.session("beta", "task/beta")
        self.commit(wa, "alpha.py", "x = 1  # note")
        self.commit(wb, "beta.py", "y = 2  # note")
        self.merge("enter", task=a)
        self.merge("enter", task=b)
        code, _, err = self.merge("verify", task=b)
        self.assertEqual((code, "not your turn" in err), (5, True))
        (wa / "alpha.py").write_text("x = 1  # note\nchanged\n", encoding="utf-8")
        code, _, err = self.merge("verify", task=a)
        self.assertEqual(code, 1)
        self.assertIn("uncommitted changes", err)
        self.assertNotIn("does not verify", err)


if __name__ == "__main__":
    unittest.main()
