from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import bkf_comments
import bkf_merge
import bkf_store
import merge_store
import session_tmux
from throwaway_tmux import ThrowawayTmux, requires_tmux_server


TOOLING = Path(__file__).resolve().parents[1]
GIT_IDENTITY = ["-c", "user.email=e2e@example.invalid", "-c", "user.name=test", "-c", "commit.gpgsign=false"]


def fake_where(environ, runner=None):
    return session_tmux.Where("main", "@" + environ.get("TMUX_PANE", "%0").lstrip("%"), "window")


class MergeFixture(unittest.TestCase):
    fake_window = True
    own_steps: tuple[object, ...] = ()

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.store = self.root / "store"
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git(self.repo, "init", "-q", "-b", "main")
        self.commit(self.repo, "seed.txt", "seed")
        self.env = {"BKF_STATE_DIR": str(self.store), "HOME": str(self.root)}
        self.windowed = {**self.env, "TMUX_PANE": "%1"}
        self.dead_windows: set[str] = set()
        home = self.root / "home"
        home.mkdir()
        patcher = patch.dict(os.environ, {"HOME": str(home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        own = patch("bkf_check.own_steps", side_effect=lambda *_: self.own_steps)
        own.start()
        self.addCleanup(own.stop)
        if self.fake_window:
            for target, fake in (
                ("session_tmux.where", fake_where),
                ("session_tmux.window_alive", lambda window, **_: window not in self.dead_windows),
            ):
                fake_patch = patch(target, side_effect=fake)
                fake_patch.start()
                self.addCleanup(fake_patch.stop)

    @property
    def default_env(self) -> dict[str, str]:
        return self.windowed if self.fake_window else self.env

    def git(self, cwd: Path, *arguments: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(cwd), *GIT_IDENTITY, *arguments], capture_output=True, text=True, check=True,
        )
        return result.stdout.strip()

    def commit(self, cwd: Path, name: str, text: str) -> None:
        (cwd / name).write_text(text + "\n", encoding="utf-8")
        self.git(cwd, "add", name)
        self.git(cwd, "commit", "-q", "-m", f"add {name}")

    def session(self, branch: str) -> Path:
        worktree = self.root / "worktrees" / branch.replace("/", "-")
        self.git(self.repo, "worktree", "add", "-q", "-b", branch, str(worktree), "main")
        return worktree

    def merge(self, *arguments: str, environ: dict[str, str] | None = None,
              cwd: Path | None = None) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        previous = os.getcwd()
        os.chdir(cwd or self.repo)
        try:
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = bkf_merge.main(list(arguments), environ=environ or self.default_env, store=self.store)
        finally:
            os.chdir(previous)
        return code, stdout.getvalue(), stderr.getvalue()

    def queue_file(self, target: str = "main") -> Path:
        return merge_store.queue_path(self.store, bkf_store.repo_identity(self.repo), target)

    def queue(self, target: str = "main") -> dict:
        queue = merge_store.load(self.queue_file(target))
        assert queue is not None
        return queue

    def edit_queue(self, change) -> None:
        queue = self.queue()
        change(queue)
        merge_store.save(self.store, self.queue_file(), queue)

    def states(self) -> list[tuple[str, str]]:
        return [(entry["branch"], entry["state"]) for entry in self.queue()["entries"]]

    def events(self, name: str) -> list[dict]:
        return [event for event in self.queue()["events"] if event["event"] == name]

    def minutes_ago(self, minutes: int) -> str:
        return merge_store.stamp(datetime.now(timezone.utc) - timedelta(minutes=minutes))


class TwoSessionQueueTests(MergeFixture):
    def test_two_sessions_land_one_after_the_other_and_the_second_merges_the_first(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.commit(wa, "alpha.txt", "alpha")
        self.commit(wb, "beta.txt", "beta")

        self.assertEqual(self.merge("enter", cwd=wa)[0], 0)
        code, out, _ = self.merge("enter", cwd=wb)
        self.assertEqual(code, 0)
        self.assertIn("Position 2, 1 ahead", out)
        self.assertEqual(self.merge("wait", "--timeout", "0", cwd=wb)[0], 75)
        self.assertEqual(self.merge("wait", "--timeout", "0", cwd=wa)[0], 0)

        self.assertEqual(self.merge("verify", cwd=wa)[0], 0)
        code, out, _ = self.merge("land", cwd=wa)
        self.assertEqual(code, 0, out)
        self.assertIn("Landed task/alpha on main", out)
        self.assertEqual(self.states(), [("task/beta", "turn")])

        self.assertEqual(self.merge("wait", "--timeout", "0", cwd=wb)[0], 0)
        self.git(wb, "merge", "-q", "main", "-m", "merge main into beta")
        self.assertEqual(self.merge("verify", cwd=wb)[0], 0)
        self.assertEqual(self.merge("land", cwd=wb)[0], 0)

        self.assertEqual(self.git(self.repo, "show", "main:alpha.txt"), "alpha")
        self.assertEqual(self.git(self.repo, "show", "main:beta.txt"), "beta")
        self.assertEqual(self.queue()["entries"], [])
        self.assertEqual([event["branch"] for event in self.events("landed")], ["task/alpha", "task/beta"])

    def test_enter_is_idempotent_and_wait_joins_a_branch_that_is_not_queued(self) -> None:
        wa = self.session("task/alpha")
        self.assertEqual(self.merge("enter", cwd=wa)[0], 0)
        self.assertEqual(self.merge("enter", cwd=wa)[0], 0)
        self.assertEqual(self.states(), [("task/alpha", "turn")])
        wb = self.session("task/beta")
        code, out, _ = self.merge("wait", "--timeout", "0", cwd=wb)
        self.assertEqual(code, 75)
        self.assertIn("Entered the merge queue", out)
        self.assertEqual(self.states(), [("task/alpha", "turn"), ("task/beta", "waiting")])

    def test_wait_takes_the_worktree_it_is_given_when_it_joins(self) -> None:
        loose = self.root / "loose"
        self.git(self.repo, "worktree", "add", "-q", "-b", "task/loose", str(loose), "main")
        code, out, err = self.merge("wait", "--timeout", "0", "--worktree", str(loose))
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(self.queue()["entries"][0]["branch"], "task/loose")
        self.assertEqual(self.queue()["entries"][0]["worktree"], str(loose))
        self.assertIn("Your turn", out)

    def test_enter_records_the_window_the_session_is_in(self) -> None:
        wa = self.session("task/alpha")
        self.assertEqual(self.merge("enter", cwd=wa, environ={**self.env, "TMUX_PANE": "%7"})[0], 0)
        self.assertEqual(self.queue()["entries"][0]["window"], "@7")


class FailureAndLeaveTests(MergeFixture):
    def test_a_failed_turn_passes_to_the_next_and_the_branch_says_why(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", cwd=wa)
        self.merge("enter", cwd=wb)

        code, out, _ = self.merge("fail", "--reason", "tests break on main", cwd=wa)

        self.assertEqual(code, 0, out)
        self.assertIn("tests break on main", out)
        self.assertEqual(self.events("failed")[-1]["branch"], "task/alpha")
        self.assertEqual(self.events("failed")[-1]["reason"], "tests break on main")
        self.assertEqual(self.states(), [("task/beta", "turn")])
        self.assertEqual(self.merge("wait", "--timeout", "0", cwd=wb)[0], 0)
        self.assertEqual(self.merge("enter", cwd=wa)[0], 0)
        self.assertEqual(self.states(), [("task/beta", "turn"), ("task/alpha", "waiting")])

    def test_leave_gives_the_turn_on_and_the_branch_is_out_of_the_queue(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.merge("enter", cwd=wa)
        self.merge("enter", cwd=wb)

        self.assertEqual(self.merge("leave", cwd=wb)[0], 0)
        self.assertEqual(self.states(), [("task/alpha", "turn")])

        self.assertEqual(self.merge("leave", cwd=wa)[0], 0)
        self.assertEqual(self.queue()["entries"], [])
        code, out, _ = self.merge("leave", cwd=wa)
        self.assertEqual(code, 0)
        self.assertIn("not in the merge queue", out)


class LandRefusalTests(MergeFixture):
    def test_landing_without_a_verify_is_refused_with_exit_three(self) -> None:
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", cwd=wa)
        code, _, err = self.merge("land", cwd=wa)
        self.assertEqual(code, 3)
        self.assertIn("not verified", err)

    def test_the_target_moving_after_verify_is_refused_with_exit_three_and_recorded(self) -> None:
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", cwd=wa)
        self.assertEqual(self.merge("verify", cwd=wa)[0], 0)
        self.commit(self.repo, "other.txt", "other")

        code, _, err = self.merge("land", cwd=wa)

        self.assertEqual(code, 3)
        self.assertIn("main moved after verify", err)
        self.assertIn("main-moved", [event["event"] for event in self.queue()["events"]])
        self.assertEqual(self.states(), [("task/alpha", "turn")], "the entry keeps the turn")
        self.git(wa, "merge", "-q", "main", "-m", "merge main")
        self.assertEqual(self.merge("verify", cwd=wa)[0], 0)
        self.assertEqual(self.merge("land", cwd=wa)[0], 0)
        self.assertEqual(self.git(self.repo, "show", "main:alpha.txt"), "alpha")

    def test_a_branch_without_the_target_is_refused_before_its_checks_run_with_exit_three(self) -> None:
        wa = self.session("task/alpha")
        self.commit(self.repo, "other.txt", "other")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", cwd=wa)
        code, _, err = self.merge("verify", cwd=wa)
        self.assertEqual(code, 3)
        self.assertIn("does not contain main", err)

    def test_a_dirty_main_checkout_is_refused_with_exit_four_and_the_turn_is_kept(self) -> None:
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", cwd=wa)
        self.merge("verify", cwd=wa)
        (self.repo / "seed.txt").write_text("changed by hand\n", encoding="utf-8")

        code, _, err = self.merge("land", cwd=wa)

        self.assertEqual(code, 4)
        self.assertIn("uncommitted changes", err)
        self.assertEqual(self.queue()["entries"][0]["phase"], "testing")
        self.git(self.repo, "checkout", "--", "seed.txt")
        self.assertEqual(self.merge("land", cwd=wa)[0], 0)

    def test_only_the_holder_may_verify_or_land(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        wc = self.session("task/gamma")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", cwd=wa)
        self.merge("enter", cwd=wb)
        code, _, err = self.merge("verify", cwd=wb)
        self.assertEqual((code, "not your turn" in err), (5, True))
        self.assertEqual(self.merge("land", cwd=wb)[0], 5)
        self.assertEqual(self.merge("verify", cwd=wc)[0], 5, "a branch that never entered is not in the queue")

    def test_refusals_that_need_no_queue_change(self) -> None:
        wa = self.session("task/alpha")
        self.assertEqual(self.merge("enter", cwd=wa, environ=self.env)[0], 1, "not in a tmux window")
        code, _, err = self.merge("enter")
        self.assertEqual(code, 1)
        self.assertIn("is the target", err)
        self.merge("enter", cwd=wa)
        self.assertEqual(self.merge("enter", "--target", "develop", cwd=wa)[0], 0)
        for step in (["wait", "--timeout", "0"], ["verify"], ["land"], ["leave"]):
            code, _, err = self.merge(*step, cwd=wa)
            self.assertEqual(code, 1, step)
            self.assertIn("task/alpha is in the merge queues of", err)
            self.assertIn("for develop, main: pass --target", err)
        self.assertEqual(self.states(), [("task/alpha", "turn")])
        self.assertEqual(self.merge("leave", "--target", "develop", cwd=wa)[0], 0)
        self.assertEqual(self.queue("develop")["entries"], [])
        self.assertEqual(self.merge("wait", "--timeout", "0", cwd=wa)[0], 0, "one queue left: no --target needed")


class TargetQueueTests(MergeFixture):
    def test_two_targets_of_one_repository_have_their_own_turns(self) -> None:
        self.git(self.repo, "branch", "release")
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.commit(wa, "alpha.txt", "alpha")
        self.commit(wb, "beta.txt", "beta")

        self.assertEqual(self.merge("enter", cwd=wb)[0], 0)
        code, out, _ = self.merge("enter", "--target", "release", cwd=wa)
        self.assertEqual(code, 0)
        self.assertIn("for release (task/alpha). It is your turn", out)
        self.assertEqual(self.merge("wait", "--timeout", "0", cwd=wa)[0], 0)
        self.assertEqual(self.merge("wait", "--timeout", "0", cwd=wb)[0], 0)
        self.assertEqual(self.states(), [("task/beta", "turn")])
        self.assertEqual([(e["branch"], e["state"]) for e in self.queue("release")["entries"]],
                         [("task/alpha", "turn")])

        self.assertEqual(self.merge("verify", cwd=wa)[0], 0)
        code, out, err = self.merge("land", cwd=wa)
        self.assertEqual(code, 0, err)
        self.assertIn("Landed task/alpha on release", out)
        self.assertEqual(self.merge("verify", cwd=wb)[0], 0)
        self.assertEqual(self.merge("land", cwd=wb)[0], 0)

        self.assertEqual(self.git(self.repo, "show", "release:alpha.txt"), "alpha")
        self.assertEqual(self.git(self.repo, "show", "main:beta.txt"), "beta")
        self.assertNotIn("alpha.txt", self.git(self.repo, "ls-tree", "--name-only", "main"))
        self.assertNotEqual(self.queue_file("main"), self.queue_file("release"))

    def test_status_shows_one_queue_per_target_and_the_place_in_it(self) -> None:
        self.git(self.repo, "branch", "release")
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.merge("enter", "--target", "release", cwd=wa)
        self.merge("enter", cwd=wb)
        for arguments in (["status", "--json"], ["status", "--json", "--repo", str(wa)],
                          ["status", "--json", "--worktree", str(wa)]):
            code, out, _ = self.merge(*arguments)
            self.assertEqual(code, 0, arguments)
            payload = json.loads(out)
            self.assertEqual(
                sorted((queue["target"], [entry["branch"] for entry in queue["entries"]]) for queue in payload["queues"]),
                [("main", ["task/beta"]), ("release", ["task/alpha"])], arguments,
            )
        self.assertEqual(payload["place"], {"in_queue": True, "position": 1, "state": "turn", "queue_ahead": 0})
        code, out, _ = self.merge("status")
        self.assertIn("lands on main", out)
        self.assertIn("lands on release", out)

    def test_a_queue_file_at_the_per_repository_path_of_an_older_bkf_keeps_its_place(self) -> None:
        self.git(self.repo, "branch", "release")
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        repo = bkf_store.repo_identity(self.repo)
        legacy = self.store / ".merge" / bkf_store.repo_key(repo) / "queue.json"
        queue = merge_store.new_queue(repo, "release")
        now = datetime.now(timezone.utc)
        merge_store.add(queue, "task/alpha", str(wa), "@1", now)
        merge_store.promote(queue, now, timedelta(minutes=60))
        merge_store.save(self.store, legacy, queue)

        code, out, _ = self.merge("status", "--json", "--worktree", str(wa))
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual([q["target"] for q in payload["queues"]], ["release"])
        self.assertTrue(payload["place"]["in_queue"])
        self.assertTrue(legacy.exists(), "status reads the old file and changes nothing")

        self.assertEqual(self.merge("wait", "--timeout", "0", cwd=wa)[0], 0)
        self.assertFalse(legacy.exists())
        moved = self.queue("release")
        self.assertEqual(moved["entries"][0]["entered"], queue["entries"][0]["entered"])
        self.assertEqual(moved["events"][:2], queue["events"])
        self.assertEqual(self.merge("verify", cwd=wa)[0], 0)
        self.assertEqual(self.merge("land", cwd=wa)[0], 0)
        self.assertEqual(self.git(self.repo, "show", "release:alpha.txt"), "alpha")
        self.assertEqual([e["event"] for e in self.queue("release")["events"]],
                         ["entered", "turn-started", "verified", "landed"])


class RecoveryTests(MergeFixture):
    def test_a_holder_whose_lease_expired_loses_the_turn_and_the_next_gets_it(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.merge("enter", cwd=wa)
        self.merge("enter", cwd=wb)
        self.edit_queue(lambda queue: queue["entries"][0].update(lease_until=self.minutes_ago(5)))

        code, out, err = self.merge("wait", "--timeout", "0", cwd=wb)

        self.assertEqual(code, 0, err)
        self.assertIn("Removed task/alpha from the merge queue: no sign of life", out)
        self.assertEqual(self.states(), [("task/beta", "turn")])
        self.assertEqual(len(self.events("lock-recovered")), 1)

    def test_a_holder_whose_window_is_gone_loses_the_turn(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.merge("enter", cwd=wa, environ={**self.env, "TMUX_PANE": "%1"})
        self.merge("enter", cwd=wb, environ={**self.env, "TMUX_PANE": "%2"})
        self.dead_windows.add("@1")

        code, out, err = self.merge("wait", "--timeout", "0", cwd=wb, environ={**self.env, "TMUX_PANE": "%2"})

        self.assertEqual(code, 0, err)
        self.assertIn("its tmux window is gone", out)
        self.assertEqual(self.states(), [("task/beta", "turn")])

    def test_a_waiter_that_stops_polling_is_dropped_and_its_own_wait_ends_with_exit_two(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.merge("enter", cwd=wa)
        self.merge("enter", cwd=wb)

        def stop_polling(_seconds: float) -> None:
            self.edit_queue(lambda queue: queue["entries"][1].update(seen=self.minutes_ago(10)))

        with patch.object(bkf_merge.time, "sleep", side_effect=stop_polling):
            code, _, err = self.merge("wait", "--timeout", "30", cwd=wb)

        self.assertEqual(code, 2)
        self.assertIn("did not poll for the turn for 3 minutes", err)
        self.assertEqual(self.states(), [("task/alpha", "turn")])
        self.assertIn("task/beta", [event["branch"] for event in self.events("dropped-dormant")])

    def test_a_dormant_entry_is_dropped_by_any_other_command(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", cwd=wa)
        self.merge("enter", cwd=wb)
        self.edit_queue(lambda queue: queue["entries"][1].update(seen=self.minutes_ago(10)))
        self.assertEqual(self.merge("verify", cwd=wa)[0], 0)
        self.assertEqual(self.states(), [("task/alpha", "turn")])
        self.assertIn("dropped-dormant", [event["event"] for event in self.queue()["events"]])

    def test_a_crashed_land_whose_branch_reached_the_target_counts_as_landed(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", cwd=wa)
        self.merge("verify", cwd=wa)
        self.git(self.repo, "merge", "-q", "--ff-only", "task/alpha")
        self.edit_queue(lambda queue: queue["entries"][0].update(phase="landing"))

        self.assertEqual(self.merge("enter", cwd=wb)[0], 0)

        self.assertEqual(self.states(), [("task/beta", "turn")])
        landed = [event for event in self.events("landed") if event["branch"] == "task/alpha"]
        self.assertEqual(len(landed), 1)

    def test_a_crashed_land_whose_branch_did_not_reach_the_target_fails_with_the_reason_recorded(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", cwd=wa)
        self.merge("verify", cwd=wa)
        self.edit_queue(lambda queue: queue["entries"][0].update(phase="landing"))

        self.assertEqual(self.merge("enter", cwd=wb)[0], 0)

        self.assertEqual(self.states(), [("task/beta", "turn")])
        self.assertIn("the land did not finish", self.events("failed")[-1]["reason"])
        self.assertEqual(self.events("failed")[-1]["branch"], "task/alpha")


class StatusTests(MergeFixture):
    def test_status_json_has_the_documented_shape_and_changes_nothing(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.merge("enter", cwd=wa)
        self.merge("enter", cwd=wb)
        before_file = self.queue_file().read_text(encoding="utf-8")

        code, out, _ = self.merge("status", "--json", "--worktree", str(wb))

        self.assertEqual(code, 0)
        self.assertEqual(self.queue_file().read_text(encoding="utf-8"), before_file)
        payload = json.loads(out)
        self.assertEqual(sorted(payload), ["place", "queues", "schema", "store"])
        self.assertEqual((payload["schema"], payload["store"]), (2, str(self.store.absolute())))
        queue = payload["queues"][0]
        self.assertEqual(sorted(queue), ["entries", "events", "lock", "repo", "target", "target_head"])
        self.assertEqual(queue["repo"], bkf_store.repo_identity(self.repo))
        self.assertEqual(queue["target"], "main")
        self.assertEqual(queue["target_head"], self.git(self.repo, "rev-parse", "main"))
        self.assertEqual(sorted(queue["lock"]),
                         ["branch", "lease_until", "phase", "since", "stale", "window", "worktree"])
        self.assertEqual((queue["lock"]["branch"], queue["lock"]["window"], queue["lock"]["phase"],
                          queue["lock"]["stale"]), ("task/alpha", "@1", "testing", False))
        self.assertEqual(
            sorted(queue["entries"][1]),
            ["branch", "entered", "position", "stale", "state", "turn_since", "window", "worktree"],
        )
        self.assertEqual((queue["entries"][1]["position"], queue["entries"][1]["state"]), (2, "waiting"))
        self.assertEqual(payload["place"], {"in_queue": True, "position": 2, "state": "waiting", "queue_ahead": 1})

    def test_status_text_names_the_branch_of_the_worktree(self) -> None:
        wa = self.session("task/alpha")
        self.merge("enter", cwd=wa)
        code, out, _ = self.merge("status", "--worktree", str(wa))
        self.assertEqual(code, 0)
        self.assertIn("branch task/alpha: in queue True, position 1, state turn", out)

    def test_a_stale_lock_is_reported_without_anyone_polling(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.merge("enter", cwd=wa)
        self.merge("enter", cwd=wb)
        self.edit_queue(lambda queue: queue["entries"][0].update(lease_until=self.minutes_ago(5)))
        code, out, _ = self.merge("status", "--json")
        queue = json.loads(out)["queues"][0]
        self.assertTrue(queue["lock"]["stale"])
        self.assertEqual(len(queue["entries"]), 2, "status does not recover the queue")

    def test_status_of_a_worktree_ignores_the_same_branch_queued_in_another_repository(self) -> None:
        wa = self.session("task/alpha")
        other = self.root / "other"
        other.mkdir()
        self.git(other, "init", "-q", "-b", "main")
        self.commit(other, "seed.txt", "seed")
        wo = self.root / "worktrees" / "other-task-alpha"
        self.git(other, "worktree", "add", "-q", "-b", "task/alpha", str(wo), "main")
        self.assertEqual(self.merge("enter", cwd=wo)[0], 0)

        code, out, _ = self.merge("status", "--json", "--worktree", str(wa))

        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["place"]["in_queue"], False)

    def test_status_with_no_queue_is_empty_and_an_unqueued_worktree_is_not_in_queue(self) -> None:
        code, out, _ = self.merge("status", "--json")
        self.assertEqual((code, json.loads(out)["queues"]), (0, []))
        code, out, _ = self.merge("status")
        self.assertEqual((code, out.strip()), (0, "The merge queue is empty."))
        wa = self.session("task/alpha")
        code, out, _ = self.merge("status", "--json", "--worktree", str(wa))
        self.assertEqual(json.loads(out)["place"],
                         {"in_queue": False, "position": None, "state": None, "queue_ahead": None})


class LeaseTests(MergeFixture):
    def test_a_window_event_renews_only_the_lease_of_the_holder_in_that_window(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.merge("enter", cwd=wa, environ={**self.env, "TMUX_PANE": "%1"})
        self.merge("enter", cwd=wb, environ={**self.env, "TMUX_PANE": "%2"})
        almost_out = merge_store.stamp(datetime.now(timezone.utc) + timedelta(minutes=55))
        self.edit_queue(lambda queue: queue["entries"][0].update(lease_until=almost_out))

        merge_store.touch_from_hook(self.store, "@1", self.env)
        renewed = self.queue()["entries"][0]["lease_until"]
        self.assertGreater(renewed, almost_out)

        merge_store.touch_from_hook(self.store, "@2", self.env)
        self.assertEqual(self.queue()["entries"][0]["lease_until"], renewed)


class CommandShapeTests(MergeFixture):
    def test_each_command_exits_zero_on_the_happy_path_and_the_store_has_one_queue_file(self) -> None:
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        self.assertEqual(self.merge("enter", cwd=wa)[0], 0)
        self.assertEqual(self.merge("wait", "--timeout", "0", cwd=wa)[0], 0)
        self.assertEqual(self.merge("verify", cwd=wa)[0], 0)
        self.assertEqual(self.merge("land", cwd=wa)[0], 0)
        self.assertEqual(merge_store.queue_paths(self.store), [self.queue_file()])
        self.assertRegex(self.queue_file().parent.name, r"^[A-Za-z0-9-]+-[0-9a-f]{8}$")


class LandCycleTests(MergeFixture):
    def land_first(self, worktree: Path) -> None:
        self.commit(worktree, "first.txt", "first")
        self.assertEqual(self.merge("enter", cwd=worktree)[0], 0)
        self.assertEqual(self.merge("wait", "--timeout", "0", cwd=worktree)[0], 0)
        self.assertEqual(self.merge("verify", cwd=worktree)[0], 0)

    def test_a_land_leaves_the_queue_and_names_the_next_steps(self) -> None:
        wa = self.session("task/alpha")
        self.land_first(wa)
        code, out, err = self.merge("land", cwd=wa)
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(out, "Landed task/alpha on main. To land more work, commit and run bkf merge enter again; "
                              "to clean up, bkf merge --close.\n")
        self.assertEqual(self.states(), [])
        landed = self.events("landed")
        self.assertEqual(landed[-1]["reason"], f"task/alpha at {self.git(wa, 'rev-parse', 'HEAD')[:12]}")

    def test_the_second_land_runs_the_same_way_after_enter_again(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.land_first(wa)
        self.assertEqual(self.merge("land", cwd=wa)[0], 0)
        self.commit(wb, "beta.txt", "beta")
        self.merge("enter", cwd=wb)
        self.assertEqual(self.merge("wait", "--timeout", "0", cwd=wb)[0], 0)
        self.git(wb, "merge", "-q", "main", "-m", "merge main into beta")
        self.assertEqual(self.merge("verify", cwd=wb)[0], 0)
        self.assertEqual(self.merge("land", cwd=wb)[0], 0)

        self.commit(wa, "second.txt", "second")
        self.assertEqual(self.merge("enter", cwd=wa)[0], 0, "re-entry after a land")
        self.assertEqual(self.merge("wait", "--timeout", "0", cwd=wa)[0], 0)
        self.git(wa, "merge", "-q", "main", "-m", "merge main into alpha again")
        self.assertEqual(self.merge("verify", cwd=wa)[0], 0)
        code, out, err = self.merge("land", cwd=wa)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("To land more work", out)
        self.assertEqual(self.git(self.repo, "show", "main:second.txt"), "second")
        self.assertEqual(self.git(self.repo, "show", "main:beta.txt"), "beta")

    def test_a_second_land_without_merging_a_moved_target_is_refused_with_exit_three(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.land_first(wa)
        self.assertEqual(self.merge("land", cwd=wa)[0], 0)
        self.commit(wb, "beta.txt", "beta")
        self.merge("enter", cwd=wb)
        self.commit(wa, "second.txt", "second")
        self.merge("enter", cwd=wa)
        self.assertEqual(self.merge("wait", "--timeout", "0", cwd=wb)[0], 0)
        self.git(wb, "merge", "-q", "main", "-m", "merge main into beta")
        self.assertEqual(self.merge("verify", cwd=wb)[0], 0)
        self.assertEqual(self.merge("land", cwd=wb)[0], 0)

        self.assertEqual(self.merge("wait", "--timeout", "0", cwd=wa)[0], 0)
        code, _, err = self.merge("verify", cwd=wa)
        self.assertEqual(code, 3)
        self.assertIn("does not contain main", err)
        self.assertEqual(self.states(), [("task/alpha", "turn")], "the entry keeps the turn")

    def test_when_the_target_has_not_moved_the_branch_already_contains_it_and_lands_as_it_is(self) -> None:
        wa = self.session("task/alpha")
        self.land_first(wa)
        self.assertEqual(self.merge("land", cwd=wa)[0], 0)
        self.commit(wa, "second.txt", "second")
        self.merge("enter", cwd=wa)
        self.assertEqual(self.merge("wait", "--timeout", "0", cwd=wa)[0], 0)
        self.assertEqual(self.merge("verify", cwd=wa)[0], 0)
        self.assertEqual(self.merge("land", cwd=wa)[0], 0)
        self.assertEqual(self.git(self.repo, "show", "main:second.txt"), "second")

    def test_verify_with_the_worktree_option_works_from_another_folder(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", cwd=wa)
        self.merge("wait", "--timeout", "0", cwd=wa)
        code, out, err = self.merge("verify", "--worktree", str(wa), cwd=wb)
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(self.merge("land", "--worktree", str(wa), cwd=self.repo)[0], 0)


class TakeOutTests(MergeFixture):
    def test_a_waiter_whose_entry_is_taken_out_gets_exit_two_and_no_instruction_to_re_enter(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.merge("enter", cwd=wa)
        self.merge("enter", cwd=wb)

        def take_out(_seconds: float) -> None:
            self.assertEqual(self.merge("leave", cwd=wb)[0], 0)

        with patch.object(bkf_merge.time, "sleep", side_effect=take_out):
            code, _, err = self.merge("wait", "--timeout", "30", cwd=wb)

        self.assertEqual(code, 2)
        self.assertIn("the owner took the branch out of the merge queue", err)
        self.assertIn("do not re-enter on your own", err)
        self.assertNotIn("run bkf merge enter", err)

    def test_verify_and_land_after_a_take_out_are_refused_with_exit_five_and_no_re_enter_instruction(self) -> None:
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", cwd=wa)
        self.assertEqual(self.merge("leave", cwd=wa)[0], 0)
        for command in ("verify", "land"):
            with self.subTest(command):
                code, _, err = self.merge(command, cwd=wa)
                self.assertEqual(code, 5)
                self.assertIn("not in the merge queue", err)
                self.assertIn("do not re-enter on your own", err)
                self.assertNotIn("run bkf merge enter", err)


class RecoveryDropTests(MergeFixture):
    def test_a_holder_that_lost_its_lease_is_told_it_may_enter_again_on_verify(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", cwd=wa)
        self.merge("enter", cwd=wb)
        self.edit_queue(lambda queue: queue["entries"][0].update(lease_until=self.minutes_ago(5)))
        self.assertEqual(self.merge("wait", "--timeout", "0", cwd=wb)[0], 0)

        code, _, err = self.merge("verify", cwd=wa)

        self.assertEqual(code, 5)
        self.assertIn("not in the merge queue", err)
        self.assertIn("the queue removed it, not the owner", err)
        self.assertIn("no sign of life for 60 minutes", err)
        self.assertIn("You may run bkf merge enter again", err)
        self.assertNotIn("do not re-enter", err)
        self.assertEqual(self.merge("enter", cwd=wa)[0], 0, "the session re-enters at the back")
        self.assertEqual(self.states(), [("task/beta", "turn"), ("task/alpha", "waiting")])

    def test_a_dormant_waiter_is_told_it_may_enter_again_when_its_wait_ends(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.merge("enter", cwd=wa)
        self.merge("enter", cwd=wb)

        def stop_polling(_seconds: float) -> None:
            self.edit_queue(lambda queue: queue["entries"][1].update(seen=self.minutes_ago(10)))

        with patch.object(bkf_merge.time, "sleep", side_effect=stop_polling):
            code, _, err = self.merge("wait", "--timeout", "30", cwd=wb)

        self.assertEqual(code, 2)
        self.assertIn("did not poll for the turn for 3 minutes", err)
        self.assertIn("the queue removed it, not the owner", err)
        self.assertIn("You may run bkf merge enter again", err)
        self.assertNotIn("tell the owner", err)

    def test_a_branch_whose_land_already_finished_is_not_told_to_enter_again(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.commit(wa, "alpha.txt", "alpha")
        self.merge("enter", cwd=wa)
        self.merge("verify", cwd=wa)
        self.git(self.repo, "merge", "-q", "--ff-only", "task/alpha")
        self.edit_queue(lambda queue: queue["entries"][0].update(phase="landing"))
        self.assertEqual(self.merge("enter", cwd=wb)[0], 0)

        code, _, err = self.merge("verify", cwd=wa)

        self.assertEqual(code, 5)
        self.assertIn("its branch already landed", err)
        self.assertIn("enter again only with new commits", err)
        self.assertNotIn("You may run bkf merge enter again", err)


class BrokenQueueTests(MergeFixture):
    def test_a_broken_queue_file_of_another_repository_stops_neither_merge(self) -> None:
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        other = self.root / "broken"
        other.mkdir()
        self.git(other, "init", "-q", "-b", "main")
        self.commit(other, "seed.txt", "seed")
        broken = merge_store.queue_path(self.store, bkf_store.repo_identity(other), "main")
        broken.parent.mkdir(parents=True)
        broken.write_text("{not json", encoding="utf-8")
        for step in (["enter"], ["wait", "--timeout", "0"], ["verify"], ["land"]):
            self.assertEqual(self.merge(*step, cwd=wa)[0], 0, step)
        self.assertEqual(self.git(self.repo, "show", "main:alpha.txt"), "alpha")


@requires_tmux_server
class WindowTests(MergeFixture):
    fake_window = False

    def setUp(self) -> None:
        super().setUp()
        self.tmux = ThrowawayTmux()
        self.addCleanup(self.tmux.close)

    def window_env(self, pane: str) -> dict[str, str]:
        return self.tmux.env_for(pane, BKF_STATE_DIR=self.store, HOME=self.root)

    def other_repository(self, name: str, branch: str) -> tuple[Path, Path]:
        other = self.root / name
        other.mkdir()
        self.git(other, "init", "-q", "-b", "main")
        self.commit(other, "seed.txt", "seed")
        worktree = self.root / "worktrees" / f"{name}-{branch.replace('/', '-')}"
        self.git(other, "worktree", "add", "-q", "-b", branch, str(worktree), "main")
        return other, worktree

    def test_enter_records_the_real_window_of_the_pane(self) -> None:
        wa = self.session("task/window-a")
        window, pane = self.tmux.new_window(str(wa), "Window A")
        environ = self.window_env(pane)
        self.assertEqual(self.merge("enter", environ=environ, cwd=wa)[0], 0)
        self.assertEqual(self.queue()["entries"][0]["window"], window)
        self.assertEqual(self.states(), [("task/window-a", "turn")])

    def test_enter_wait_verify_land_twice_in_one_window(self) -> None:
        wa = self.session("task/window-a")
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

    def test_a_window_of_one_repository_lands_a_branch_of_another_in_its_own_queue(self) -> None:
        other, wb = self.other_repository("other", "task/other-branch")
        self.commit(wb, "other.txt", "other")
        _, pane = self.tmux.new_window(str(wb), "Other")
        environ = self.window_env(pane)
        for step in (["enter"], ["wait", "--timeout", "0"], ["verify"], ["land"]):
            self.assertEqual(self.merge(*step, environ=environ, cwd=wb)[0], 0, step)
        self.assertEqual(self.git(other, "show", "main:other.txt"), "other")
        self.assertFalse(self.queue_file().exists(), "the main repository has no queue file")

    def test_after_a_land_in_another_repository_verify_reads_the_history_of_that_queue(self) -> None:
        _, wb = self.other_repository("other", "task/other-branch")
        self.commit(wb, "other.txt", "other")
        _, pane = self.tmux.new_window(str(wb), "Other")
        environ = self.window_env(pane)
        for step in (["enter"], ["wait", "--timeout", "0"], ["verify"], ["land"]):
            self.assertEqual(self.merge(*step, environ=environ, cwd=wb)[0], 0, step)
        code, _, err = self.merge("verify", environ=environ, cwd=wb)
        self.assertNotEqual(code, 0)
        self.assertIn("already landed", err)

    def test_two_enters_from_two_processes_in_one_window_make_one_entry(self) -> None:
        wa = self.session("task/window-a")
        _, pane = self.tmux.new_window(str(wa), "Window A")
        environment = {**os.environ, **self.window_env(pane), "PYTHONPATH": str(TOOLING)}
        processes = [
            subprocess.Popen([sys.executable, "-m", "bkf_merge", "enter"], env=environment, cwd=str(wa),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for _ in range(2)
        ]
        results = [process.communicate() for process in processes]
        self.assertEqual([process.returncode for process in processes], [0, 0], results)
        self.assertEqual([entry["branch"] for entry in self.queue()["entries"]], ["task/window-a"])

    def test_simultaneous_enters_from_separate_processes_are_all_recorded(self) -> None:
        worktrees = []
        for index in range(6):
            worktree = self.session(f"task/s{index}")
            _, pane = self.tmux.new_window(str(worktree), f"S{index}")
            worktrees.append((worktree, pane))
        processes = [
            subprocess.Popen(
                [sys.executable, "-m", "bkf_merge", "enter"],
                env={**os.environ, **self.window_env(pane), "PYTHONPATH": str(TOOLING)},
                cwd=str(worktree), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            for worktree, pane in worktrees
        ]
        results = [process.communicate() for process in processes]
        self.assertEqual([process.returncode for process in processes], [0] * 6, results)
        entries = self.queue()["entries"]
        self.assertEqual(sorted(entry["branch"] for entry in entries), [f"task/s{index}" for index in range(6)])
        self.assertEqual([entry["state"] for entry in entries].count("turn"), 1)


class NoWindowTests(MergeFixture):
    def test_no_pane_is_refused_and_tmux_is_never_called(self) -> None:
        wa = self.session("task/alpha")
        with patch("session_tmux.where", side_effect=AssertionError("tmux was called")):
            code, _, err = self.merge("enter", environ=self.env, cwd=wa)
            self.assertEqual(code, 1)
            self.assertIn("not in a tmux window", err)
            code, _, err = self.merge("wait", "--timeout", "0", environ=self.env, cwd=wa)
            self.assertEqual(code, 1)
        self.assertFalse(self.queue_file().exists(), "no refused call wrote the queue")

    def test_wait_on_a_queued_branch_works_from_a_shell_with_no_pane(self) -> None:
        wa = self.session("task/alpha")
        self.assertEqual(self.merge("enter", cwd=wa)[0], 0)
        self.assertEqual(self.merge("wait", "--timeout", "0", environ=self.env, cwd=wa)[0], 0)


class CommentsMergeTests(MergeFixture):
    def setUp(self) -> None:
        super().setUp()
        bkf_comments.set_enforcement(True)

    def clean_session(self, branch: str, name: str = "alpha.py") -> Path:
        worktree = self.session(branch)
        self.commit(worktree, name, "x = 1")
        self.assertEqual(self.merge("enter", cwd=worktree)[0], 0)
        return worktree

    def test_a_clean_branch_verifies_and_lands_while_enforcement_is_on(self) -> None:
        wa = self.clean_session("task/alpha")
        self.assertEqual(self.merge("verify", cwd=wa)[0], 0)
        self.assertEqual(self.merge("land", cwd=wa)[0], 0)
        self.assertEqual(self.git(self.repo, "show", "main:alpha.py"), "x = 1")

    def test_a_branch_with_a_comment_is_refused_and_nothing_is_recorded(self) -> None:
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.py", "x = 1  # note")
        self.merge("enter", cwd=wa)
        code, _, err = self.merge("verify", cwd=wa)
        self.assertEqual(code, 1)
        self.assertIn("alpha.py:1: # note", err)
        self.assertIn("1 comment in 1 file", err)
        self.assertIn("fix: delete it;", err)
        self.assertIn("bkf comments", err)
        self.assertIsNone(self.queue()["entries"][0]["verified"])
        self.assertEqual(self.states(), [("task/alpha", "turn")], "the entry keeps the turn")

    def test_a_refusal_lists_at_most_twenty_comments_and_the_total(self) -> None:
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.py", "".join(f"# note {number}\n" for number in range(25)))
        self.merge("enter", cwd=wa)
        code, _, err = self.merge("verify", cwd=wa)
        self.assertEqual(code, 1)
        self.assertEqual(err.count("alpha.py:"), 20)
        self.assertIn("... and 5 more", err)
        self.assertIn("25 comments in 1 file", err)

    def test_a_fixed_branch_verifies_and_lands_on_the_same_turn(self) -> None:
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.py", "x = 1  # note")
        self.merge("enter", cwd=wa)
        self.assertEqual(self.merge("verify", cwd=wa)[0], 1)
        self.commit(wa, "alpha.py", "x = 1")
        self.assertEqual(self.merge("verify", cwd=wa)[0], 0)
        self.assertEqual(self.merge("land", cwd=wa)[0], 0)

    def test_a_settings_file_that_is_not_json_refuses_verify(self) -> None:
        wa = self.session("task/alpha")
        self.commit(wa, "bkf.json", "{not json")
        self.merge("enter", cwd=wa)
        code, _, err = self.merge("verify", cwd=wa)
        self.assertEqual(code, 1)
        self.assertIn("bkf.json cannot be read as JSON", err)
        self.assertIsNone(self.queue()["entries"][0]["verified"])

    def test_a_missing_parser_package_refuses_verify_and_says_to_reinstall(self) -> None:
        wa = self.clean_session("task/alpha")
        with patch.dict(sys.modules, {"tree_sitter_swift": None}):
            code, _, err = self.merge("verify", cwd=wa)
        self.assertEqual(code, 1)
        self.assertIn("reinstall bkf", err)
        self.assertIsNone(self.queue()["entries"][0]["verified"])

    def test_an_install_that_does_not_know_the_new_module_still_merges(self) -> None:
        bkf_comments.set_enforcement(False)
        code = "import sys; sys.modules['bkf_comments'] = None; import bkf_merge"
        loaded = subprocess.run([sys.executable, "-c", code], cwd=Path(bkf_merge.__file__).parent,
                                capture_output=True, text=True)
        self.assertEqual((loaded.returncode, loaded.stderr), (0, ""))
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.py", "x = 1  # note")
        self.merge("enter", cwd=wa)
        with patch.dict(sys.modules, {"bkf_comments": None}):
            self.assertEqual(self.merge("verify", cwd=wa)[0], 0)
        self.assertEqual(self.merge("land", cwd=wa)[0], 0)

    def test_with_enforcement_off_verify_ignores_comments_and_a_missing_parser(self) -> None:
        bkf_comments.set_enforcement(False)
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.py", "x = 1  # note")
        self.merge("enter", cwd=wa)
        with patch.dict(sys.modules, {"tree_sitter_swift": None}):
            self.assertEqual(self.merge("verify", cwd=wa)[0], 0)
        self.assertEqual(self.merge("land", cwd=wa)[0], 0)

    def test_a_head_that_moves_during_the_scan_is_refused_and_verify_runs_again(self) -> None:
        wa = self.clean_session("task/alpha")
        scan = bkf_comments.find_comments

        def scan_then_commit(root, paths=None):
            found = scan(root, paths)
            self.commit(wa, "late.py", "y = 2")
            return found

        with patch("bkf_comments.find_comments", side_effect=scan_then_commit):
            code, _, err = self.merge("verify", cwd=wa)
        self.assertEqual(code, 1)
        self.assertIn("changed while bkf comments checked it", err)
        self.assertIsNone(self.queue()["entries"][0]["verified"])
        self.assertEqual(self.merge("verify", cwd=wa)[0], 0)

    def test_the_scan_runs_while_the_store_lock_is_free(self) -> None:
        wa = self.clean_session("task/alpha")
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
            self.assertEqual(self.merge("verify", cwd=wa)[0], 0)
        self.assertEqual(free, [True])

    def test_not_your_turn_and_a_dirty_tree_are_refused_first_while_comments_remain(self) -> None:
        wa = self.session("task/alpha")
        wb = self.session("task/beta")
        self.commit(wa, "alpha.py", "x = 1  # note")
        self.commit(wb, "beta.py", "y = 2  # note")
        self.merge("enter", cwd=wa)
        self.merge("enter", cwd=wb)
        code, _, err = self.merge("verify", cwd=wb)
        self.assertEqual((code, "not your turn" in err), (5, True))
        (wa / "alpha.py").write_text("x = 1  # note\nchanged\n", encoding="utf-8")
        code, _, err = self.merge("verify", cwd=wa)
        self.assertEqual(code, 1)
        self.assertIn("uncommitted changes", err)
        self.assertNotIn("does not verify", err)


class ChecksMergeTests(MergeFixture):
    def setUp(self) -> None:
        super().setUp()
        self.allowed = self.root / "allowed"
        self.allowed.touch()
        self.ran = self.root / "ran"
        self.declare(self.repo, f"echo ran >> '{self.ran}'; [ -e '{self.allowed}' ]")
        state = patch.dict(os.environ, {"BKF_STATE_DIR": str(self.root / "check-state")})
        state.start()
        self.addCleanup(state.stop)

    def declare(self, checkout: Path, run: str) -> None:
        self.commit(checkout, "source.txt", "one")
        step = {"run": run, "inputs": ["source.txt"]}
        self.commit(checkout, "bkf.json", json.dumps({"check": {"version": 1, "steps": {"app": step}}}))

    def entered(self, branch: str = "task/alpha") -> Path:
        worktree = self.session(branch)
        self.commit(worktree, "source.txt", branch)
        self.assertEqual(self.merge("enter", cwd=worktree)[0], 0)
        return worktree

    def runs(self) -> int:
        return len(self.ran.read_text().split()) if self.ran.exists() else 0

    def test_verify_runs_the_declared_checks_and_the_branch_lands(self) -> None:
        wa = self.entered()
        self.assertEqual(self.merge("verify", cwd=wa)[0], 0)
        self.assertEqual(self.runs(), 1)
        self.assertEqual(self.merge("land", cwd=wa)[0], 0)

    def test_a_failing_check_is_refused_and_the_branch_cannot_land(self) -> None:
        self.allowed.unlink()
        wa = self.entered()
        code, out, err = self.merge("verify", cwd=wa)
        self.assertEqual(code, 1)
        self.assertIn("app", out)
        self.assertIn("bkf check did not pass", err)
        self.assertEqual(self.merge("land", cwd=wa)[0], 3)
        self.assertEqual(self.states(), [("task/alpha", "turn")], "the entry keeps the turn")
        self.allowed.touch()
        self.assertEqual(self.merge("verify", cwd=wa)[0], 0)
        self.assertEqual(self.merge("land", cwd=wa)[0], 0)

    def test_a_failure_after_an_earlier_verify_takes_the_earlier_one_back(self) -> None:
        wa = self.entered()
        self.assertEqual(self.merge("verify", cwd=wa)[0], 0)
        self.commit(wa, "source.txt", "worse")
        self.allowed.unlink()
        self.assertEqual(self.merge("verify", cwd=wa)[0], 1)
        self.assertEqual(self.merge("land", cwd=wa)[0], 3)

    def test_a_check_that_already_passed_does_not_run_again(self) -> None:
        wa = self.entered()
        self.merge("verify", cwd=wa)
        self.assertEqual(self.merge("verify", cwd=wa)[0], 0)
        self.assertEqual(self.runs(), 1)

    def test_nothing_runs_without_the_turn_or_with_uncommitted_changes_or_before_the_target_is_merged(self) -> None:
        wa, wb = self.entered(), self.entered("task/beta")
        self.assertEqual(self.merge("verify", cwd=wb)[0], 5)
        (wa / "source.txt").write_text("uncommitted")
        self.assertEqual(self.merge("verify", cwd=wa)[0], 1)
        self.git(wa, "checkout", "source.txt")
        self.commit(self.repo, "other.txt", "moved")
        code, _, err = self.merge("verify", cwd=wa)
        self.assertEqual(code, 3)
        self.assertIn("does not contain main", err)
        self.assertEqual(self.runs(), 0)

    def test_a_commit_made_while_the_check_runs_is_not_verified(self) -> None:
        wa = self.entered()
        commit = " ".join(["git", "-C", f"'{wa}'", *GIT_IDENTITY, "commit", "-q", "--allow-empty", "-m", "late"])
        self.git(wa, "checkout", "-q", "task/alpha")
        step = {"run": commit, "inputs": ["source.txt"]}
        self.commit(wa, "bkf.json", json.dumps({"check": {"version": 1, "steps": {"app": step}}}))
        code, _, err = self.merge("verify", cwd=wa)
        self.assertEqual(code, 1)
        self.assertIn("changed while bkf check ran", err)

    def test_a_failed_verify_takes_back_an_earlier_one_of_the_same_commit(self) -> None:
        wa = self.entered()
        self.assertEqual(self.merge("verify", cwd=wa)[0], 0)
        self.allowed.unlink()
        with patch("check_store.Store.proof_age", return_value=None):
            self.assertEqual(self.merge("verify", cwd=wa)[0], 1)
        self.assertEqual(self.merge("land", cwd=wa)[0], 3)

    def test_a_step_the_branch_needs_and_this_machine_cannot_run_is_refused(self) -> None:
        wa = self.session("task/alpha")
        step = {"run": "true", "inputs": ["source.txt"], "requires": "no-such-program"}
        self.commit(wa, "bkf.json", json.dumps({"check": {"version": 1, "steps": {"app": step}}}))
        self.merge("enter", cwd=wa)
        code, out, _ = self.merge("verify", cwd=wa)
        self.assertEqual(code, 1)
        self.assertIn("no-such-program", out)

    def test_the_comparison_is_with_the_target_of_the_queue(self) -> None:
        self.git(self.repo, "branch", "dev")
        wd = self.root / "dev"
        self.git(self.repo, "worktree", "add", "-q", str(wd), "dev")
        self.commit(wd, "source.txt", "dev")
        wa = self.root / "alpha"
        self.git(self.repo, "worktree", "add", "-q", "-b", "task/alpha", str(wa), "dev")
        self.commit(wa, "source.txt", "one")
        self.assertEqual(self.merge("enter", "--target", "dev", cwd=wa)[0], 0)
        self.assertEqual(self.merge("verify", cwd=wa)[0], 0)
        self.assertEqual(self.runs(), 1)

    def test_a_broken_declaration_is_refused(self) -> None:
        wa = self.entered()
        self.commit(wa, "bkf.json", json.dumps({"check": {"version": 1, "steps": {}}}))
        code, _, err = self.merge("verify", cwd=wa)
        self.assertEqual(code, 1)
        self.assertIn("check.steps", err)


if __name__ == "__main__":
    unittest.main()
