from __future__ import annotations

import copy
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import merge_store
from merge_store import MergeError


NOW = datetime(2026, 11, 20, 14, 30, 0, tzinfo=timezone.utc)
LEASE = timedelta(minutes=60)
REPO = "/example/repo"
OTHER_REPO = "/example/other"
BRANCH_A = "task/aaaa"
BRANCH_B = "task/bbbb"
BRANCH_C = "task/cccc"
WINDOW_A = "@1"
WINDOW_B = "@2"
WINDOW_C = "@3"
WINDOWS = {BRANCH_A: WINDOW_A, BRANCH_B: WINDOW_B, BRANCH_C: WINDOW_C}


class FakeProbe:
    def __init__(self, windows=None, landed=False) -> None:
        self.windows = windows or {}
        self.is_landed = landed

    def window_alive(self, window: str | None) -> bool | None:
        return self.windows.get(window)

    def landed(self, branch: str) -> bool:
        return self.is_landed


def queue_with(*branches: str, now: datetime = NOW) -> dict:
    queue = merge_store.new_queue(REPO, "main")
    for branch in branches:
        merge_store.add(queue, branch, f"/wt/{branch.split('/')[-1]}", WINDOWS[branch], now)
    merge_store.promote(queue, now, LEASE)
    return queue


class RepoKeyAndLeaseTests(unittest.TestCase):
    def test_repo_key_is_a_slug_that_keeps_same_named_repositories_apart(self) -> None:
        first = merge_store.repo_key("/a/b/app")
        second = merge_store.repo_key("/c/app")
        self.assertNotEqual(first, second)
        self.assertRegex(first, r"^[A-Za-z0-9-]+$")
        self.assertEqual(first, merge_store.repo_key("/a/b/app"))

    def test_queue_path_is_under_the_store_merge_folder_one_per_repository_and_target(self) -> None:
        path = merge_store.queue_path(Path("/state/store"), REPO, "main")
        self.assertEqual(path.parent.parent.parent, Path("/state/store/.merge"))
        self.assertEqual(path.name, "queue.json")
        self.assertEqual(path.parent.parent, merge_store.queue_path(Path("/state/store"), REPO, "dev/x").parent.parent)
        self.assertNotEqual(path, merge_store.queue_path(Path("/state/store"), REPO, "dev/x"))
        self.assertNotEqual(path, merge_store.queue_path(Path("/state/store"), OTHER_REPO, "main"))

    def test_lease_defaults_to_sixty_minutes_and_reads_the_environment(self) -> None:
        self.assertEqual(merge_store.lease_length({}), timedelta(minutes=60))
        self.assertEqual(merge_store.lease_length({"BKF_MERGE_LEASE_MINUTES": "5"}), timedelta(minutes=5))
        for bad in ("0", "soon", "-3"):
            with self.subTest(bad):
                with self.assertRaises(MergeError):
                    merge_store.lease_length({"BKF_MERGE_LEASE_MINUTES": bad})


class TurnTests(unittest.TestCase):
    def test_the_head_holds_the_turn_and_others_wait(self) -> None:
        queue = queue_with(BRANCH_A, BRANCH_B)
        self.assertEqual([entry["state"] for entry in queue["entries"]], ["turn", "waiting"])
        self.assertIs(merge_store.holder(queue), queue["entries"][0])
        self.assertEqual(queue["entries"][0]["lease_until"], merge_store.stamp(NOW + LEASE))

    def test_promote_does_nothing_while_someone_holds_the_turn(self) -> None:
        queue = queue_with(BRANCH_A, BRANCH_B)
        before = copy.deepcopy(queue)
        self.assertIsNone(merge_store.promote(queue, NOW, LEASE))
        self.assertEqual(queue, before)

    def test_removing_the_head_gives_the_turn_to_the_next_entry(self) -> None:
        queue = queue_with(BRANCH_A, BRANCH_B)
        merge_store.remove(queue, BRANCH_A)
        merge_store.promote(queue, NOW, LEASE)
        self.assertEqual(merge_store.holder(queue)["branch"], BRANCH_B)
        self.assertEqual(queue["events"][-1]["event"], "turn-started")

    def test_renew_extends_the_lease_and_respects_the_minimum_age(self) -> None:
        queue = queue_with(BRANCH_A)
        later = NOW + timedelta(seconds=30)
        self.assertFalse(merge_store.renew(queue, later, LEASE, branch=BRANCH_A, minimum_age=timedelta(seconds=60)))
        self.assertEqual(queue["entries"][0]["lease_until"], merge_store.stamp(NOW + LEASE))
        much_later = NOW + timedelta(minutes=5)
        self.assertTrue(
            merge_store.renew(queue, much_later, LEASE, branch=BRANCH_A, minimum_age=timedelta(seconds=60))
        )
        self.assertEqual(queue["entries"][0]["lease_until"], merge_store.stamp(much_later + LEASE))

    def test_renew_ignores_other_branches(self) -> None:
        queue = queue_with(BRANCH_A, BRANCH_B)
        self.assertFalse(merge_store.renew(queue, NOW + timedelta(hours=1), LEASE, branch=BRANCH_B))

    def test_the_event_log_keeps_the_last_fifty(self) -> None:
        queue = queue_with(BRANCH_A)
        for index in range(60):
            merge_store.log(queue, NOW, BRANCH_A, "verified", str(index))
        self.assertEqual(len(queue["events"]), merge_store.EVENTS_LIMIT)
        self.assertEqual(queue["events"][-1]["reason"], "59")
        self.assertEqual(queue["events"][0]["reason"], "10")


