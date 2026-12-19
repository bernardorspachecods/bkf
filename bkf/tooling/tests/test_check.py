from __future__ import annotations

import concurrent.futures
import contextlib
import copy
import fcntl
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from typing import Callable
from unittest.mock import patch

import bkf_check
import bkf_store
import check_broker
import prepare_record
import security_tools
import check_plan
import check_store
from unit_checkout import prepare_tree
from unit_errors import RunError

GIT_IDENTITY = ["-c", "user.email=check@example.invalid", "-c", "user.name=test", "-c", "commit.gpgsign=false"]

RAN_RELATIVE_TO_ANY_CHECKOUT = Path("../ran")


def shell_wait_or_fail(condition: str) -> str:
    return f"for i in $(seq 1000); do {condition} && break; sleep 0.01; done; {condition}"


def shell_wait_for_file(path: Path) -> str:
    return shell_wait_or_fail(f"[ -e '{path}' ]")


class CheckFixture(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.repo = self.root / "repo"
        self.ran = self.root / "ran"
        self.version = self.root / "version"
        self.version.write_text("1\n")
        environ = patch.dict(os.environ, {"BKF_STATE_DIR": str(self.root / "state"),
                                          "XDG_CONFIG_HOME": str(self.root / "config"), "BKF_BROKER": ""})
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("BKF_DELEGATED", None)
        os.environ.pop("BKF_UNIT_SANDBOX", None)
        own = patch.object(bkf_check, "own_steps", lambda *_: ())
        own.start()
        self.addCleanup(own.stop)
        tools = self.root / "state" / "tools"
        tools.mkdir(parents=True)
        for name in security_tools.TOOLS:
            installed = Path(bkf_store.store_dir({**os.environ, "BKF_STATE_DIR": ""})) / "tools" / f"{name}-{security_tools.TOOLS[name].version}"
            if installed.is_file():
                (tools / installed.name).symlink_to(installed)
        self.make_repository()

    def make_repository(self) -> None:
        self.repo.mkdir()
        self.git(self.repo, "init", "-q", "-b", "main")
        self.steps = {
            "app": self.step("app", ["app", "shared"]),
            "backend": {**self.step("backend", ["backend"]), "slow": True},
            "style": {**self.step("style", ["app", "backend"]), "commit": True},
        }
        self.section = {"version": 1, "ignore": ["docs", "*.md"], "steps": self.steps}
        for folder in ("app", "shared", "backend", "docs"):
            self.write(self.repo, f"{folder}/file.txt", "one")
        self.declare(self.repo)
        self.commit(self.repo)
        self.work = self.worktree("work")

    def step(self, name: str, inputs: list[str], after: str = "") -> dict[str, object]:
        return {"run": f"echo {name} >> '{self.ran}'{after}", "inputs": inputs}

    def write(self, checkout: Path, name: str, text: str) -> None:
        path = checkout / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")

    def declare(self, checkout: Path) -> None:
        self.write(checkout, "bkf.json", json.dumps({"check": self.section}))

    def git(self, checkout: Path, *arguments: str) -> str:
        return subprocess.run(
            ["git", "-C", str(checkout), *GIT_IDENTITY, *arguments], capture_output=True, text=True, check=True,
        ).stdout.strip()

    def commit(self, checkout: Path) -> None:
        self.git(checkout, "add", "-A")
        self.git(checkout, "commit", "-q", "-m", "change")

    def worktree(self, name: str) -> Path:
        path = self.root / name
        self.git(self.repo, "worktree", "add", "-q", "-b", f"task/{name}", str(path), "main")
        return path

    def until(self, happened: Callable[[], object]) -> None:
        deadline = time.monotonic() + 20
        while not happened():
            if time.monotonic() > deadline:
                self.fail("the event this test waits for did not happen in 20 seconds")
            time.sleep(0.01)

    def term_resistant_step(self) -> str:
        return (f"trap \"touch '{self.root}/termed'\" TERM; echo $$ > '{self.root}/pid'; "
                "for i in $(seq 600); do sleep 0.05; done")

    def term_resistant_pid(self) -> str:
        path = self.root / "pid"
        return path.read_text().strip() if path.exists() else ""

    def clock_jumping_once(self) -> Callable[[], None]:
        ahead = [0.0]
        fake = patch.object(bkf_check, "time", types.SimpleNamespace(
            monotonic=lambda: time.monotonic() + ahead[0], sleep=time.sleep, time=time.time, strftime=time.strftime))
        fake.start()
        self.addCleanup(fake.stop)
        return lambda: ahead.__setitem__(0, 2.0)

    def on_refusal(self, method: str, then: Callable[[], object]) -> None:
        real = getattr(check_store.Store, method)

        def take(store: check_store.Store, *arguments: object) -> object:
            taken = real(store, *arguments)
            if taken is None:
                then()
            return taken

        refusal = patch.object(check_store.Store, method, take)
        refusal.start()
        self.addCleanup(refusal.stop)

    def shell_wait_for_fresh_refusal(self, method: str) -> str:
        refused = self.root / "refused"
        self.on_refusal(method, refused.touch)
        return f"rm -f '{refused}'; {shell_wait_for_file(refused)}"

    def check(self, *arguments: str, checkout: Path | None = None) -> tuple[int, list[str], str]:
        self.ran.unlink(missing_ok=True)
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = bkf_check.main(list(arguments), checkout or self.work)
        ran = sorted(self.ran.read_text().split()) if self.ran.exists() else []
        return code, ran, output.getvalue()


class CopiedRepositoryFixture(CheckFixture):

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        template = cls()
        template.root = Path(directory.name).resolve()
        template.repo = template.root / "repo"
        template.ran = RAN_RELATIVE_TO_ANY_CHECKOUT
        CheckFixture.make_repository(template)
        cls.template = template

    def make_repository(self) -> None:
        for name in ("repo", "work"):
            shutil.copytree(self.template.root / name, self.root / name, symlinks=True)
        self.work = self.root / "work"
        self.relink_absolute_worktree_paths()
        self.section = copy.deepcopy(self.template.section)
        self.steps = self.section["steps"]

    def relink_absolute_worktree_paths(self) -> None:
        (self.work / ".git").write_text(f"gitdir: {self.repo}/.git/worktrees/work\n", encoding="utf-8")
        (self.repo / ".git" / "worktrees" / "work" / "gitdir").write_text(f"{self.work}/.git\n", encoding="utf-8")


class UnitSandboxTests(CheckFixture):
    def test_inside_a_unit_sandbox_it_refuses_and_runs_nothing(self) -> None:
        os.environ["BKF_UNIT_SANDBOX"] = "1"
        for arguments in ((), ("--fast",), ("--times",), ("--list",)):
            with self.subTest(arguments=arguments), \
                    patch.object(bkf_check.merge_git, "toplevel", side_effect=AssertionError("read the repository")), \
                    contextlib.redirect_stderr(io.StringIO()) as error:
                self.assertEqual(bkf_check.main(list(arguments), self.work), 2)
                self.assertIn("`.plan-porteiro/ponte gate`", error.getvalue())


class SelectionTests(CheckFixture):
    def test_a_branch_equal_to_the_target_runs_nothing(self) -> None:
        self.assertEqual(self.check()[:2], (0, []))

    def test_only_the_steps_that_read_the_change_run(self) -> None:
        self.write(self.work, "shared/file.txt", "two")
        self.assertEqual(self.check()[:2], (0, ["app"]))

    def test_a_committed_change_counts_like_an_uncommitted_one(self) -> None:
        self.write(self.work, "backend/file.txt", "two")
        self.commit(self.work)
        self.assertEqual(self.check()[:2], (0, ["backend", "style"]))

    def test_a_new_untracked_file_counts(self) -> None:
        self.write(self.work, "shared/new.txt", "new")
        self.assertEqual(self.check()[:2], (0, ["app"]))

    def test_a_deleted_file_counts(self) -> None:
        self.write(self.repo, "shared/other.txt", "other")
        self.commit(self.repo)
        self.git(self.work, "merge", "-q", "main")
        (self.work / "shared/other.txt").unlink()
        self.assertEqual(self.check()[:2], (0, ["app"]))

    def test_documents_run_nothing(self) -> None:
        self.write(self.work, "docs/file.txt", "two")
        self.write(self.work, "README.md", "two")
        self.assertEqual(self.check()[:2], (0, []))

    def test_a_file_no_step_declares_runs_everything_and_is_named(self) -> None:
        self.write(self.work, "tools/build.sh", "new")
        code, ran, output = self.check()
        self.assertEqual((code, ran), (0, ["app", "backend", "style"]))
        self.assertIn("tools/build.sh", output)
        self.assertEqual(self.check()[:2], (0, []))
        self.write(self.work, "tools/build.sh", "newer")
        self.assertEqual(self.check()[1], ["app", "backend", "style"])

    def test_a_step_that_reads_the_whole_repository_does_not_declare_a_file(self) -> None:
        self.steps["whole"] = self.step("whole", ["."])
        self.declare(self.repo)
        self.commit(self.repo)
        self.git(self.work, "merge", "-q", "main")
        self.write(self.work, "tools/build.sh", "new")
        self.assertEqual(self.check()[1], ["app", "backend", "style", "whole"])
        self.write(self.work, "README.md", "doc")
        (self.work / "tools/build.sh").unlink()
        self.assertEqual(self.check()[1], ["whole"])

    def test_changes_of_other_sessions_merged_from_the_target_do_not_run(self) -> None:
        self.write(self.work, "shared/file.txt", "mine")
        self.commit(self.work)
        self.write(self.repo, "backend/file.txt", "theirs")
        self.commit(self.repo)
        self.git(self.work, "merge", "-q", "main")
        self.assertEqual(self.check()[:2], (0, ["app"]))

    def test_a_target_that_moved_ahead_does_not_run_steps_the_branch_left_alone(self) -> None:
        self.write(self.repo, "backend/file.txt", "theirs")
        self.commit(self.repo)
        self.write(self.work, "shared/file.txt", "mine")
        self.assertEqual(self.check()[:2], (0, ["app"]))

    def test_two_changes_that_meet_in_one_step_run_it_again_after_the_merge(self) -> None:
        self.write(self.work, "shared/file.txt", "mine")
        self.commit(self.work)
        self.assertEqual(self.check()[1], ["app"])
        self.write(self.repo, "app/file.txt", "theirs")
        self.commit(self.repo)
        self.git(self.work, "merge", "-q", "main")
        self.assertEqual(self.check()[1], ["app"])

    def test_commits_made_on_the_target_itself_are_not_trusted(self) -> None:
        self.write(self.repo, "backend/file.txt", "two")
        self.commit(self.repo)
        self.assertIn("backend", self.check(checkout=self.repo)[1])

    def test_a_changed_command_runs_its_step(self) -> None:
        self.steps["app"]["run"] += "; true"
        self.declare(self.work)
        self.section["ignore"].append("bkf.json")
        self.declare(self.work)
        self.assertEqual(self.check()[:2], (0, ["app"]))


class MemoryTests(CheckFixture):
    def setUp(self) -> None:
        super().setUp()
        self.write(self.work, "shared/file.txt", "two")

    def test_what_passed_does_not_run_again_on_the_same_content(self) -> None:
        self.assertEqual(self.check()[1], ["app"])
        self.assertEqual(self.check()[:2], (0, []))
        self.commit(self.work)
        self.assertEqual(self.check()[:2], (0, []))

    def test_another_worktree_with_the_same_content_does_not_run_it(self) -> None:
        self.check()
        other = self.worktree("other")
        self.write(other, "shared/file.txt", "two")
        self.assertEqual(self.check(checkout=other)[:2], (0, []))

    def test_a_failure_is_shown_and_runs_again(self) -> None:
        self.steps["app"] = self.step("app", ["app", "shared"], "; echo the reason; exit 3")
        self.declare(self.work)
        for _ in range(2):
            code, ran, output = self.check("app")
            self.assertEqual((code, ran), (1, ["app"]))
            self.assertIn("the reason", output)
            self.assertIn("exit 3", output)

    def test_a_pass_expires(self) -> None:
        self.check()
        later = time.time() + check_store.PROOF_LIFETIME_SECONDS + 1
        with patch("check_store.time.time", return_value=later):
            self.assertEqual(self.check()[1], ["app"])

    def test_an_edit_while_a_step_runs_voids_its_pass(self) -> None:
        self.steps["app"] = self.step("app", ["app", "shared"], "; echo three > shared/file.txt")
        self.declare(self.repo)
        self.commit(self.repo)
        self.git(self.work, "merge", "-q", "main")
        code, ran, output = self.check()
        self.assertEqual((code, ran), (1, ["app"]))
        self.assertIn("changed while it ran", output)
        self.assertIn("shared/file.txt", output)
        self.write(self.work, "shared/file.txt", "two")
        self.assertEqual(self.check()[1], ["app"])

    def test_a_new_tool_version_voids_the_memory(self) -> None:
        self.section["tools"] = [f"cat '{self.version}'"]
        self.declare(self.repo)
        self.commit(self.repo)
        self.git(self.work, "merge", "-q", "main")
        self.check()
        self.assertEqual(self.check()[1], [])
        self.version.write_text("2\n")
        self.assertEqual(self.check()[1], ["app"])

    def test_a_state_folder_that_cannot_be_written_only_loses_the_memory(self) -> None:
        blocked = self.root / "blocked"
        blocked.write_text("a file, not a folder")
        with patch.dict(os.environ, {"BKF_STATE_DIR": str(blocked)}):
            code, ran, output = self.check()
        self.assertEqual((code, ran), (0, ["app"]))
        self.assertIn("not remembered", output)


class FalseGreenTests(CheckFixture):
    def land(self, checkout: Path, name: str, text: str) -> None:
        self.write(checkout, name, text)
        self.commit(checkout)

    def test_an_undeclared_file_that_arrives_from_the_target_voids_the_memory(self) -> None:
        self.write(self.work, "app/file.txt", "two")
        self.commit(self.work)
        self.assertEqual(self.check()[0], 0)
        self.land(self.repo, "deps.lock", "new")
        self.git(self.work, "merge", "-q", "main")
        self.assertIn("app", self.check()[1])

    def test_an_undeclared_file_edited_while_a_step_runs_voids_its_pass(self) -> None:
        self.steps["app"] = self.step("app", ["app", "shared"], "; echo broken > undeclared.txt")
        self.declare(self.repo)
        self.land(self.repo, "undeclared.txt", "good")
        self.git(self.work, "merge", "-q", "main")
        self.write(self.work, "app/file.txt", "two")
        code, _, output = self.check()
        self.assertEqual(code, 1)
        self.assertIn("undeclared.txt", output)

    def test_an_undeclared_file_counts_by_mode_and_by_being_there(self) -> None:
        self.write(self.work, "tool.sh", "exit 0")
        (self.work / "flag").touch()
        self.check()
        self.assertEqual(self.check()[1], [])
        (self.work / "tool.sh").chmod(0o755)
        self.assertEqual(self.check()[1], ["app", "backend", "style"])
        (self.work / "flag").unlink()
        self.assertEqual(self.check()[1], ["app", "backend", "style"])

    def test_a_part_of_what_the_target_changed_is_not_unchanged(self) -> None:
        self.write(self.repo, "conf", "new")
        self.land(self.repo, "app/file.txt", "new")
        self.git(self.work, "checkout", "main", "--", "app")
        self.assertIn("app", self.check()[1])

    def test_a_later_failure_voids_an_earlier_pass(self) -> None:
        outside = self.root / "outside"
        outside.touch()
        self.steps["app"] = self.step("app", ["app", "shared"], f"; [ -e '{outside}' ]")
        self.declare(self.repo)
        self.commit(self.repo)
        self.git(self.work, "merge", "-q", "main")
        self.write(self.work, "app/file.txt", "two")
        self.assertEqual(self.check()[0], 0)
        outside.unlink()
        self.assertEqual(self.check("--all")[0], 1)
        self.assertEqual(self.check()[:2], (1, ["app"]))

    def test_a_submodule_is_refused(self) -> None:
        head = self.git(self.work, "rev-parse", "HEAD")
        self.git(self.work, "update-index", "--add", "--cacheinfo", f"160000,{head},vendor/lib")
        self.git(self.work, "commit", "-q", "-m", "submodule")
        (self.work / "vendor/lib").mkdir(parents=True)
        code, _, output = self.check()
        self.assertEqual(code, 2)
        self.assertIn("vendor/lib", output)

    def test_a_step_that_passed_is_remembered_when_the_run_is_interrupted(self) -> None:
        self.steps["long"] = {"run": f"trap '' TERM; echo $$ > '{self.root}/pid'; sleep 30", "inputs": ["app"]}
        self.declare(self.work)
        self.write(self.work, "app/file.txt", "two")
        process = subprocess.Popen(
            [sys.executable, str(Path(bkf_check.__file__).with_name("bkf_cli.py")), "check"], cwd=self.work,
            stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": str(Path(bkf_check.__file__).parent)},
        )
        self.addCleanup(process.stdout.close)
        for line in process.stdout:
            if line.startswith("ok") and "app" in line:
                break
        while not (self.root / "pid").exists():
            time.sleep(0.05)
        process.terminate()
        time.sleep(0.3)
        process.terminate()
        process.wait(20)
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.root / "pid").read_text()), 0)
        self.assertIn("passed     app", self.check("--list")[2])


