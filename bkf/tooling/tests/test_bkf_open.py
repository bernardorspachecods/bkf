from __future__ import annotations

import io
import json
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock


TOOLING = Path(__file__).resolve().parents[1]
CLI = TOOLING / "bkf_cli.py"
sys.path.insert(0, str(TOOLING))
import bkf_open  # noqa: E402
import bkf_store  # noqa: E402


PYTHON = shlex.quote(sys.executable)
SERVER = """\
import os, signal, sys, time
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
print("booting", sys.argv[1:], flush=True)
time.sleep(0.2)
print(f"listening on http://127.0.0.1:{40000 + os.getpid() % 20000}/", flush=True)
while True:
    time.sleep(3600)
"""
SILENT = """\
import pathlib, signal, sys, time
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
print("booting, never ready", flush=True)
pathlib.Path(sys.argv[1]).write_text("started")
while True:
    time.sleep(3600)
"""
CRASH = """\
print("boom: the port is taken", flush=True)
raise SystemExit(3)
"""
WINDOW = """\
import signal, sys, time
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
time.sleep(0.2)
print("window shown", flush=True)
while True:
    time.sleep(3600)
"""
CRASH_TREE = """\
import pathlib, subprocess, sys
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
pathlib.Path(sys.argv[1]).write_text(str(child.pid))
print("left a child behind", flush=True)
raise SystemExit(4)
"""
ARGS = """\
import json, pathlib, sys
pathlib.Path(sys.argv[1]).write_text(json.dumps(sys.argv[2:]))
"""
OPENER = """\
import pathlib, sys
with open(sys.argv[1], "a") as handle:
    handle.write(sys.argv[2] + "\\n")
"""
READY = "listening on (?P<url>http://\\S+)"


def server_spec(script: str = "server.py", **extra: object) -> dict:
    return {"run": f"{PYTHON} {script}", "shows": "the test server", "kind": "server", "ready": READY, **extra}


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()[:1] not in ("", "Z")


def wait_gone(pid: int) -> bool:
    for _ in range(200):
        if not alive(pid):
            return True
        time.sleep(0.05)
    return False


class OpenTestCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        self.root = base / "checkout"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.state = base / "state"
        self.opened = base / "opened.txt"
        for name, text in {
            "server.py": SERVER, "silent.py": SILENT, "crash.py": CRASH, "args.py": ARGS,
            "window.py": WINDOW, "crash_tree.py": CRASH_TREE,
        }.items():
            (self.root / name).write_text(text, encoding="utf-8")
        (base / "opener.py").write_text(OPENER, encoding="utf-8")
        self.environ = {
            **{key: value for key, value in os.environ.items() if key != "BKF_DELEGATED"},
            "BKF_STATE_DIR": str(self.state),
            bkf_open.BROWSER_ENV: f"{PYTHON} {shlex.quote(str(base / 'opener.py'))} {shlex.quote(str(self.opened))}",
        }
        self.pids: list[int] = []
        self.addCleanup(self.end_servers)

    def end_servers(self) -> None:
        folder = self.folder()
        records = folder.glob("*.json") if folder.is_dir() else []
        pids = self.pids + [json.loads(path.read_text())["pid"] for path in records]
        for pid in pids:
            try:
                os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    def declare(self, targets: dict | None = None, section: object = None) -> None:
        if section is None:
            section = {"version": 1, "targets": targets}
        (self.root / "bkf.json").write_text(json.dumps({"open": section}), encoding="utf-8")

    def folder(self) -> Path:
        return self.state / "open" / bkf_store.repo_key(str(self.root))

    def records(self) -> list[dict]:
        folder = self.folder()
        return [json.loads(path.read_text()) for path in sorted(folder.glob("*.json"))] if folder.is_dir() else []

    def opened_urls(self) -> list[str]:
        return self.opened.read_text().splitlines() if self.opened.exists() else []

    def bkf(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI), "open", *arguments],
            cwd=self.root, env=self.environ, capture_output=True, text=True, timeout=60, check=False,
        )


