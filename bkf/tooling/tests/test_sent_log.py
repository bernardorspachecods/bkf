from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLING = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLING))
import bkf_cli
import bkf_send
import pane_state
import sent_log
import session_tmux
from session_tmux import Result, Window

DISPLAY = "%3\t/tmp/sock\t42\t0\t0\n"


def tmux_double(args, stdin):
    if "display-message" in args:
        return Result(0, DISPLAY, "")
    return Result(0, "", "")


class SentLogTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(os.path.realpath(directory.name))
        self.store = self.root / "store"
        self.log = self.store / "sent-prompts.jsonl"
        self.environ = {"BKF_STATE_DIR": str(self.store)}
        for patcher in (
            mock.patch.object(pane_state, "read", return_value="ready"),
            mock.patch.object(bkf_send, "SUBMIT_DELAY", 0),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def lines(self) -> list[dict]:
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def send(self, text: str) -> None:
        bkf_send.send(["--to", "%3", text], environ=self.environ, runner=tmux_double)

    def launch(self, prompt: str, environ: dict[str, str] | None = None) -> tuple[int, str]:
        prompt_file = self.root / "prompt.md"
        prompt_file.write_text(prompt, encoding="utf-8")
        bin_dir = self.root / "bin"
        bin_dir.mkdir(exist_ok=True)
        (bin_dir / "claude").write_text("#!/bin/sh\n", encoding="utf-8")
        (bin_dir / "claude").chmod(0o755)
        env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "HOME": str(self.root), **(environ or self.environ)}
        window = Window("main", "@1", False)
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("session_tmux.open_window", return_value=window), \
                mock.patch("session_tmux.default_runner", lambda *_: Result(1, "", "")), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
            status = bkf_cli.main(["launch", "claude", "--dir", str(self.root), "--prompt-file", str(prompt_file),
                                   "--no-attach"])
        return status, stderr.getvalue()

    def test_digest_is_sha256_of_the_stripped_text(self) -> None:
        self.assertEqual(sent_log.digest("  abc\n"), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")

    def test_send_appends_one_line_without_the_text(self) -> None:
        self.send("hello there")
        [entry] = self.lines()
        self.assertEqual(set(entry), {"ts", "sha256", "kind", "chars"})
        self.assertEqual((entry["kind"], entry["chars"], entry["sha256"]),
                         ("send", 11, sent_log.digest("hello there")))
        self.assertRegex(entry["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertNotIn("hello", self.log.read_text(encoding="utf-8"))

    def test_launch_appends_one_line(self) -> None:
        status, error = self.launch("Do the thing\n\n")
        self.assertEqual((status, error), (0, ""))
        [entry] = self.lines()
        self.assertEqual((entry["kind"], entry["sha256"]), ("launch", sent_log.digest("Do the thing")))

    def test_each_delivery_appends(self) -> None:
        self.send("one")
        self.send("two")
        self.assertEqual([entry["sha256"] for entry in self.lines()], [sent_log.digest("one"), sent_log.digest("two")])

    def test_a_refused_send_records_nothing(self) -> None:
        with self.assertRaises(bkf_send.Refused):
            bkf_send.send(["--to", "%3", "x"], environ=self.environ, runner=lambda a, s: Result(1, "", "no"))
        self.assertFalse(self.log.exists())

    def test_an_unwritable_store_does_not_fail_the_delivery(self) -> None:
        blocker = self.root / "blocker"
        blocker.write_text("a file, not a folder", encoding="utf-8")
        self.environ = {"BKF_STATE_DIR": str(blocker / "store")}
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.send("hello")
        self.assertEqual(stderr.getvalue().count("\n"), 1)
        self.assertIn("sent-prompts.jsonl", stderr.getvalue())
        status, error = self.launch("Do it")
        self.assertEqual(status, 0)
        self.assertEqual(error.count("\n"), 1)


if __name__ == "__main__":
    unittest.main()