class ModeTests(CheckFixture):
    def setUp(self) -> None:
        super().setUp()
        self.write(self.work, "backend/file.txt", "two")

    def test_fast_leaves_slow_steps_to_the_final_check(self) -> None:
        code, ran, output = self.check("--fast")
        self.assertEqual((code, ran), (0, ["style"]))
        self.assertIn("left out   backend", output)
        code, ran, output = self.check()
        self.assertEqual((code, ran), (0, ["backend"]))
        self.assertIn("passed     style: on this content", output)

    def test_commit_runs_only_the_steps_marked_for_it(self) -> None:
        self.assertEqual(self.check("--commit")[:2], (0, ["style"]))

    def test_all_runs_every_step_whatever_passed(self) -> None:
        self.check()
        self.assertEqual(self.check("--all")[:2], (0, ["app", "backend", "style"]))

    def test_a_named_step_that_passed_on_this_content_does_not_run(self) -> None:
        self.check()
        code, ran, output = self.check("backend")
        self.assertEqual((code, ran), (0, []))
        self.assertIn("passed     backend: on this content", output)

    def test_a_named_step_unchanged_since_the_base_does_not_run(self) -> None:
        code, ran, output = self.check("app")
        self.assertEqual((code, ran), (0, []))
        self.assertIn("unchanged  app: same as main", output)

    def test_again_runs_the_named_steps_that_passed_or_are_unchanged(self) -> None:
        self.check()
        self.assertEqual(self.check("--again", "backend", "app")[:2], (0, ["app", "backend"]))

    def test_again_without_a_step_is_refused(self) -> None:
        code, ran, output = self.check("--again")
        self.assertEqual((code, ran), (2, []))
        self.assertIn("--again", output)
        self.assertIn("name the steps", output)

    def test_list_runs_nothing(self) -> None:
        code, ran, output = self.check("--list")
        self.assertEqual((code, ran), (0, []))
        self.assertIn("would run  backend", output)
        self.assertEqual(self.check()[1], ["backend", "style"])

    def test_times_shows_what_each_step_took(self) -> None:
        self.check()
        code, _, output = self.check("--times")
        self.assertEqual(code, 0)
        self.assertRegex(output, r"backend +1 ")

    def test_a_missing_program_is_reported_and_is_not_a_pass(self) -> None:
        self.steps["backend"]["requires"] = "no-such-program"
        self.declare(self.work)
        code, ran, output = self.check("--all")
        self.assertEqual((code, ran), (0, ["app", "style"]))
        self.assertIn("SKIPPED    backend", output)
        self.assertIn("SKIPPED    backend", self.check()[2])

    def test_the_log_of_a_recent_run_survives_many_others(self) -> None:
        store = check_store.Store("repo")
        first = store.new_run()
        old = store.runs / "20000101-000000-old"
        old.mkdir()
        os.utime(old, (0, 0))
        for _ in range(check_store.KEPT_RUNS + 5):
            store.new_run()
        self.assertTrue(first.exists())
        self.assertFalse(old.exists())

    def test_a_step_past_its_time_limit_fails(self) -> None:
        self.steps["backend"] = {"run": "sleep 30", "inputs": ["backend"], "timeout": 0.3}
        self.declare(self.work)
        started = time.monotonic()
        code, _, output = self.check("backend")
        self.assertEqual(code, 1)
        self.assertIn("timed out", output)
        self.assertLess(time.monotonic() - started, 10)

    def test_steps_run_at_the_same_time(self) -> None:
        for name in ("backend", "style"):
            other = "style" if name == "backend" else "backend"
            meet = f"touch '{self.root}/{name}'; for i in $(seq 100); do [ -e '{self.root}/{other}' ] && exit 0; sleep 0.1; done; exit 1"
            self.steps[name] = {"run": meet, "inputs": ["backend"]}
        self.declare(self.work)
        self.assertEqual(self.check("backend", "style")[0], 0)