class ServerTests(OpenTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.declare({
            "web": server_spec(),
            "crash": server_spec("crash.py"),
            "app": server_spec("window.py", ready="window shown"),
        })

    def test_a_server_becomes_ready_prints_its_url_and_opens_it_once(self) -> None:
        first = self.bkf("web")

        self.assertEqual(first.returncode, 0, first.stderr)
        [record] = self.records()
        url = record["url"]
        self.assertRegex(url, r"^http://127\.0\.0\.1:\d+/$")
        self.assertEqual(first.stdout.splitlines()[0], f"web: {url}")
        self.assertEqual(first.stdout.splitlines()[1], f"log: {record['log']}")
        self.assertEqual(self.opened_urls(), [url])
        self.assertTrue(alive(record["pid"]))
        self.assertEqual(record["start_time"], bkf_open._start_time(record["pid"]))
        self.assertIn("listening on", Path(record["log"]).read_text())

        second = self.bkf("web")

        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(second.stdout.splitlines()[0], f"web: already running for this checkout: {url}")
        self.assertEqual(self.records(), [record])
        self.assertEqual(self.opened_urls(), [url])

    def test_no_browser_starts_the_server_without_opening_it(self) -> None:
        result = self.bkf("web", "--no-browser")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.records()), 1)
        self.assertEqual(self.opened_urls(), [])

    def test_stop_ends_the_process_group_and_removes_the_record(self) -> None:
        self.declare({"web": {**server_spec(), "run": f"{PYTHON} server.py & exec {PYTHON} server.py"}})
        self.assertEqual(self.bkf("web").returncode, 0)
        [record] = self.records()
        group = subprocess.run(["pgrep", "-g", str(record["pid"])], capture_output=True, text=True).stdout.split()
        self.assertGreaterEqual(len(group), 2, group)

        stopped = self.bkf("web", "--stop")

        self.assertEqual(stopped.returncode, 0, stopped.stderr)
        self.assertIn("web: stopped process group", stopped.stdout)
        self.assertEqual(self.records(), [])
        for pid in group:
            self.assertTrue(wait_gone(int(pid)), f"process {pid} of the group still runs")
        again = self.bkf("web", "--stop")
        self.assertEqual(again.returncode, 0)
        self.assertEqual(again.stdout.strip(), "web: nothing runs for this checkout")

    def test_a_record_whose_pid_runs_with_another_start_time_is_not_running(self) -> None:
        self.assertEqual(self.bkf("web", "--no-browser").returncode, 0)
        [record] = self.records()
        self.pids.append(record["pid"])
        path = next(self.folder().glob("*.json"))
        path.write_text(json.dumps({**record, "start_time": "Thu Jan  1 00:00:00 1970"}))

        listing = self.bkf()
        result = self.bkf("web", "--no-browser")

        self.assertNotIn("running", listing.stdout.split("run: ")[0])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("already running", result.stdout)
        [fresh] = self.records()
        self.assertNotEqual(fresh["pid"], record["pid"])
        self.assertTrue(alive(record["pid"]), "bkf must not stop a process it cannot prove it started")

    def test_a_server_that_exits_before_ready_fails_with_the_log_tail(self) -> None:
        result = self.bkf("crash")

        self.assertEqual(result.returncode, 1)
        self.assertIn("crash: exited with status 3 before it was ready", result.stderr)
        self.assertIn("boom: the port is taken", result.stderr)
        self.assertRegex(result.stderr, r"log: .*crash\.log")
        self.assertEqual(self.records(), [])
        self.assertEqual(self.opened_urls(), [])

    def test_a_failed_start_leaves_no_process_of_its_group(self) -> None:
        pidfile = self.root / "grandchild.pid"
        self.declare({"tree": server_spec(f"crash_tree.py {shlex.quote(str(pidfile))}")})

        result = self.bkf("tree")

        self.assertEqual(result.returncode, 1)
        self.assertIn("tree: exited with status 4 before it was ready", result.stderr)
        self.assertIn("left a child behind", result.stderr)
        grandchild = int(pidfile.read_text())
        self.pids.append(grandchild)
        self.assertTrue(wait_gone(grandchild), "the process the server left in its group still runs")

    def test_a_server_without_a_url_is_ready_reused_and_listed_without_a_browser(self) -> None:
        first = self.bkf("app")

        self.assertEqual(first.returncode, 0, first.stderr)
        [record] = self.records()
        self.assertIsNone(record["url"])
        self.assertEqual(first.stdout.splitlines(), ["app: ready", f"log: {record['log']}"])
        self.assertEqual(self.opened_urls(), [])
        self.assertTrue(alive(record["pid"]))

        second = self.bkf("app")
        listing = self.bkf()

        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(second.stdout.splitlines()[0], "app: already running for this checkout")
        self.assertEqual(self.records(), [record])
        self.assertEqual(self.opened_urls(), [])
        lines = listing.stdout.splitlines()
        self.assertEqual(lines[lines.index("app (server): the test server") + 1], "  running")

    def test_the_same_target_with_different_args_is_a_different_server(self) -> None:
        one = self.bkf("web", "one", "--no-browser")
        two = self.bkf("web", "two words", "--no-browser")
        again = self.bkf("web", "one", "--no-browser")

        self.assertEqual((one.returncode, two.returncode, again.returncode), (0, 0, 0))
        records = self.records()
        self.assertEqual(sorted(tuple(record["args"]) for record in records), [("one",), ("two words",)])
        self.assertEqual(len({record["pid"] for record in records}), 2)
        self.assertIn("already running", again.stdout)
        self.assertIn("booting ['two words']", Path(records[0]["log"]).read_text() + Path(records[1]["log"]).read_text())

    def test_two_opens_at_once_start_one_server(self) -> None:
        processes = [
            subprocess.Popen(
                [sys.executable, str(CLI), "open", "web"],
                cwd=self.root, env=self.environ, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            for _ in range(2)
        ]
        outputs = [process.communicate(timeout=60)[0] for process in processes]

        self.assertEqual([process.returncode for process in processes], [0, 0])
        self.assertEqual(len(self.records()), 1)
        self.assertEqual(sum("already running" in output for output in outputs), 1)
        self.assertEqual(len(self.opened_urls()), 1)

    def test_listing_names_each_target_and_the_url_of_a_running_server(self) -> None:
        self.declare({"web": server_spec(), "install": {"run": "true", "shows": "the installed app", "kind": "task"}})
        before = self.bkf()
        self.assertEqual(self.bkf("web", "--no-browser").returncode, 0)
        after = self.bkf()

        self.assertEqual(before.returncode, 0, before.stderr)
        self.assertEqual(before.stdout.splitlines()[:2], ["web (server): the test server", "install (task): the installed app"])
        [record] = self.records()
        self.assertEqual(after.stdout.splitlines()[1], f"  running: {record['url']}")


class TimeoutTests(OpenTestCase):
    def test_a_server_not_ready_in_time_is_ended_and_fails_with_the_log_tail(self) -> None:
        marker = self.root / "started"
        self.declare({"slow": server_spec(f"silent.py {shlex.quote(str(marker))}", ready_timeout=5)})
        clock = [0.0]

        def sleep(seconds: float) -> None:
            if marker.exists():
                clock[0] += seconds * 100
            else:
                time.sleep(0.01)

        started: list[subprocess.Popen] = []
        real_popen = subprocess.Popen

        def popen(*args: object, **kwargs: object) -> subprocess.Popen:
            process = real_popen(*args, **kwargs)
            started.append(process)
            return process

        stdout, stderr = io.StringIO(), io.StringIO()
        previous = Path.cwd()
        os.chdir(self.root)
        try:
            with mock.patch.dict(os.environ, self.environ, clear=True), \
                    mock.patch.object(bkf_open, "_monotonic", lambda: clock[0]), \
                    mock.patch.object(bkf_open, "_sleep", sleep), \
                    mock.patch.object(bkf_open.subprocess, "Popen", popen), \
                    redirect_stdout(stdout), redirect_stderr(stderr):
                status = bkf_open.main(["slow"])
        finally:
            os.chdir(previous)

        server = started[0]
        self.pids.append(server.pid)
        self.assertEqual(status, 1)
        self.assertIsNotNone(server.poll(), "the server must be ended")
        self.assertFalse(alive(server.pid))
        self.assertIn("slow: not ready after 5 s, so it was stopped", stderr.getvalue())
        self.assertIn("booting, never ready", stderr.getvalue())
        self.assertIn("log: ", stderr.getvalue())
        self.assertEqual(self.records(), [])
        self.assertEqual(self.opened_urls(), [])


class TaskTests(OpenTestCase):
    def test_a_task_exits_with_its_status_and_gets_its_args_shell_quoted(self) -> None:
        out = self.root / "args.json"
        self.declare({
            "install": {"run": f"{PYTHON} args.py {shlex.quote(str(out))}", "shows": "the app", "kind": "task"},
            "fail": {"run": "echo failing; exit 7", "shows": "nothing", "kind": "task"},
        })
        args = ["two words", "$HOME", "it's", "a;b", "--flag"]

        installed = self.bkf("install", "--", *args)
        failed = self.bkf("fail")

        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.assertEqual(json.loads(out.read_text()), args)
        self.assertEqual(failed.returncode, 7)
        self.assertEqual(failed.stdout, "failing\n")
        self.assertEqual(self.records(), [])
        self.assertEqual(self.opened_urls(), [])


class SectionTests(OpenTestCase):
    def refused(self, section: object) -> str:
        self.declare(section=section)
        result = self.bkf()
        self.assertEqual(result.returncode, 2, result.stdout)
        return result.stderr

    def test_each_wrong_section_is_refused_with_what_to_write(self) -> None:
        task = {"run": "true", "shows": "x", "kind": "task"}
        cases = {
            "unknown key": (
                {"version": 1, "targets": {"web": {**server_spec(), "port": 3000}}},
                "open.targets.web has an unknown key: port; the keys are kind, ready, ready_timeout, run, shows",
            ),
            "task with ready": (
                {"version": 1, "targets": {"install": {**task, "ready": READY}}},
                'open.targets.install is a task, so it takes no ready; remove it, or write "kind": "server"',
            ),
            "server without ready": (
                {"version": 1, "targets": {"web": {key: value for key, value in server_spec().items() if key != "ready"}}},
                "open.targets.web is a server and needs ready, a regular expression that matches the line",
            ),
            "ready that does not compile": (
                {"version": 1, "targets": {"web": server_spec(ready="(?P<url>")}},
                "open.targets.web.ready is not a valid regular expression",
            ),
            "wrong version": (
                {"version": 2, "targets": {"install": task}},
                'open.version must be 1; write "version": 1',
            ),
            "zero timeout": (
                {"version": 1, "targets": {"web": server_spec(ready_timeout=0)}},
                "open.targets.web.ready_timeout must be a positive whole number of seconds",
            ),
            "kind": (
                {"version": 1, "targets": {"web": {**task, "kind": "app"}}},
                'open.targets.web.kind must be "server" or "task"',
            ),
            "bad name": (
                {"version": 1, "targets": {"Web": task}},
                "target name 'Web' must match [a-z0-9][a-z0-9-]*",
            ),
        }
        for label, (section, message) in cases.items():
            with self.subTest(label):
                self.assertIn(message, self.refused(section))

    def test_off_absent_and_missing_declarations_say_so(self) -> None:
        self.assertEqual(self.refused({"off": "no app here"}).strip(), "bkf open: open is off here: no app here")
        (self.root / "bkf.json").write_text(json.dumps({"check": {"off": "x"}}), encoding="utf-8")
        self.assertIn("no open section; declare", self.bkf().stderr)
        (self.root / "bkf.json").unlink()
        missing = self.bkf()
        self.assertEqual(missing.returncode, 2)
        self.assertIn("no bkf.json in", missing.stderr)

    def test_a_ready_without_a_url_group_is_accepted(self) -> None:
        self.declare({"app": server_spec("window.py", ready="window shown")})
        result = self.bkf()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[0], "app (server): the test server")

    def test_an_unknown_target_is_refused(self) -> None:
        self.declare({"web": server_spec()})
        result = self.bkf("nope")
        self.assertEqual(result.returncode, 2)
        self.assertIn("no target named 'nope' in open.targets; bkf open lists them", result.stderr)

    def test_the_section_is_read_from_the_working_copy(self) -> None:
        self.declare({"install": {"run": "exit 4", "shows": "x", "kind": "task"}})
        self.assertEqual(self.bkf("install").returncode, 4)


class HelpTests(unittest.TestCase):
    def test_bkf_help_open_shows_the_usage(self) -> None:
        result = subprocess.run([sys.executable, str(CLI), "help", "open"], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("usage: bkf open", result.stdout)
        self.assertIn("--stop", result.stdout)
        self.assertIn("--no-browser", result.stdout)


if __name__ == "__main__":
    unittest.main()