class RecoveryTests(unittest.TestCase):
    def test_a_healthy_queue_changes_nothing(self) -> None:
        queue = queue_with(BRANCH_A, BRANCH_B)
        before = copy.deepcopy(queue)
        self.assertEqual(merge_store.recover(queue, NOW, LEASE, FakeProbe()), [])
        self.assertEqual(queue, before)

    def test_a_holder_whose_tmux_window_is_gone_loses_the_turn(self) -> None:
        queue = queue_with(BRANCH_A, BRANCH_B)
        found = merge_store.recover(queue, NOW, LEASE, FakeProbe(windows={WINDOW_A: False}))
        self.assertEqual([(item.branch, item.event) for item in found], [(BRANCH_A, "lock-recovered")])
        self.assertEqual(found[0].reason, "its tmux window is gone")
        self.assertEqual(found[0].note, "lost its place in the merge queue: its tmux window is gone")
        self.assertEqual(merge_store.holder(queue)["branch"], BRANCH_B)
        self.assertEqual(queue["events"][-2]["event"], "lock-recovered")

    def test_a_window_that_cannot_be_checked_does_not_cost_the_turn(self) -> None:
        queue = queue_with(BRANCH_A)
        self.assertEqual(merge_store.recover(queue, NOW, LEASE, FakeProbe(windows={WINDOW_A: None})), [])

    def test_an_expired_lease_loses_the_turn(self) -> None:
        queue = queue_with(BRANCH_A, BRANCH_B)
        later = NOW + LEASE + timedelta(seconds=1)
        queue["entries"][1]["seen"] = merge_store.stamp(later)
        found = merge_store.recover(queue, later, LEASE, FakeProbe())
        self.assertEqual(found[0].reason, "no sign of life for 60 minutes")
        self.assertEqual(merge_store.holder(queue)["branch"], BRANCH_B)

    def test_a_waiter_that_stopped_polling_is_dropped_after_three_minutes(self) -> None:
        queue = queue_with(BRANCH_A, BRANCH_B)
        later = NOW + timedelta(minutes=3, seconds=1)
        merge_store.renew(queue, later, LEASE, branch=BRANCH_A)
        found = merge_store.recover(queue, later, LEASE, FakeProbe())
        self.assertEqual([(item.branch, item.event) for item in found], [(BRANCH_B, "dropped-dormant")])
        self.assertEqual(found[0].note, "lost its place in the merge queue: it did not poll for the turn for 3 minutes")
        self.assertEqual([entry["branch"] for entry in queue["entries"]], [BRANCH_A])

    def test_a_polling_waiter_stays(self) -> None:
        queue = queue_with(BRANCH_A, BRANCH_B)
        queue["entries"][1]["seen"] = merge_store.stamp(NOW + timedelta(minutes=2))
        self.assertEqual(merge_store.recover(queue, NOW + timedelta(minutes=3), LEASE, FakeProbe()), [])

    def test_a_waiter_whose_window_is_gone_is_not_dropped_for_it(self) -> None:
        queue = queue_with(BRANCH_A, BRANCH_B)
        self.assertEqual(merge_store.recover(queue, NOW, LEASE, FakeProbe(windows={WINDOW_B: False})), [])
        self.assertEqual(len(queue["entries"]), 2)

    def test_a_crashed_land_whose_branch_is_on_the_target_counts_as_landed(self) -> None:
        queue = queue_with(BRANCH_A, BRANCH_B)
        queue["entries"][0]["phase"] = "landing"
        found = merge_store.recover(queue, NOW, LEASE, FakeProbe(landed=True))
        self.assertEqual([(item.branch, item.event, item.note) for item in found], [(BRANCH_A, "landed", None)])
        self.assertEqual(merge_store.holder(queue)["branch"], BRANCH_B)
        self.assertEqual(queue["events"][-2]["event"], "landed")

    def test_a_crashed_land_whose_branch_is_not_on_the_target_is_dropped_as_failed(self) -> None:
        queue = queue_with(BRANCH_A, BRANCH_B)
        queue["entries"][0]["phase"] = "landing"
        found = merge_store.recover(queue, NOW, LEASE, FakeProbe(landed=False))
        self.assertEqual(found[0].event, "failed")
        self.assertEqual(found[0].note, found[0].reason)
        self.assertIn("the land did not finish", found[0].reason)

    def test_stale_map_reports_what_recovery_would_drop_and_changes_nothing(self) -> None:
        queue = queue_with(BRANCH_A, BRANCH_B)
        later = NOW + LEASE + timedelta(minutes=1)
        before = copy.deepcopy(queue)
        stale = merge_store.stale_map(queue, later, LEASE, FakeProbe())
        self.assertEqual(stale, {BRANCH_A: True, BRANCH_B: True})
        self.assertEqual(queue, before)
        landing = queue_with(BRANCH_A)
        landing["entries"][0]["phase"] = "landing"
        self.assertEqual(merge_store.stale_map(landing, NOW, LEASE, FakeProbe()), {BRANCH_A: True})


class FileTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Path(directory.name) / "store"
        self.path = merge_store.queue_path(self.store, REPO, "main")

    def test_a_missing_file_loads_as_none_and_save_writes_it(self) -> None:
        self.assertIsNone(merge_store.load(self.path))
        queue = queue_with(BRANCH_A)
        merge_store.save(self.store, self.path, queue)
        self.assertEqual(merge_store.load(self.path), queue)

    def test_a_queue_that_is_not_a_schema_two_queue_is_refused(self) -> None:
        self.path.parent.mkdir(parents=True)
        cases = {
            "not json": "{",
            "wrong schema": json.dumps({"schema": 3, "repo": REPO, "target": "main", "entries": [], "events": []}),
            "two turns": json.dumps({
                "schema": 2, "repo": REPO, "target": "main", "lock": None, "events": [],
                "entries": [
                    {**_entry(BRANCH_A), "state": "turn"}, {**_entry(BRANCH_B), "state": "turn"},
                ],
            }),
            "turn behind a waiter": json.dumps({
                "schema": 2, "repo": REPO, "target": "main", "lock": None, "events": [],
                "entries": [_entry(BRANCH_A), {**_entry(BRANCH_B), "state": "turn"}],
            }),
            "bad state": json.dumps({
                "schema": 2, "repo": REPO, "target": "main", "lock": None, "events": [],
                "entries": [{**_entry(BRANCH_A), "state": "running"}],
            }),
            "bad window": json.dumps({
                "schema": 2, "repo": REPO, "target": "main", "lock": None, "events": [],
                "entries": [{**_entry(BRANCH_A), "window": 12}],
            }),
        }
        for name, text in cases.items():
            with self.subTest(name):
                self.path.write_text(text, encoding="utf-8")
                with self.assertRaises(MergeError):
                    merge_store.load(self.path)

    def test_an_empty_schema_one_queue_loads_as_none(self) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_text(
            json.dumps({"schema": 1, "repo": REPO, "target": "main", "lock": None, "entries": [], "events": []}),
            encoding="utf-8",
        )
        self.assertIsNone(merge_store.load(self.path))

    def test_a_schema_one_queue_with_entries_is_refused_with_the_delete_advice(self) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_text(
            json.dumps({
                "schema": 1, "repo": REPO, "target": "main", "lock": None, "events": [],
                "entries": [{"task": "t20261120-143000-aaaa", "branch": BRANCH_A, "state": "turn"}],
            }),
            encoding="utf-8",
        )
        with self.assertRaisesRegex(
            MergeError, r"older bkf \(schema 1\): delete it once the sessions in it are finished",
        ):
            merge_store.load(self.path)

    def test_holding_queues_finds_a_branch_in_every_queue_of_its_own_repository_only(self) -> None:
        queue = queue_with(BRANCH_A)
        merge_store.save(self.store, self.path, queue)
        develop = merge_store.new_queue(REPO, "develop")
        merge_store.add(develop, BRANCH_A, "/wt/aaaa", WINDOW_A, NOW)
        merge_store.save(self.store, merge_store.queue_path(self.store, REPO, "develop"), develop)
        found = merge_store.holding_queues(self.store, REPO, BRANCH_A)
        self.assertEqual(sorted(found, key=lambda each: each["target"]), [develop, queue])
        self.assertEqual(merge_store.holding_queues(self.store, REPO, BRANCH_B), [])
        self.assertEqual(merge_store.holding_queues(self.store, OTHER_REPO, BRANCH_A), [])

    def test_migrate_moves_an_older_per_repository_queue_to_the_path_of_its_target(self) -> None:
        legacy = self.store / ".merge" / merge_store.repo_key(REPO) / "queue.json"
        queue = merge_store.new_queue(REPO, "develop")
        merge_store.add(queue, BRANCH_A, "/wt/aaaa", WINDOW_A, NOW)
        merge_store.promote(queue, NOW, LEASE)
        merge_store.save(self.store, legacy, queue)
        self.assertEqual(merge_store.queue_paths(self.store), [legacy])
        self.assertEqual(merge_store.queue_paths(self.store, REPO), [legacy])
        self.assertEqual(merge_store.holding_queues(self.store, REPO, BRANCH_A), [queue])

        merge_store.migrate(self.store, REPO)
        merge_store.migrate(self.store, REPO)

        moved = merge_store.queue_path(self.store, REPO, "develop")
        self.assertFalse(legacy.exists())
        self.assertEqual(merge_store.load(moved), queue)
        self.assertEqual(merge_store.queue_paths(self.store, REPO), [moved])

    def test_migrate_refuses_when_the_target_already_has_a_queue(self) -> None:
        legacy = self.store / ".merge" / merge_store.repo_key(REPO) / "queue.json"
        merge_store.save(self.store, legacy, queue_with(BRANCH_A))
        merge_store.save(self.store, self.path, queue_with(BRANCH_B))
        with self.assertRaisesRegex(MergeError, "two merge queues of /example/repo land on main"):
            merge_store.migrate(self.store, REPO)
        self.assertTrue(legacy.exists())

    def test_touch_from_hook_renews_only_the_holder_and_at_most_once_a_minute(self) -> None:
        queue = queue_with(BRANCH_A, BRANCH_B)
        old_lease = merge_store.stamp(NOW + LEASE - timedelta(minutes=5))
        queue["entries"][0]["lease_until"] = old_lease
        merge_store.save(self.store, self.path, queue)
        merge_store.touch_from_hook(self.store, WINDOW_A, {})
        renewed = merge_store.load(self.path)["entries"][0]["lease_until"]
        self.assertNotEqual(renewed, old_lease)
        merge_store.touch_from_hook(self.store, WINDOW_A, {})
        self.assertEqual(merge_store.load(self.path)["entries"][0]["lease_until"], renewed)

    def test_touch_from_hook_ignores_a_waiter_window_and_unknown_windows(self) -> None:
        queue = queue_with(BRANCH_A, BRANCH_B)
        old_lease = merge_store.stamp(NOW + LEASE - timedelta(minutes=5))
        queue["entries"][0]["lease_until"] = old_lease
        merge_store.save(self.store, self.path, queue)
        merge_store.touch_from_hook(self.store, WINDOW_B, {})
        merge_store.touch_from_hook(self.store, "@99", {})
        merge_store.touch_from_hook(self.store, None, {})
        self.assertEqual(merge_store.load(self.path)["entries"][0]["lease_until"], old_lease)

    def test_touch_from_hook_finds_the_holder_in_any_queue_under_the_store(self) -> None:
        other_path = merge_store.queue_path(self.store, OTHER_REPO, "main")
        queue = merge_store.new_queue(OTHER_REPO, "main")
        merge_store.add(queue, BRANCH_C, "/wt/cccc", WINDOW_C, NOW)
        merge_store.promote(queue, NOW, LEASE)
        old_lease = merge_store.stamp(NOW + LEASE - timedelta(minutes=5))
        queue["entries"][0]["lease_until"] = old_lease
        merge_store.save(self.store, other_path, queue)
        merge_store.touch_from_hook(self.store, WINDOW_C, {})
        self.assertNotEqual(merge_store.load(other_path)["entries"][0]["lease_until"], old_lease)


def _entry(branch: str) -> dict:
    return {
        "branch": branch, "window": WINDOWS.get(branch, "@9"), "worktree": "/wt",
        "entered": merge_store.stamp(NOW), "seen": merge_store.stamp(NOW), "state": "waiting",
        "turn_since": None, "lease_until": None, "phase": None, "verified": None,
    }


if __name__ == "__main__":
    unittest.main()