class WeightTests(CheckFixture):
    def setUp(self) -> None:
        super().setUp()
        cores = patch.object(os, "cpu_count", return_value=4)
        cores.start()
        self.addCleanup(cores.stop)
        self.order = self.root / "order"
        self.store = check_store.Store(bkf_store.repo_identity(self.work))

    def weigh(self, name: str, body: str = "true", **keys: object) -> None:
        self.steps[name] = {"run": f"echo {name} >> '{self.order}'; {body}", "inputs": ["app"], **keys}

    def started(self) -> list[str]:
        return self.order.read_text().split() if self.order.exists() else []

    def recorded(self, name: str) -> dict[str, object]:
        return [entry for entry in self.store.past() if entry.get("step") == name][-1]

    def test_steps_with_the_same_lock_never_overlap(self) -> None:
        refused = self.shell_wait_for_fresh_refusal("take_lock")
        nobody_queued_behind = "true"
        for name, held in (("a", refused), ("b", refused), ("c", nobody_queued_behind)):
            self.weigh(name, f"mkdir '{self.root}/in' || exit 1; {held} || exit 1; rmdir '{self.root}/in'", lock="db")
        self.declare(self.work)
        self.assertEqual(self.check("a", "b", "c")[0], 0)

    def test_a_lock_is_held_across_two_checks_of_the_same_checkout(self) -> None:
        logs = [self.root / "first.log", self.root / "second.log"]
        other_waits = shell_wait_or_fail(f"grep -qs 'a waits for the lock db' '{logs[0]}' '{logs[1]}'")
        self.weigh("a", f"mkdir '{self.root}/in' || exit 1; {other_waits} || exit 1; rmdir '{self.root}/in'", lock="db")
        self.declare(self.work)
        command = [sys.executable, str(Path(bkf_check.__file__).with_name("bkf_cli.py")), "check", "--again", "a"]
        environ = {**os.environ, "PYTHONPATH": str(Path(bkf_check.__file__).parent)}
        checks = []
        for log in logs:
            with open(log, "wb") as output:
                checks.append(subprocess.Popen(command, cwd=self.work, env=environ, stdout=output))
        self.assertEqual([check.wait(60) for check in checks], [0, 0])

    def test_a_busy_lock_does_not_block_a_later_step_without_one(self) -> None:
        self.weigh("a", shell_wait_or_fail(f"grep -qx c '{self.order}'"), lock="db", slow=True)
        self.weigh("b", lock="db", slow=True)
        self.weigh("c")
        self.declare(self.work)
        code, _, output = self.check("a", "b", "c")
        self.assertEqual(code, 0)
        self.assertEqual(self.started(), ["a", "c", "b"])
        self.assertIn("b waits for the lock db", output)

    def test_a_step_that_needs_more_cores_than_are_free_waits_and_keeps_its_place(self) -> None:
        move_clock = self.clock_jumping_once()
        self.on_refusal("take_cores", move_clock)
        self.weigh("a", self.shell_wait_for_fresh_refusal("take_cores"), cores=[3, 3], slow=True)
        self.weigh("b", cores=[3, 3], slow=True)
        self.weigh("c")
        self.declare(self.work)
        code, _, output = self.check("a", "b", "c")
        self.assertEqual(code, 0)
        self.assertEqual(self.started(), ["a", "b", "c"])
        self.assertIn("b waits for 3 cores", output)
        self.assertGreater(self.recorded("b")["waited"], 0.5)
        self.assertRegex(output, r"ok +b \(\d+s, waited [1-9]\d*s, 3 cores\)")
        self.assertEqual((self.recorded("a")["waited"], self.recorded("a")["cores"]), (0, 3))

    def test_a_step_takes_as_many_cores_as_are_free_up_to_its_maximum(self) -> None:
        for name, cores in (("a", [2, 6]), ("b", [1, 3])):
            self.weigh(name, f"echo $BKF_CORES > '{self.root}/{name}.cores'", cores=cores, slow=name == "a")
        self.declare(self.work)
        self.assertEqual(self.check("a")[0], 0)
        self.assertEqual((self.root / "a.cores").read_text().strip(), "4")
        self.assertEqual(self.check("b")[0], 0)
        self.assertEqual((self.root / "b.cores").read_text().strip(), "3")

    def test_a_state_folder_that_cannot_be_written_gives_each_step_exactly_its_minimum(self) -> None:
        (self.root / "file").write_text("x")
        self.weigh("a", f"echo $BKF_CORES > '{self.root}/a.cores'", cores=[2, 6])
        self.declare(self.work)
        with patch.dict(os.environ, {"BKF_STATE_DIR": str(self.root / "file" / "state")}):
            code, _, output = self.check("a")
        self.assertEqual(code, 0)
        self.assertIn("cannot be written", output)
        self.assertEqual((self.root / "a.cores").read_text().strip(), "2")

    def test_the_timeout_counts_from_the_start_of_the_process(self) -> None:
        self.on_refusal("take_lock", self.clock_jumping_once())
        self.weigh("a", lock="db", slow=True)
        self.weigh("b", lock="db", timeout=0.8)
        self.declare(self.work)
        code, _, output = self.check("a", "b")
        self.assertEqual(code, 0, output)
        self.assertGreater(self.recorded("b")["waited"], 0.8)

    def test_history_keeps_what_a_step_waited_and_took(self) -> None:
        self.weigh("a", cores=[2, 2])
        self.declare(self.work)
        self.check("a")
        entry = self.recorded("a")
        self.assertEqual((entry["cores"], entry["waited"]), (2, 0))
        self.assertRegex(self.check("--times")[2], r"a +1 +\d+s +\d+s +\d+ min +0s +2")

    def test_everything_is_freed_when_a_step_times_out_or_fails(self) -> None:
        self.weigh("a", "sleep 30", cores=[2, 2], lock="db", timeout=0.3, slow=True)
        self.weigh("b", "exit 1", cores=[2, 2], lock="db", slow=True)
        self.weigh("c", cores=[4, 4], lock="db")
        self.declare(self.work)
        code, ran, output = self.check("a", "b", "c")
        self.assertEqual(code, 1)
        self.assertEqual(self.started(), ["a", "b", "c"])
        self.assertRegex(output, r"ok +c ")
        self.assertIsNotNone(self.store.take_lock(self.work, "db"))
        self.assertEqual(len(self.store.take_cores(4, 4) or []), 4)

    def test_everything_is_freed_when_the_run_is_interrupted(self) -> None:
        self.weigh("a", self.term_resistant_step(), cores=[4, 4], lock="db")
        self.declare(self.work)
        process = subprocess.Popen(
            [sys.executable, str(Path(bkf_check.__file__).with_name("bkf_cli.py")), "check", "a"], cwd=self.work,
            stdout=subprocess.PIPE, text=True,
            env={**os.environ, "PYTHONPATH": str(Path(bkf_check.__file__).parent)},
        )
        self.addCleanup(process.stdout.close)
        self.until(self.term_resistant_pid)
        self.assertIsNone(self.store.take_lock(self.work, "db"))
        process.terminate()
        self.until((self.root / "termed").exists)
        process.terminate()
        process.wait(20)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(self.term_resistant_pid()), 0)
        self.assertIsNotNone(self.store.take_lock(self.work, "db"))
        self.assertEqual(len(self.store.take_cores(4, 4) or []), 4)

    def test_slots_are_counted_and_taken_under_the_machine_mutex(self) -> None:
        self.store.slots.mkdir(parents=True, exist_ok=True)
        mutex = os.open(self.store.slots / "mutex", os.O_RDWR | os.O_CREAT)
        self.addCleanup(lambda: os.close(mutex) if mutex >= 0 else None)
        fcntl.flock(mutex, fcntl.LOCK_EX)
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            taking = pool.submit(self.store.take_cores, 1, 1)
            time.sleep(0.3)
            self.assertFalse(taking.done())
            fcntl.flock(mutex, fcntl.LOCK_UN)
            self.assertEqual(len(taking.result(10)), 1)

    def test_competing_takers_neither_deadlock_nor_starve_nor_oversubscribe(self) -> None:
        held = 0
        most = 0
        guard = threading.Lock()

        def work(wants: tuple[int, int]) -> None:
            nonlocal held, most
            store = check_store.Store(bkf_store.repo_identity(self.work))
            for _ in range(15):
                slots = None
                while slots is None:
                    slots = store.take_cores(*wants)
                    time.sleep(0.001)
                with guard:
                    held += len(slots)
                    most = max(most, held)
                time.sleep(0.003)
                with guard:
                    held -= len(slots)
                store.free_slots(slots)

        wants = [(3, 4), (3, 3), (2, 4), (4, 4), (1, 2), (3, 3)]
        with concurrent.futures.ThreadPoolExecutor(len(wants)) as pool:
            for future in [pool.submit(work, want) for want in wants]:
                future.result(60)
        self.assertLessEqual(most, 4)

    def test_old_slot_files_do_not_hold_the_new_slots(self) -> None:
        old = self.store.slots.parent
        old.mkdir(parents=True, exist_ok=True)
        handles = [os.open(old / str(number), os.O_RDWR | os.O_CREAT) for number in range(6)]
        self.addCleanup(lambda: [os.close(handle) for handle in handles])
        for handle in handles:
            fcntl.flock(handle, fcntl.LOCK_EX)
        self.assertEqual(len(self.store.take_cores(4, 4) or []), 4)


