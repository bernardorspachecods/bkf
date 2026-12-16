from __future__ import annotations

import json
import os
from unittest.mock import patch

import bkf_merge
import merge_flow
import merge_git
import merge_store
from test_bkf_merge import MergeFixture


class FlowFixture(MergeFixture):
    def setUp(self) -> None:
        super().setUp()
        self.git(self.repo, "config", "user.name", "test")
        self.git(self.repo, "config", "user.email", "e2e@example.invalid")

    def entry_states(self) -> list[tuple[str, str]] | None:
        queue = merge_store.load(self.queue_file())
        return None if queue is None else [(entry["branch"], entry["state"]) for entry in queue["entries"]]


class FlowLandTests(FlowFixture):
    def test_the_bare_form_lands_the_branch_and_names_the_cleanup(self) -> None:
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        code, out, err = self.merge(cwd=wa)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Landed task/alpha on main", out)
        self.assertIn("to clean up, bkf merge --close", out)
        self.assertEqual(self.states(), [])
        self.assertTrue((self.repo / "alpha.txt").exists())

    def test_the_target_is_merged_into_the_branch_as_a_merge_commit_before_the_land(self) -> None:
        wa, wb = self.session("task/alpha"), self.session("task/beta")
        self.commit(wa, "alpha.txt", "alpha")
        self.assertEqual(self.merge(cwd=wa)[0], 0)
        self.commit(wb, "beta.txt", "beta")
        code, out, err = self.merge(cwd=wb)
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(len(self.git(wb, "rev-list", "--parents", "-n", "1", "HEAD").split()), 3)
        self.assertTrue((self.repo / "beta.txt").exists())
        self.assertTrue((self.repo / "alpha.txt").exists())

    def test_a_dirty_worktree_is_refused_before_the_queue_is_touched(self) -> None:
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        (wa / "loose.txt").write_text("not committed\n", encoding="utf-8")
        code, _, err = self.merge(cwd=wa)
        self.assertEqual(code, 1)
        self.assertIn("uncommitted changes: commit only this session's paths (git add <paths> && git commit -m ...), "
                      "or everything with git add -A && git commit -m ...; then bkf merge again", err)
        self.assertIsNone(merge_store.load(self.queue_file()))

    def test_the_flow_refuses_the_target_branch_itself(self) -> None:
        code, _, err = self.merge(cwd=self.repo)
        self.assertEqual(code, 1)
        self.assertIn("branch main is the target", err)

    def test_close_removes_the_worktree_and_the_branch_and_says_where_to_go(self) -> None:
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        code, out, err = self.merge("--close", cwd=wa)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn(f"Removed the worktree {wa}.", out)
        self.assertIn("Deleted the branch task/alpha.", out)
        self.assertIn(f"Next: cd {self.repo}", out)
        self.assertFalse(wa.exists())
        self.assertEqual(self.git(self.repo, "branch", "--list", "task/alpha"), "")

    def test_close_after_a_land_removes_the_branch_without_joining_the_queue(self) -> None:
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        self.assertEqual(self.merge(cwd=wa)[0], 0)
        code, out, err = self.merge("--close", cwd=wa)
        self.assertEqual((code, err), (0, ""), out)
        self.assertNotIn("Entered the merge queue", out)
        self.assertNotIn(("task/alpha", "waiting"), self.states())
        self.assertEqual(self.states(), [])
        self.assertFalse(wa.exists())
        self.assertEqual(self.git(self.repo, "branch", "--list", "task/alpha"), "")

    def test_without_close_an_already_landed_branch_is_reported_and_kept(self) -> None:
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        self.assertEqual(self.merge(cwd=wa)[0], 0)
        code, out, err = self.merge(cwd=wa)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("task/alpha is already on main: nothing to land.", out)
        self.assertIn("bkf merge --close", out)
        self.assertTrue(wa.exists())

    def test_close_deletes_a_landed_branch_when_the_main_checkout_has_another_branch(self) -> None:
        self.git(self.repo, "checkout", "-q", "-b", "task/other")
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        code, out, err = self.merge("--close", cwd=wa)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Landed task/alpha on main", out)
        self.assertIn("Deleted the branch task/alpha.", out)
        self.assertFalse(wa.exists())
        self.assertEqual(self.git(self.repo, "branch", "--list", "task/alpha"), "")
        self.assertEqual(self.git(self.repo, "rev-parse", "--abbrev-ref", "HEAD"), "task/other")

    def test_close_from_the_main_checkout_removes_nothing(self) -> None:
        self.git(self.repo, "checkout", "-q", "-b", "task/main-work")
        self.commit(self.repo, "work.txt", "work")
        code, out, err = self.merge("--close", cwd=self.repo)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("This session is in the main checkout: nothing to remove.", out)
        self.assertEqual(self.git(self.repo, "branch", "--list", "task/main-work").strip(), "* task/main-work")