FAKE_BROKER = """
import json, os, select, sys
state = os.environ["FAKE_STATE"]
name = sys.argv[-1].replace("/", "_")
def mark(kind, text=""):
    with open(f"{state}/{name}.{kind}", "w") as handle:
        handle.write(text)
mark("args", json.dumps(sys.argv[1:]))
mode = os.environ.get("FAKE_MODE", "grant")
if mode == "die":
    print("first line", file=sys.stderr, flush=True)
    print("queue is read-only", file=sys.stderr, flush=True)
    sys.exit(3)
gate = os.environ.get("FAKE_GATE")
if gate:
    for _ in range(2000):
        if os.path.exists(gate) or select.select([sys.stdin], [], [], 0.01)[0]:
            break
    else:
        sys.exit("the gate never opened")
if select.select([sys.stdin], [], [], float(os.environ.get("FAKE_DELAY", "0")))[0]:
    mark("cancelled")
    sys.exit(0)
if mode == "garbage":
    print("hello", flush=True)
    sys.stdin.read()
    mark("released")
    sys.exit(0)
print(json.dumps({"cores": int(os.environ.get("FAKE_CORES", "2")), "memory_gib": 0, "inherited": False,
                  "env": {"FAKE_LEASE": "lease-" + name}}), flush=True)
if mode == "exit-after":
    mark("exiting")
    sys.exit(0)
sys.stdin.read()
mark("released")
"""


class BrokerTests(CopiedRepositoryFixture):
    def setUp(self) -> None:
        super().setUp()
        cores = patch.object(os, "cpu_count", return_value=4)
        cores.start()
        self.addCleanup(cores.stop)
        self.state = self.root / "broker state"
        self.state.mkdir()
        self.script = self.state / "fake broker.py"
        self.script.write_text(FAKE_BROKER, encoding="utf-8")
        self.store = check_store.Store(bkf_store.repo_identity(self.work))
        self.use_broker()

    def use_broker(self, **fake: str) -> None:
        command = f"{shlex.quote(sys.executable)} {shlex.quote(str(self.script))}"
        environ = patch.dict(os.environ, {"BKF_BROKER": command, "FAKE_STATE": str(self.state),
                                          **{f"FAKE_{key.upper()}": value for key, value in fake.items()}})
        environ.start()
        self.addCleanup(environ.stop)

    def add(self, name: str, body: str = "true", **keys: object) -> None:
        self.steps[name] = {"run": body, "inputs": ["app"], **keys}
        self.declare(self.work)

    def mark_requests_before_broker_starts(self) -> None:
        ask = check_broker.ask

        def marked(*arguments: object) -> check_broker.Hold:
            (self.root / f"asked-{str(arguments[-1]).rsplit('/', 1)[-1]}").touch()
            return ask(*arguments)

        asking = patch.object(check_broker, "ask", marked)
        asking.start()
        self.addCleanup(asking.stop)

    def request(self, name: str) -> list[str]:
        return json.loads((self.state / f"repo_{name}.args").read_text())

    def released(self, name: str) -> bool:
        return (self.state / f"repo_{name}.released").exists()

    def recorded(self, name: str) -> dict[str, object]:
        return [entry for entry in self.store.past() if entry.get("step") == name][-1]

    def cli(self, *arguments: str) -> subprocess.Popen[str]:
        return subprocess.Popen(
            [sys.executable, str(Path(bkf_check.__file__).with_name("bkf_cli.py")), "check", *arguments], cwd=self.work,
            stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": str(Path(bkf_check.__file__).parent)},
        )

    def test_the_request_names_cores_memory_class_session_and_step(self) -> None:
        self.add("a", cores=[2, 4], memory_gib=3)
        self.assertEqual(self.check("a")[0], 0)
        self.assertEqual(self.request("a"), ["--cores", "2:4", "--memory", "3", "--class", "interactive",
                                             "--session", str(self.work), "--name", "repo/a"])

    def test_a_plan_unit_worktree_asks_in_its_plan_session(self) -> None:
        plan = self.root / "plan"
        unit = plan / "units" / "u1"
        (unit / "worktree").mkdir(parents=True)
        (unit / "worktree-checkout").write_text("/somewhere\n", encoding="utf-8")
        self.assertEqual(check_broker.session_of(unit / "worktree"), plan)
        self.assertEqual(check_broker.session_of(self.work), self.work)
        (unit / "worktree-checkout").unlink()
        self.assertEqual(check_broker.session_of(unit / "worktree"), unit / "worktree")

    def test_a_delegated_session_asks_as_a_unit(self) -> None:
        self.add("a")
        with patch.dict(os.environ, {"BKF_DELEGATED": "1"}):
            self.assertEqual(self.check("a")[0], 0)
        self.assertEqual(self.request("a")[self.request("a").index("--class") + 1], "unit")

    def test_the_grant_reaches_the_step_and_the_broker_is_released_after_it(self) -> None:
        self.add("a", f"echo $FAKE_LEASE $BKF_CORES > '{self.root}/seen'; test ! -e '{self.state}/repo_a.released'")
        code, _, output = self.check("a")
        self.assertEqual(code, 0, output)
        self.assertEqual((self.root / "seen").read_text().split(), ["lease-repo_a", "2"])
        self.assertTrue(self.released("a"))
        self.assertEqual(self.recorded("a")["cores"], 2)

    def test_the_broker_is_released_when_the_step_fails(self) -> None:
        self.add("a", "exit 1")
        self.assertEqual(self.check("a")[0], 1)
        self.assertTrue(self.released("a"))

    def test_the_broker_is_released_when_the_step_times_out(self) -> None:
        self.add("a", "sleep 30", timeout=0.3)
        code, _, output = self.check("a")
        self.assertEqual(code, 1)
        self.assertIn("timed out", output)
        self.assertTrue(self.released("a"))

    def test_the_broker_is_released_when_the_run_is_interrupted(self) -> None:
        self.add("a", self.term_resistant_step())
        process = self.cli("a")
        self.addCleanup(process.stdout.close)
        self.until(self.term_resistant_pid)
        self.assertFalse(self.released("a"))
        process.terminate()
        self.until((self.root / "termed").exists)
        process.terminate()
        process.wait(20)
        self.assertTrue(self.released("a"))

    def test_a_step_still_waiting_for_the_broker_leaves_its_place_when_the_run_is_interrupted(self) -> None:
        self.use_broker(delay="30")
        self.add("a", lock="db")
        process = self.cli("a")
        self.addCleanup(process.stdout.close)
        self.until((self.state / "repo_a.args").exists)
        process.terminate()
        process.wait(20)
        self.assertTrue((self.state / "repo_a.cancelled").exists())
        self.assertIsNotNone(self.store.take_lock(self.work, "db"))

    def test_the_wait_is_announced_recorded_and_not_timed(self) -> None:
        gate = self.root / "gate"
        self.use_broker(gate=str(gate))
        move_clock = self.clock_jumping_once()
        outcome = check_broker.Hold.outcome.fget

        def answer_once_seen_waiting(hold: check_broker.Hold) -> object:
            value = outcome(hold)
            if value is None:
                move_clock()
                gate.touch()
            return value

        waiting = patch.object(check_broker.Hold, "outcome", property(answer_once_seen_waiting))
        waiting.start()
        self.addCleanup(waiting.stop)
        self.add("a", timeout=0.6)
        code, _, output = self.check("a")
        self.assertEqual(code, 0, output)
        self.assertIn("a is waiting for the machine", output)
        self.assertGreater(self.recorded("a")["waited"], 0.8)

    def test_a_step_is_asked_for_only_once_it_holds_its_lock(self) -> None:
        self.mark_requests_before_broker_starts()
        unasked = f"test ! -e '{self.root}/asked-c' && test ! -e '{self.state}/repo_c.args'"
        self.add("a", f"{self.shell_wait_for_fresh_refusal('take_lock')} && {unasked}", lock="db")
        self.add("c", lock="db")
        code, _, output = self.check("a", "c")
        self.assertEqual(code, 0, output)
        self.assertTrue((self.state / "repo_c.args").exists())

    def test_no_more_requests_than_jobs_are_in_flight(self) -> None:
        self.mark_requests_before_broker_starts()
        up, done = self.root / "b.up", self.root / "a.done"
        unasked = f"test ! -e '{self.root}/asked-c' && test ! -e '{self.state}/repo_c.args'"
        self.add("a", f"{shell_wait_for_file(up)} && {unasked}; code=$?; touch '{done}'; exit $code", slow=True)
        self.add("b", f"touch '{up}'; {shell_wait_for_file(done)}", slow=True)
        self.add("c")
        code, _, output = self.check("a", "b", "c")
        self.assertEqual(code, 0, output)
        self.assertTrue((self.state / "repo_c.args").exists())

    def test_a_broker_that_exits_after_granting_does_not_affect_the_step(self) -> None:
        self.use_broker(mode="exit-after")
        exiting = self.state / "repo_a.exiting"
        self.add("a", f"{shell_wait_for_file(exiting)} && echo $FAKE_LEASE > '{self.root}/seen'")
        code, _, output = self.check("a")
        self.assertEqual(code, 0, output)
        self.assertEqual((self.root / "seen").read_text().strip(), "lease-repo_a")

    def test_a_missing_broker_falls_back_to_the_slots_with_one_note(self) -> None:
        with patch.dict(os.environ, {"BKF_BROKER": str(self.root / "no such broker")}):
            self.add("a", f"echo $BKF_CORES > '{self.root}/a.cores'", cores=[1, 3])
            self.add("b", f"echo $BKF_CORES > '{self.root}/b.cores'")
            code, _, output = self.check("a", "b")
        self.assertEqual(code, 0, output)
        self.assertEqual(output.count("the broker"), 1)
        self.assertIn("no such broker", output)
        self.assertEqual([(self.root / f"{name}.cores").read_text().strip() for name in "ab"], ["3", "1"])

    def test_a_broker_that_dies_before_its_line_falls_back_with_one_note_naming_it(self) -> None:
        self.use_broker(mode="die")
        self.add("a", f"echo $BKF_CORES > '{self.root}/a.cores'")
        self.add("b", f"echo $BKF_CORES > '{self.root}/b.cores'")
        code, _, output = self.check("a", "b")
        self.assertEqual(code, 0, output)
        self.assertEqual(output.count("the broker"), 1)
        self.assertIn("fake broker.py", output)
        self.assertIn("exited with code 3", output)
        self.assertRegex(output, r"it said: queue is read-only\.")
        self.assertNotIn("it said: first line", output)
        self.assertEqual([(self.root / f"{name}.cores").read_text().strip() for name in "ab"], ["1", "1"])

    def test_a_broker_that_prints_something_else_falls_back(self) -> None:
        self.use_broker(mode="garbage")
        self.add("a", f"echo $BKF_CORES > '{self.root}/a.cores'")
        code, _, output = self.check("a")
        self.assertEqual(code, 0, output)
        self.assertIn("not a grant", output)
        self.assertEqual((self.root / "a.cores").read_text().strip(), "1")
        self.assertTrue(self.released("a"))

    def test_the_failure_of_one_request_sends_the_steps_still_waiting_to_the_slots(self) -> None:
        self.use_broker(mode="die")
        for name in "abc":
            self.add(name, f"echo $BKF_CORES > '{self.root}/{name}.cores'")
        code, ran, output = self.check("a", "b", "c")
        self.assertEqual(code, 0, output)
        self.assertEqual(output.count("the broker"), 1)
        self.assertEqual(sorted(path.name for path in self.root.glob("?.cores")), ["a.cores", "b.cores", "c.cores"])

    def test_the_broker_comes_from_the_environment_before_the_config_file(self) -> None:
        config = self.root / "config" / "bkf"
        config.mkdir(parents=True)
        (config / "broker").write_text(f"\n  {sys.executable} /nonexistent/other-broker\n second line\n")
        self.add("a")
        self.assertEqual(self.check("a")[0], 0)
        self.assertTrue((self.state / "repo_a.args").exists())

    def test_the_first_non_empty_line_of_the_config_file_is_the_broker(self) -> None:
        config = self.root / "config" / "bkf"
        config.mkdir(parents=True)
        command = f"{shlex.quote(sys.executable)} {shlex.quote(str(self.script))}"
        (config / "broker").write_text(f"\n  {command}  \nsecond line\n")
        with patch.dict(os.environ, {"BKF_BROKER": ""}):
            self.add("a")
            code, _, output = self.check("a")
        self.assertEqual(code, 0, output)
        self.assertTrue((self.state / "repo_a.args").exists())
        self.assertEqual(self.recorded("a")["cores"], 2)

    def test_without_a_broker_the_slots_apply_and_nothing_is_said(self) -> None:
        with patch.dict(os.environ, {"BKF_BROKER": ""}):
            self.add("a", f"echo $BKF_CORES > '{self.root}/a.cores'", cores=[1, 3])
            code, _, output = self.check("a")
        self.assertEqual(code, 0, output)
        self.assertNotIn("broker", output)
        self.assertEqual((self.root / "a.cores").read_text().strip(), "3")
        self.assertFalse((self.state / "repo_a.args").exists())