class DeleteBranchTests(FlowFixture):
    def test_delete_branch_refuses_a_branch_not_contained_in_the_target(self) -> None:
        self.git(self.repo, "checkout", "-q", "-b", "task/open")
        self.commit(self.repo, "open.txt", "open")
        self.git(self.repo, "checkout", "-q", "main")
        with self.assertRaises(merge_git.GitError) as raised:
            merge_git.delete_branch(self.repo, "task/open", "main")
        self.assertIn("the branch task/open is not contained in main", str(raised.exception))
        self.assertEqual(self.git(self.repo, "branch", "--list", "task/open").strip(), "task/open")

    def test_delete_branch_keeps_a_contained_branch_that_another_worktree_has_checked_out(self) -> None:
        wa = self.session("task/alpha")
        with self.assertRaises(merge_git.GitError):
            merge_git.delete_branch(self.repo, "task/alpha", "main")
        self.assertEqual(self.git(self.repo, "branch", "--list", "task/alpha").strip(), "+ task/alpha")
        self.assertEqual(self.git(wa, "rev-parse", "--abbrev-ref", "HEAD"), "task/alpha")


class FlowConflictAndMoveTests(FlowFixture):
    def test_a_conflict_stops_with_the_merge_in_progress_and_a_rerun_resumes(self) -> None:
        wa = self.session("task/alpha")
        self.commit(wa, "seed.txt", "branch")
        self.commit(self.repo, "seed.txt", "main")
        code, _, err = self.merge(cwd=wa)
        self.assertEqual(code, 1)
        self.assertIn("resolve the conflicts, commit, then bkf merge again", err)
        self.assertEqual(self.states(), [("task/alpha", "turn")])

        code, _, err = self.merge(cwd=wa)
        self.assertEqual(code, 1)
        self.assertIn("uncommitted changes", err)

        (wa / "seed.txt").write_text("resolved\n", encoding="utf-8")
        self.git(wa, "add", "seed.txt")
        self.git(wa, "commit", "-q", "-m", "resolve the merge")
        code, out, err = self.merge(cwd=wa)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Landed task/alpha on main", out)
        self.assertEqual(self.states(), [])

    def test_a_target_that_moves_before_the_land_is_merged_again(self) -> None:
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        real = merge_flow.merge_git.merge_into
        calls: list[str] = []

        def moving(path, target):
            result = real(path, target)
            if not calls:
                self.commit(self.repo, "moved.txt", "moved")
            calls.append(target)
            return result

        with patch.object(merge_flow.merge_git, "merge_into", side_effect=moving):
            code, out, err = self.merge(cwd=wa)
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(len(calls), 2)
        self.assertIn("main moved after the branch merged it: merging it again (1 of 3).", out)
        self.assertTrue((self.repo / "moved.txt").exists())
        self.assertIn("Landed task/alpha on main", out)

    def test_a_target_that_keeps_moving_is_refused_after_three_merges_again(self) -> None:
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        real = merge_flow.merge_git.merge_into
        calls: list[str] = []

        def always_moving(path, target):
            result = real(path, target)
            self.commit(self.repo, f"moved-{len(calls)}.txt", "moved")
            calls.append(target)
            return result

        with patch.object(merge_flow.merge_git, "merge_into", side_effect=always_moving):
            code, _, err = self.merge(cwd=wa)
        self.assertEqual(code, 1)
        self.assertEqual(len(calls), 4)
        self.assertIn("main kept moving while the branch was merged: bkf merge again", err)
        self.assertEqual(self.states(), [("task/alpha", "turn")], "the entry keeps the turn")


class FlowLeftAndChecksTests(FlowFixture):
    def test_an_entry_taken_out_while_waiting_ends_the_flow_with_exit_two(self) -> None:
        wa, wb = self.session("task/alpha"), self.session("task/beta")
        self.commit(wa, "alpha.txt", "alpha")
        self.assertEqual(self.merge("enter", cwd=wb)[0], 0)
        left: list[bool] = []

        def take_out(_seconds: float) -> None:
            if not left:
                left.append(True)
                self.assertEqual(self.merge("leave", cwd=wa)[0], 0)

        with patch.object(bkf_merge.time, "sleep", side_effect=take_out):
            code, _, err = self.merge(cwd=wa)
        self.assertEqual(code, 2)
        self.assertIn("your entry left the merge queue", err)
        self.assertIn("Stop the merge flow", err)

    def test_a_failed_check_gives_the_turn_on_and_a_rerun_after_the_fix_lands_it(self) -> None:
        allowed = self.root / "allowed"
        step = {"run": f"[ -e '{allowed}' ]", "inputs": ["source.txt"]}
        self.commit(self.repo, "source.txt", "one")
        self.commit(self.repo, "bkf.json", json.dumps({"check": {"version": 1, "steps": {"app": step}}}))
        state = patch.dict(os.environ, {"BKF_STATE_DIR": str(self.root / "check-state")})
        state.start()
        self.addCleanup(state.stop)
        wa = self.session("task/alpha")
        self.commit(wa, "source.txt", "alpha")

        code, _, err = self.merge(cwd=wa)
        self.assertEqual(code, 1)
        self.assertIn("bkf check did not pass on task/alpha: fix it, commit, then bkf merge again", err)
        self.assertEqual(self.states(), [])
        self.assertIn("bkf check did not pass on task/alpha", self.events("failed")[-1]["reason"])

        allowed.touch()
        code, out, err = self.merge(cwd=wa)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("Landed task/alpha on main", out)

    def test_checks_off_prints_the_reason_and_lands_without_running_checks(self) -> None:
        self.commit(self.repo, "bkf.json", json.dumps({"check": {"off": "nothing to test here"}}))
        wa = self.session("task/alpha")
        self.commit(wa, "alpha.txt", "alpha")
        code, out, err = self.merge(cwd=wa)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("checks off: nothing to test here", out)
        self.assertIn("Landed task/alpha on main", out)