class GrantTests(unittest.TestCase):
    def test_a_grant_needs_every_key_with_its_type(self) -> None:
        good = {"cores": 2, "memory_gib": 0, "inherited": False, "env": {"A": "1"}}
        self.assertEqual(check_broker.parse_grant(json.dumps(good)), check_broker.Grant(2, 0, False, {"A": "1"}))
        for change in ({"cores": 0}, {"cores": True}, {"cores": "2"}, {"memory_gib": -1}, {"inherited": 1},
                       {"env": []}, {"env": {"A": 1}}, {"env": None}):
            with self.subTest(change=change), self.assertRaises(check_broker.GrantError):
                check_broker.parse_grant(json.dumps({**good, **change}))
        for line in ("hello", "[]", json.dumps({"cores": 1})):
            with self.subTest(line=line), self.assertRaises(check_broker.GrantError):
                check_broker.parse_grant(line)


class DeclarationTests(CheckFixture):
    def refused(self, *words: str) -> None:
        self.declare(self.work)
        code, ran, output = self.check()
        self.assertEqual((code, ran), (2, []))
        for word in words:
            self.assertIn(word, output)

    def test_a_repository_without_the_section_runs_only_the_steps_bkf_adds(self) -> None:
        self.write(self.work, "bkf.json", "{}")
        own = check_plan.Step("bkf-own", f"echo own >> '{self.ran}'", (".",))
        with patch.object(bkf_check, "own_steps", lambda *_: (own,)):
            self.assertEqual(self.check()[:2], (0, ["own"]))

    def test_an_input_that_holds_no_file_is_refused(self) -> None:
        self.steps["app"]["inputs"] = ["app", "moved"]
        self.refused("app.inputs", "moved")

    def test_paths_that_would_hide_a_file_are_refused(self) -> None:
        for path in (":(exclude)app/fixtures", ":!app", "./", "./app", "*", "**", "/app", "../app", "app/../shared"):
            with self.subTest(path=path):
                self.steps["app"]["inputs"] = ["app", path]
                self.refused("app.inputs", path)
        self.steps["app"]["inputs"] = ["app/", "shared"]
        self.section["ignore"] = ["."]
        self.refused("check.ignore")

    def test_a_step_without_inputs_is_refused(self) -> None:
        self.steps["app"]["inputs"] = []
        self.refused("app.inputs")

    def test_a_misspelled_key_is_refused(self) -> None:
        self.steps["app"]["slwo"] = True
        self.refused("slwo")

    def test_malformed_weights_are_refused_with_the_step_and_the_key(self) -> None:
        wrong = {
            "cores": [[0, 1], [3, 2], [1], [1, 2, 3], "2", 2, [1.5, 2], [True, 2], [1, None]],
            "memory_gib": [-1, 1.5, True, "8"],
            "lock": ["", "  ", 3, ["db"]],
        }
        for key, values in wrong.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    self.steps["app"][key] = value
                    self.refused(f"steps.app.{key}")
                    del self.steps["app"][key]
        self.steps["app"].update({"cores": [2, 8], "memory_gib": 4, "lock": "db"})
        self.declare(self.work)
        step = check_plan.declared(self.work).steps[0]
        self.assertEqual((step.cores, step.memory_gib, step.lock), ((2, 8), 4, "db"))

    def test_another_version_is_refused(self) -> None:
        for version in (3, 0, "2", True, 2.0, None):
            with self.subTest(version=version):
                self.section["version"] = version
                self.refused("check.version must be 1 or 2")

    def test_an_unknown_step_name_is_refused(self) -> None:
        code, _, output = self.check("nope")
        self.assertEqual(code, 2)
        self.assertIn("backend", output)


class DeclarationOffTests(unittest.TestCase):
    def test_an_off_check_section_declares_nothing(self) -> None:
        self.assertIsNone(check_plan.parse(json.dumps({"check": {"off": "no steps yet"}})))

    def test_a_malformed_off_check_section_is_refused_with_the_check_error(self) -> None:
        for section in ({"off": ""}, {"off": "no", "steps": {}}):
            with self.subTest(section=section):
                with self.assertRaisesRegex(check_plan.CheckError, "bkf.json: check must be"):
                    check_plan.parse(json.dumps({"check": section}))




VERSION_2 = """
{"version": 2, "budgets": {"fast": 120, "full": 900},
 "tests": {"max_files": 10, "kinds": {
   "unit": {"files": ["apps/web/**/*.test.ts"], "dir": "apps/web", "run": "pnpm exec vitest run --maxWorkers=2 {files}"},
   "db": {"files": ["apps/api/**/*.db.test.ts"], "run": "pnpm test:db -- {files}"}}},
 "steps": {"web": {"kind": "unit", "inputs": ["apps/web"]},
           "db": {"kind": "db", "inputs": ["apps/api"], "slow": true},
           "db-perf": {"run": "pnpm test:db-perf", "inputs": ["apps/api"], "ci": true}}}
"""


class VersionTwoParseTests(unittest.TestCase):
    def parse(self, section: object) -> check_plan.Declaration | None:
        return check_plan.parse(json.dumps({"check": section}))

    def refused(self, message: str, path: tuple[str, ...], *values: object, drop: bool = True) -> None:
        for value in (*values, *((...,) if drop else ())):
            with self.subTest(path=path, value=value):
                section = json.loads(VERSION_2)
                entry = section
                for key in path[:-1]:
                    entry = entry[key]
                if value is ...:
                    del entry[path[-1]]
                else:
                    entry[path[-1]] = value
                with self.assertRaises(check_plan.CheckError) as raised:
                    self.parse(section)
                self.assertIn(message, str(raised.exception))

    def test_the_example_carries_its_version_budgets_and_tests(self) -> None:
        declaration = self.parse(json.loads(VERSION_2))
        self.assertEqual(declaration.version, 2)
        self.assertEqual((declaration.budgets.fast, declaration.budgets.full), (120, 900))
        self.assertEqual(declaration.tests.max_files, 10)
        self.assertEqual(
            [(kind.name, kind.files, kind.run, kind.dir) for kind in declaration.tests.kinds],
            [("unit", ("apps/web/**/*.test.ts",), "pnpm exec vitest run --maxWorkers=2 {files}", "apps/web"),
             ("db", ("apps/api/**/*.db.test.ts",), "pnpm test:db -- {files}", ".")],
        )
        self.assertEqual([(step.name, step.slow, step.ci) for step in declaration.steps],
                         [("web", False, False), ("db", True, False), ("db-perf", False, True)])
        self.assertEqual([(step.kind, step.run, step.dir) for step in declaration.steps],
                         [("unit", "pnpm exec vitest run --maxWorkers=2 {files}", "apps/web"),
                          ("db", "pnpm test:db -- {files}", "."), (None, "pnpm test:db-perf", ".")])

    def test_a_step_takes_exactly_one_of_run_and_a_kind_of_the_tests(self) -> None:
        web = ("steps", "web")
        self.refused("check.steps.web has both run and kind: keep", (*web, "run"), "true", drop=False)
        self.refused("check.steps.web.kind must name a kind of check.tests.kinds, one of: unit, db", (*web, "kind"),
                     "e2e", "", 3, None, ["unit"], drop=False)
        self.refused("check.steps.web.run must be a command, or name a kind of check.tests in check.steps.web.kind",
                     web, {"inputs": ["apps/web"]}, drop=False)

    def test_a_kind_that_no_step_runs_is_refused(self) -> None:
        self.refused('bkf.json: no step runs the kind db of check.tests.kinds: add a step with "kind": "db" to '
                     "check.steps, or remove the kind", ("steps", "db"), {"run": "true", "inputs": ["apps/api"]})

    def test_version_1_has_no_budgets_tests_or_ci(self) -> None:
        declaration = self.parse({"version": 1, "steps": {"web": {"run": "true", "inputs": ["."]}}})
        self.assertEqual((declaration.version, declaration.budgets, declaration.tests), (1, None, None))
        self.assertFalse(declaration.steps[0].ci)

    def test_version_1_refuses_the_keys_of_version_2(self) -> None:
        example = json.loads(VERSION_2)
        step = {"run": "true", "inputs": ["."]}
        for key, extra in (("check.budgets", {"budgets": example["budgets"]}),
                           ("check.tests", {"tests": example["tests"]}),
                           ("check.steps.web.ci", {"steps": {"web": {**step, "ci": False}}}),
                           ("check.steps.web.kind", {"steps": {"web": {"kind": "unit", "inputs": ["."]}}})):
            with self.subTest(key=key):
                with self.assertRaises(check_plan.CheckError) as raised:
                    self.parse({"version": 1, "steps": {"web": step}, **extra})
                self.assertIn(f"{key} needs check.version 2", str(raised.exception))

    def test_malformed_budgets_are_refused(self) -> None:
        self.refused("check.budgets must be an object", ("budgets",), 120, [120, 900], None)
        for key in ("fast", "full"):
            self.refused(f"check.budgets.{key} must be a positive number", ("budgets", key),
                         0, -1, "120", True, None, float("inf"), float("nan"))
        self.refused("check.budgets has unknown keys: slow", ("budgets", "slow"), 1, drop=False)

    def test_malformed_tests_are_refused(self) -> None:
        self.refused("check.tests must be an object", ("tests",), [], "vitest", None)
        self.refused("check.tests.max_files must be a whole number at or above 1", ("tests", "max_files"),
                     0, -1, 1.5, True, "10", None)
        self.refused("check.tests.kinds must be an object with at least one kind", ("tests", "kinds"), {}, [], None)
        self.refused("check.tests has unknown keys: max", ("tests", "max"), 1, drop=False)

    def test_malformed_kinds_are_refused(self) -> None:
        unit = ("tests", "kinds", "unit")
        self.refused("check.tests.kinds.unit must be an object", unit, "pnpm test", None, drop=False)
        self.refused("check.tests.kinds.unit.files must be a ", (*unit, "files"),
                     [], "a.ts", [""], ["  "], [1], None)
        self.refused("check.tests.kinds.unit.run must be a command with {files} exactly once", (*unit, "run"),
                     "", "pnpm test", "pnpm test {files} {files}", ["pnpm", "{files}"], None)
        self.refused("check.tests.kinds.unit.dir must be a relative path", (*unit, "dir"),
                     "/apps/web", "..", "../web", "apps/../../web", "", " ", 3, None, drop=False)
        self.refused("check.tests.kinds.unit has unknown keys: cwd", (*unit, "cwd"), "apps", drop=False)

    def test_malformed_ci_is_refused(self) -> None:
        self.refused("check.steps.db-perf.ci must be true or false", ("steps", "db-perf", "ci"),
                     "yes", 1, None, drop=False)
        self.refused("check.steps.db.ci and check.steps.db.slow cannot both be true", ("steps", "db", "ci"),
                     True, drop=False)


class DeclaredVersionTests(CheckFixture):
    def committed(self, text: str | None) -> str:
        if text is None:
            (self.work / "bkf.json").unlink()
        else:
            self.write(self.work, "bkf.json", text)
        self.commit(self.work)
        return self.git(self.work, "rev-parse", "HEAD")

    def test_both_read_the_version_of_a_valid_declaration(self) -> None:
        first = self.git(self.work, "rev-parse", "HEAD")
        second = self.committed(json.dumps({"check": json.loads(VERSION_2)}))
        self.assertEqual(check_plan.version_of(self.work), 2)
        self.assertEqual(check_plan.declared_at(self.work, first).version, 1)
        self.assertEqual(check_plan.declared_at(self.work, second).version, 2)
        self.declare(self.work)
        self.assertEqual(check_plan.version_of(self.work), 1)
        self.assertEqual(check_plan.declared_at(self.work, second).version, 2)

    def test_both_return_none_without_a_section_or_with_it_off(self) -> None:
        for text in ('{"check": {"off": "no steps yet"}}', "{}", None):
            with self.subTest(text=text):
                tree = self.committed(text)
                self.assertIsNone(check_plan.version_of(self.work))
                self.assertIsNone(check_plan.declared_at(self.work, tree))

    def test_both_refuse_an_invalid_declaration(self) -> None:
        for text in ('{"check": {"version": 3}}', '{"check": {"version": 2, "steps": {}}}', "not json"):
            with self.subTest(text=text):
                tree = self.committed(text)
                with self.assertRaises(check_plan.CheckError):
                    check_plan.version_of(self.work)
                with self.assertRaises(check_plan.CheckError):
                    check_plan.declared_at(self.work, tree)

    def test_a_working_copy_that_is_not_utf_8_is_refused(self) -> None:
        (self.work / "bkf.json").write_bytes(b"\xff")
        with self.assertRaises(check_plan.CheckError):
            check_plan.version_of(self.work)

    def test_a_target_with_a_declaration_this_bkf_refuses_proves_nothing_unchanged(self) -> None:
        self.write(self.repo, "bkf.json", '{"check": {"version": 3}}')
        self.commit(self.repo)
        self.git(self.work, "merge", "-q", "main")
        self.declare(self.work)
        self.commit(self.work)
        code, ran, output = self.check()
        self.assertEqual((code, ran), (0, ["app", "backend", "style"]), output)


class CiStepTests(CheckFixture):
    def setUp(self) -> None:
        super().setUp()
        self.section.update(version=2, budgets={"fast": 120, "full": 900},
                            tests={"max_files": 10, "kinds": {"unit": {"files": ["app/*"], "run": "true {files}"}}})
        self.steps["perf"] = {**self.step("perf", ["app"]), "ci": True}
        self.steps["units"] = {"kind": "unit", "inputs": ["app"], "ci": True}
        self.declare(self.repo)
        self.commit(self.repo)
        self.git(self.work, "merge", "-q", "main")
        self.write(self.work, "app/file.txt", "two")

    def test_a_bare_check_and_a_fast_one_leave_it_out(self) -> None:
        for arguments in ((), ("--fast",)):
            with self.subTest(arguments=arguments):
                code, ran, output = self.check(*arguments)
                self.assertEqual(code, 0)
                self.assertNotIn("perf", ran)
                self.assertIn("left out   perf: CI runs it", output)

    def test_all_runs_it(self) -> None:
        self.assertIn("perf", self.check("--all")[1])

    def test_naming_it_runs_it(self) -> None:
        self.assertEqual(self.check("perf")[:2], (0, ["perf"]))

    def test_one_whose_program_is_missing_does_not_count_as_skipped(self) -> None:
        self.steps["perf"]["requires"] = "bkf-no-such-program"
        self.declare(self.work)
        output = self.check("--list")[2]
        self.assertIn("left out   perf: CI runs it", output)
        self.assertNotIn("SKIPPED", output)


class KindStepTests(CheckFixture):
    SPACED = "a folder/it's $HOME.t"

    def setUp(self) -> None:
        super().setUp()
        self.seen = self.root / "seen"
        self.kinds = {
            "special": {"files": ["app/special/*"], "run": "true {files}"},
            "unit": {"files": ["app/**/*.t"], "dir": "app",
                     "run": f"echo unit >> '{self.ran}'; printf '%s\\n' \"$PWD\" {{files}} > '{self.seen}'"},
        }
        self.steps = {"unit": {"kind": "unit", "inputs": ["app"]},
                      "special": {"kind": "special", "inputs": ["app"], "ci": True}}
        self.section.update(version=2, budgets={"fast": 120, "full": 900}, steps=self.steps,
                            tests={"max_files": 1, "kinds": self.kinds}, ignore=["docs", "*.md", "bkf.json", "shared",
                                                                                 "backend"])
        for name in ("app/a.t", f"app/{self.SPACED}", "app/special/s.t", "shared/b.t"):
            self.write(self.repo, name, "one")
        self.declare(self.repo)
        self.commit(self.repo)
        self.git(self.work, "merge", "-q", "main")

    def touch(self) -> None:
        self.write(self.work, "app/file.txt", "two")

    def files_run(self) -> list[str]:
        return self.seen.read_text().splitlines()[1:]

    def test_it_runs_the_kind_line_in_its_folder_with_the_tracked_files_of_the_kind(self) -> None:
        self.touch()
        self.write(self.work, "app/new.t", "untracked counts")
        self.write(self.work, ".gitignore", "app/ignored.t")
        self.write(self.work, "app/ignored.t", "one")

        self.assertEqual(self.check()[:2], (0, ["unit"]))

        self.assertEqual(self.seen.read_text().splitlines()[0], str(self.work / "app"))
        self.assertEqual(sorted(self.files_run()), [self.SPACED, "a.t", "new.t"])

    def test_a_broken_kind_line_makes_the_step_fail_and_shows_it_with_the_placeholder(self) -> None:
        self.kinds["unit"]["run"] = "bkf-no-such-program {files}"
        self.declare(self.work)

        code, _, output = self.check()

        self.assertEqual(code, 1, output)
        self.assertIn("command: cd app && bkf-no-such-program {files}\n", output)
        self.assertIn("command not found", output)
        self.assertNotIn(self.SPACED, output)

    def test_list_shows_the_command_without_the_files(self) -> None:
        self.kinds["unit"]["run"] = "t {files}"
        self.declare(self.work)

        output = self.check("--list")[2]

        self.assertIn("would run  unit: cd app && t {files}\n", output)
        self.assertNotIn("a.t", output)

    def test_editing_the_kind_line_or_its_folder_runs_it_again(self) -> None:
        self.touch()
        self.assertEqual(self.check()[1], ["unit"])
        self.assertEqual(self.check()[1], [])
        self.kinds["unit"]["run"] += " # edited"
        self.declare(self.work)
        self.assertEqual(self.check()[1], ["unit"])
        self.kinds["unit"]["dir"] = "shared"
        self.declare(self.work)
        self.assertEqual(self.check()[1], ["unit"])

    def test_an_earlier_kind_that_takes_other_files_runs_it_again(self) -> None:
        self.assertEqual(self.check()[:2], (0, []))
        self.kinds["special"]["files"] = ["app/a.t"]
        self.declare(self.work)

        self.assertEqual(self.check()[:2], (0, ["unit"]))

        self.assertEqual(sorted(self.files_run()), [self.SPACED, "special/s.t"])

    def test_a_kind_file_outside_the_inputs_runs_it_again_when_it_changes(self) -> None:
        self.steps["unit"]["inputs"] = ["app/file.txt"]
        self.section["ignore"].append("app")
        self.declare(self.work)
        self.assertEqual(self.check()[1], ["unit"])
        self.assertEqual(self.check()[1], [])
        self.write(self.work, "app/a.t", "two")
        self.assertEqual(self.check()[1], ["unit"])

    def test_a_kind_file_outside_the_inputs_edited_while_it_runs_voids_the_pass(self) -> None:
        self.steps["unit"]["inputs"] = ["app/file.txt"]
        self.section["ignore"].append("app")
        self.kinds["unit"]["run"] += "; echo more >> a.t"
        self.declare(self.work)

        code, _, output = self.check()

        self.assertEqual(code, 1, output)
        self.assertIn("app/a.t", output)

    def test_a_kind_with_no_tracked_file_fails_even_when_nothing_changed(self) -> None:
        self.kinds["unit"]["files"] = ["app/**/*.gone", "app/special/*"]
        self.declare(self.repo)
        self.commit(self.repo)
        self.git(self.work, "merge", "-q", "main")
        for _ in range(2):
            code, ran, output = self.check()
            self.assertEqual((code, ran), (1, []), output)
            self.assertIn("no tracked file belongs to the kind unit (app/**/*.gone, app/special/*)", output)


class FastTests(CopiedRepositoryFixture):
    def setUp(self) -> None:
        super().setUp()
        self.seen = self.root / "seen"
        self.listed = self.root / "listed"
        self.plain = self.root / "plain"
        self.section["steps"]["probe"] = {
            "run": f"echo probe >> '{self.ran}'; printf '%s\\n' \"${{BKF_CHANGED-unset}}\" > '{self.seen}'; "
                   f"if [ -n \"${{BKF_CHANGED+x}}\" ]; then cp \"$BKF_CHANGED\" '{self.listed}'; fi",
            "inputs": ["app"],
            "changed": True,
        }
        self.section["steps"]["app"] = self.step("app", ["app", "shared"], f"; echo \"${{BKF_CHANGED-unset}}\" > '{self.plain}'")
        self.declare(self.work)
        self.write(self.work, "app/file.txt", "two")

    def test_only_a_fast_run_sets_the_variable(self) -> None:
        self.assertIn("probe", self.check("--fast")[1])
        self.assertTrue(self.listed.exists())
        self.listed.unlink()
        self.assertIn("probe", self.check()[1])
        self.assertEqual(self.seen.read_text().strip(), "unset")
        self.assertFalse(self.listed.exists())

    def test_only_a_step_that_declares_changed_gets_the_variable(self) -> None:
        self.check("--fast")
        self.assertTrue(self.listed.exists())
        self.assertEqual(self.plain.read_text().strip(), "unset")

    def test_the_listed_file_holds_the_changed_paths(self) -> None:
        self.write(self.work, "app/new.txt", "new")
        self.check("--fast")
        self.assertEqual(set(self.listed.read_text().split()), {"app/file.txt", "app/new.txt", "bkf.json"})

    def test_a_fast_pass_of_a_changed_step_does_not_count_for_a_full_run(self) -> None:
        self.assertIn("probe", self.check("--fast")[1])
        self.assertIn("probe", self.check()[1])

    def test_an_edit_outside_the_inputs_of_a_step_keeps_its_fast_pass(self) -> None:
        self.check("--fast")
        self.write(self.work, "backend/file.txt", "two")
        _, ran, output = self.check("--fast")
        self.assertNotIn("app", ran)
        self.assertIn("passed     app: on this content", output)

    def test_a_changed_step_runs_again_when_the_changed_list_changes(self) -> None:
        self.check("--fast")
        self.write(self.work, "docs/file.txt", "two")
        self.assertEqual(self.check("--fast")[:2], (0, ["probe"]))
        self.assertIn("docs/file.txt", self.listed.read_text().split())

    def test_a_full_pass_counts_for_a_later_fast_run(self) -> None:
        self.assertIn("probe", self.check()[1])
        self.assertNotIn("probe", self.check("--fast")[1])

    def test_a_fast_pass_counts_for_a_later_fast_run(self) -> None:
        self.assertIn("probe", self.check("--fast")[1])
        self.assertNotIn("probe", self.check("--fast")[1])

    def test_a_full_failure_voids_the_fast_pass_of_a_changed_step(self) -> None:
        outside = self.root / "outside"
        outside.touch()
        self.section["steps"]["probe"]["run"] += f"; [ -e '{outside}' ]"
        self.declare(self.work)
        self.assertEqual(self.check("--fast")[0], 0)
        outside.unlink()
        self.assertEqual(self.check("--all")[0], 1)
        self.assertIn("probe", self.check("--fast")[1])

    def test_changed_must_be_true_or_false(self) -> None:
        self.section["steps"]["probe"]["changed"] = "yes"
        self.declare(self.work)
        code, ran, output = self.check()
        self.assertEqual((code, ran), (2, []))
        self.assertIn("steps.probe.changed", output)

    def test_fast_is_refused_with_all_or_commit(self) -> None:
        self.assertEqual(self.check("--fast", "--all")[0], 2)
        self.assertEqual(self.check("--fast", "--commit")[0], 2)


class HistoryTests(CheckFixture):
    def setUp(self) -> None:
        super().setUp()
        cores = patch.object(os, "cpu_count", return_value=4)
        cores.start()
        self.addCleanup(cores.stop)
        self.store = check_store.Store(bkf_store.repo_identity(self.work))

    def checks(self) -> list[dict[str, object]]:
        return [entry for entry in self.store.past() if "check" in entry]

    def simulate_time(self, seconds: float, then: object) -> None:
        clock = [0.0]

        def sleep(real: float) -> None:
            if clock[0] == 0:
                clock[0] = seconds
                then()
            time.sleep(real)

        fake = patch.object(bkf_check, "time", types.SimpleNamespace(
            monotonic=lambda: clock[0], sleep=sleep, time=time.time, strftime=time.strftime))
        fake.start()
        self.addCleanup(fake.stop)

    def test_each_way_of_running_records_its_mode_and_its_steps(self) -> None:
        def landing() -> None:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(bkf_check.main([], self.work, landing_on="main"), 0)

        ways = (
            (("--fast",), "fast", ["app", "style"]),
            ((), "full", ["app", "style"]),
            (None, "full", ["app", "style"]),
            (("--all",), "all", ["app", "backend", "style"]),
            (("app", "style"), "steps", ["app", "style"]),
            (("--commit",), "commit", ["style"]),
        )
        for number, (arguments, mode, steps) in enumerate(ways):
            with self.subTest(arguments=arguments):
                self.write(self.work, "app/file.txt", f"change {number}")
                before = len(self.store.past())
                if arguments is None:
                    landing()
                else:
                    self.assertEqual(self.check(*arguments)[0], 0)
                *ran, check = self.store.past()[before:]
                self.assertEqual((check["check"], sorted(check["steps"])), (mode, steps))
                self.assertEqual(sorted((entry["step"], entry["mode"]) for entry in ran),
                                 [(name, mode) for name in steps])
                self.assertIsInstance(check["at"], int)
                self.assertGreaterEqual(check["run_seconds"], 0)

    def test_a_failed_check_is_recorded_too(self) -> None:
        self.steps["app"]["run"] = "exit 1"
        self.declare(self.work)
        self.assertEqual(self.check("app")[0], 1)
        self.assertEqual([(entry["check"], entry["steps"]) for entry in self.checks()], [("steps", ["app"])])

    def test_a_check_that_runs_no_step_records_nothing(self) -> None:
        self.check()
        self.write(self.work, "app/file.txt", "two")
        self.check("--list")
        self.assertEqual(self.store.past(), [])

    def test_run_time_counts_steps_that_run_together_once(self) -> None:
        flag = self.root / "flag"
        for name in ("app", "style"):
            self.steps[name] = {"run": f"while [ ! -e '{flag}' ]; do sleep 0.05; done", "inputs": ["app"],
                                "timeout": 60}
        self.declare(self.work)
        self.simulate_time(10, flag.touch)
        self.assertEqual(self.check("app", "style")[0], 0)
        self.assertEqual([entry["seconds"] for entry in self.store.past() if "step" in entry], [10, 10])
        self.assertEqual(self.checks()[0]["run_seconds"], 10)

    def test_run_time_leaves_out_the_wait_for_a_lock(self) -> None:
        self.steps["app"] = {"run": "true", "inputs": ["app"], "lock": "db"}
        self.declare(self.work)
        held = self.store.take_lock(self.work, "db")
        self.simulate_time(1000, lambda: self.store.free_slot(held))
        self.assertEqual(self.check("app")[0], 0)
        self.assertEqual(self.store.past()[0]["waited"], 1000)
        self.assertEqual(self.checks()[0]["run_seconds"], 0)

    def test_run_time_is_the_union_of_the_running_intervals(self) -> None:
        self.assertEqual(bkf_check.busy_seconds([(30, 35), (0, 10), (5, 20)]), 25)
        self.assertEqual(bkf_check.busy_seconds([(0, 20), (5, 10), (20, 22)]), 22)


class TimesTests(CheckFixture):
    def setUp(self) -> None:
        super().setUp()
        self.store = check_store.Store(bkf_store.repo_identity(self.work))

    def timed(self, step: str, *seconds: float, mode: str | None = "fast") -> None:
        for value in seconds:
            entry = {"at": 0, "step": step, "seconds": value, "status": "passed", "waited": 0, "cores": 1}
            self.store.record(entry if mode is None else {**entry, "mode": mode})

    def checked(self, mode: str, *seconds: float) -> None:
        for value in seconds:
            self.store.record({"at": 0, "check": mode, "run_seconds": value, "steps": ["app"]})

    def use_version_2(self) -> None:
        self.section.update(version=2, budgets={"fast": 120, "full": 900},
                            tests={"max_files": 10, "kinds": {"unit": {"files": ["app/*"], "run": "true {files}"}}})
        self.steps["perf"] = {**self.step("perf", ["app"]), "ci": True}
        self.steps["units"] = {"kind": "unit", "inputs": ["app"], "ci": True}
        self.declare(self.work)

    def times(self) -> str:
        code, ran, output = self.check("--times")
        self.assertEqual((code, ran), (0, []), output)
        return output

    def test_version_1_shows_only_the_steps(self) -> None:
        self.timed("app", 200, 100, 300)
        self.timed("backend", 1000)
        self.checked("full", 5000)
        self.assertEqual(self.times().splitlines(), [
            "step     runs  median  slowest   total  waited  cores",
            "backend     1   1000s    1000s    17 min      0s      1",
            "app         3    200s     300s    10 min      0s      1",
        ])

    def test_version_2_shows_each_mode_with_the_budgets_of_fast_and_full(self) -> None:
        self.use_version_2()
        self.timed("app", 1)
        self.checked("fast", *[1000] * 60, *[30] * 50)
        self.checked("full", 500, 700, 600)
        self.checked("all", 2000)
        self.checked("commit", 4)
        lines = self.times().splitlines()
        table = lines[lines.index("check   runs  median  budget") + 1:]
        self.assertEqual([line.split() for line in table], [
            ["fast", "50", "30s", "120s"],
            ["full", "3", "600s", "900s"],
            ["all", "1", "2000s"],
            ["steps", "0", "-"],
            ["commit", "1", "4s"],
        ])
        self.assertNotIn("Over budget", "\n".join(lines))

    def test_version_2_names_each_step_over_the_budget_of_its_level(self) -> None:
        self.use_version_2()
        self.timed("app", 100, 130, 140)
        self.timed("style", 120)
        self.timed("backend", 901, mode="full")
        self.timed("perf", 5000)
        self.timed("removed", 5000)
        self.assertEqual(self.over_budget(), [
            "Over budget: app takes 130s at the median of its fast runs, above budgets.fast (120s): split it, "
            "make it faster, or move it down a level (slow, ci).",
            "Over budget: backend takes 901s at the median of its full runs, above budgets.full (900s): split it, "
            "make it faster, or move it down a level (ci).",
        ])

    def over_budget(self) -> list[str]:
        return [line for line in self.times().splitlines() if line.startswith("Over budget")]

    def test_full_and_all_runs_do_not_count_against_the_fast_budget(self) -> None:
        self.use_version_2()
        self.timed("app", 30, 40)
        self.timed("app", 500, 500, mode="full")
        self.timed("app", 600, mode="all")
        self.assertEqual(self.over_budget(), [])

    def test_fast_runs_over_the_fast_budget_are_named_whatever_the_full_runs_took(self) -> None:
        self.use_version_2()
        self.timed("app", 200, 200)
        self.timed("app", 10, 10, 10, mode="full")
        self.assertEqual(self.over_budget(), [
            "Over budget: app takes 200s at the median of its fast runs, above budgets.fast (120s): split it, "
            "make it faster, or move it down a level (slow, ci).",
        ])

    def test_a_step_with_no_run_in_the_mode_of_its_level_is_not_judged(self) -> None:
        self.use_version_2()
        self.timed("app", 5000, mode=None)
        self.timed("app", 5000, mode="steps")
        self.timed("backend", 5000, mode="all")
        self.timed("backend", 5000, mode=None)
        self.assertEqual(self.over_budget(), [])
        self.assertRegex(self.times(), r"app +2 +5000s")

    def test_a_check_says_nothing_about_budgets(self) -> None:
        self.use_version_2()
        self.section["budgets"] = {"fast": 0.001, "full": 0.001}
        self.declare(self.work)
        self.write(self.work, "app/file.txt", "two")
        code, ran, output = self.check()
        self.assertEqual(code, 0, output)
        self.assertNotIn("budget", output.lower())


class PreparedInputsTests(CheckFixture):
    def setUp(self) -> None:
        super().setUp()
        self.prepared = self.root / "prepared"
        self.fixed = self.root / "fixed"
        self.run_path = self.root / "run"
        self.run_path.mkdir()
        self.write(self.repo, "lock.txt", "1")
        self.declare_worktree({"inputs": ["lock.txt"], "prepare": [self.prepare_line()]})

    def prepare_line(self, extra: str = "") -> str:
        return f"echo prepared >> '{self.prepared}'{extra}"

    def declare_worktree(self, section: dict[str, object]) -> None:
        self.write(self.repo, "bkf.json", json.dumps({"check": self.section, "worktree": section}))
        self.commit(self.repo)
        self.git(self.work, "merge", "-q", "main")

    def prepare(self) -> None:
        prepare_tree(self.run_path, self.repo, self.work, 30)

    def prepared_runs(self) -> int:
        return len(self.prepared.read_text().splitlines()) if self.prepared.exists() else 0

    def test_unchanged_inputs_are_not_prepared_again(self) -> None:
        self.prepare()
        self.assertEqual(self.prepared_runs(), 1)
        code, _ran, output = self.check()
        self.assertEqual(code, 0)
        self.assertEqual(self.prepared_runs(), 1)
        self.assertNotIn("runs again", output)

    def test_a_changed_input_is_prepared_again_named_and_the_check_passes(self) -> None:
        self.prepare()
        self.write(self.work, "lock.txt", "2")
        code, _ran, output = self.check()
        self.assertEqual(code, 0)
        self.assertEqual(self.prepared_runs(), 2)
        self.assertIn("changed lock.txt", output)
        self.assertIn("worktree.prepare passed", output)
        self.assertEqual(self.check()[0], 0)
        self.assertEqual(self.prepared_runs(), 2)

    def test_a_failed_preparation_refuses_until_it_passes(self) -> None:
        self.declare_worktree({"inputs": ["lock.txt"], "prepare": [self.prepare_line(), f"test -f '{self.fixed}'"]})
        with self.assertRaises(RunError):
            self.prepare()
        self.assertFalse(prepare_record.read(self.work).finished)
        for _ in range(2):
            code, ran, output = self.check()
            self.assertEqual((code, ran), (bkf_check.EXIT_REFUSED, []))
            self.assertIn("gate.md", output)
            self.assertIn("bkf prepare", output)
            self.assertIn("did not finish", output)
        self.assertEqual(self.prepared_runs(), 3)
        self.fixed.write_text("ok\n")
        code, _ran, output = self.check()
        self.assertEqual(code, 0)
        self.assertIn("worktree.prepare passed", output)
        self.assertTrue(prepare_record.read(self.work).finished)
        self.assertEqual(self.prepared_runs(), 4)

    def test_no_record_means_the_check_does_not_prepare(self) -> None:
        self.write(self.work, "lock.txt", "2")
        self.assertIsNone(prepare_record.read(self.work))
        self.assertEqual(self.check()[0], 0)
        self.assertFalse(self.prepared.exists())

    def test_no_inputs_means_no_record_and_no_preparation(self) -> None:
        self.declare_worktree({"prepare": [self.prepare_line()]})
        self.prepare()
        self.assertIsNone(prepare_record.read(self.work))
        self.write(self.work, "lock.txt", "2")
        self.assertEqual(self.check()[0], 0)
        self.assertEqual(self.prepared_runs(), 1)

    def test_list_says_what_would_run_and_runs_nothing(self) -> None:
        self.prepare()
        self.write(self.work, "lock.txt", "2")
        code, _ran, output = self.check("--list")
        self.assertEqual(code, 0)
        self.assertIn("would run worktree.prepare first: the inputs differ from the last preparation: changed lock.txt",
                      output)
        self.assertEqual(self.prepared_runs(), 1)

    def test_an_input_that_no_longer_matches_a_file_refuses_the_check(self) -> None:
        self.prepare()
        self.declare_worktree({"inputs": ["gone.lock"], "prepare": [self.prepare_line()]})
        code, ran, output = self.check()
        self.assertEqual((code, ran), (bkf_check.EXIT_REFUSED, []))
        self.assertIn("gone.lock", output)
        self.assertEqual(self.prepared_runs(), 1)


if __name__ == "__main__":
    unittest.main()
