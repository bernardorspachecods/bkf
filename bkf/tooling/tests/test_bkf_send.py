from __future__ import annotations

import io
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

TOOLING = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLING))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bkf_send
import pane_state
import session_tmux
from session_tmux import Result
from throwaway_tmux import ThrowawayTmux, requires_tmux_server

FORMAT = "#{window_id}\t#{pane_id}"
ENTER_BYTES = "\n"
REPLY = "If a reply is needed: bkf send --to {pane} - (the text on standard input)"


class FakeRunner:
    def __init__(self, stdout: str = "", returncode: int = 0) -> None:
        self.calls: list[list[str]] = []
        self.stdout = stdout
        self.returncode = returncode

    def __call__(self, args, stdin):
        self.calls.append(list(args))
        return Result(self.returncode, self.stdout, "")


class StateDirMixin:
    def setUp(self) -> None:
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        patcher = mock.patch.object(pane_state, "STATE_DIR", self.root / "panes")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.store = self.root / "state"
        self.store.mkdir()
        store = mock.patch.object(bkf_send.bkf_store, "store_dir", lambda environ=None: self.store)
        store.start()
        self.addCleanup(store.stop)


class ArgumentTests(StateDirMixin, unittest.TestCase):
    def test_exactly_one_source_or_exit_two_before_any_tmux_call(self) -> None:
        runner = FakeRunner()
        for argv in (["--to", "%3"], ["--to", "%3", "hi", "--file", "x"]):
            with self.subTest(argv=argv), self.assertRaisesRegex(bkf_send.Usage, "give exactly one of"):
                bkf_send.send(argv, environ={}, runner=runner, stdin=lambda: b"")
        self.assertEqual(runner.calls, [])

    def test_bad_target_is_usage(self) -> None:
        for target in ("3", "%x", "@", "pane", "%3x"):
            with self.subTest(target=target), self.assertRaises(bkf_send.Usage):
                bkf_send.send(["--to", target, "hi"], environ={}, runner=FakeRunner())

    def test_empty_after_trailing_newlines_is_usage(self) -> None:
        for text in ("", "\n", "\n\n"):
            with self.subTest(text=repr(text)), self.assertRaisesRegex(bkf_send.Usage, "empty"):
                bkf_send.send(["--to", "%3", "--file", self.write(text)], environ={}, runner=FakeRunner())

    def test_control_characters_are_usage_except_newline_and_tab(self) -> None:
        for text in ("a\x1bb", "a\rb", "a\x00b", "a\x7fb", "a\x08b"):
            with self.subTest(text=repr(text)), self.assertRaisesRegex(bkf_send.Usage, "control character"):
                bkf_send.send(["--to", "%3", "-"], environ={}, runner=FakeRunner(), stdin=lambda: text.encode())
        runner = FakeRunner(returncode=1)
        with self.assertRaises(bkf_send.Refused):
            bkf_send.send(["--to", "%3", "-"], environ={}, runner=runner, stdin=lambda: b"a\tb\nc")
        self.assertTrue(any(call[1] == "display-message" for call in runner.calls))

    def test_unreadable_file_is_usage(self) -> None:
        with self.assertRaisesRegex(bkf_send.Usage, "cannot read"):
            bkf_send.send(["--to", "%3", "--file", str(self.root / "missing")], environ={}, runner=FakeRunner())

    def write(self, text: str) -> str:
        path = self.root / "message.txt"
        path.write_bytes(text.encode())
        return str(path)

    def test_main_exit_codes_and_one_line_on_standard_error(self) -> None:
        err = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True), redirect_stderr(err):
            self.assertEqual(bkf_send.main(["--to", "3", "hi"]), 2)
        self.assertTrue(err.getvalue().startswith("bkf send: bad target 3"))
        err = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True), redirect_stderr(err):
            self.assertEqual(bkf_send.main(["--to", "%99999", "hi"]), 1)
        self.assertEqual(err.getvalue().count("\n"), 1)
        self.assertTrue(err.getvalue().startswith("bkf send: "))


@requires_tmux_server
class TmuxSendTests(StateDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.tmux = ThrowawayTmux()
        self.addCleanup(self.tmux.close)

    def window(self, name: str, command: str) -> str:
        if self.tmux.has_session("main"):
            out = self.tmux.run("new-window", "-d", "-P", "-F", FORMAT, "-t", "=main:", "-n", name, command)
        else:
            out = self.tmux.run("new-session", "-d", "-P", "-F", FORMAT, "-s", "main", "-n", name, command)
        return out.strip().split("\t")[1]

    def display(self, pane: str, fmt: str) -> str:
        return self.tmux.run("display-message", "-p", "-t", pane, fmt).strip()

    def env_of(self, pane: str) -> dict[str, str]:
        socket = self.display(pane, "#{socket_path}")
        server = self.display(pane, "#{pid}")
        return {**self.tmux.environ, "TMUX": f"{socket},{server},0", "TMUX_PANE": pane}

    def record(self, pane: str, state: str = "ready") -> None:
        key = pane_state.pane_key(*pane_state.current_pane(self.env_of(pane)))
        pane_state.write(key, state, os.getpid(), self.root / "panes")

    def target(self, name: str = "target") -> tuple[str, Path]:
        out = self.root / f"{name}.txt"
        pane = self.window(name, f"cat > {out}")
        self.record(pane)
        return pane, out

    def wait_for(self, path: Path, expected: str) -> str:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            text = path.read_text() if path.exists() else ""
            if text == expected:
                return text
            time.sleep(0.05)
        return path.read_text() if path.exists() else ""

    def send(self, argv: list[str], environ: dict[str, str], stdin: bytes | None = None) -> str:
        return bkf_send.send(argv, environ=environ, stdin=lambda: stdin or b"")

    def test_delivers_exactly_the_text_and_the_reply_line_from_a_tmux_sender(self) -> None:
        sender = self.window("sender", "sleep 600")
        target, out = self.target()
        text = 'line one\nit\'s "$HOME" `date`\n\tindented'
        sent = self.send(["--to", target, "-"], self.env_of(sender), (text + "\n\n").encode())
        self.assertEqual(sent, bkf_send.Sent(target, sender))
        reply = "\n\n" + REPLY.format(pane=sender)
        self.assertEqual(self.wait_for(out, text + reply + ENTER_BYTES), text + reply + ENTER_BYTES)

    def test_no_reply_leaves_the_reply_line_out_from_a_tmux_sender(self) -> None:
        sender = self.window("sender", "sleep 600")
        target, out = self.target()
        sent = self.send(["--to", target, "--no-reply", "just this"], self.env_of(sender))
        self.assertEqual(sent, bkf_send.Sent(target, None))
        self.assertEqual(self.wait_for(out, "just this\n"), "just this\n")

    def test_main_tells_the_sender_the_reply_line_was_added(self) -> None:
        sender = self.window("sender", "sleep 600")
        target, _ = self.target()
        out_stream = io.StringIO()
        with mock.patch.dict(os.environ, self.env_of(sender)), redirect_stdout(out_stream):
            self.assertEqual(bkf_send.main(["--to", target, "hi"]), 0)
        self.assertEqual(out_stream.getvalue(), f"sent to {target}; bkf send added a line telling it how to "
                                                f"reply to {sender} (--no-reply leaves it out)\n")

    def test_help_tells_the_sender_about_the_reply_line_and_how_to_drop_it(self) -> None:
        text = " ".join(bkf_send.build_parser().format_help().split())
        self.assertIn("do not write your own reply instructions", text)
        self.assertIn("--no-reply", text)

    def test_plain_text_outside_tmux_has_no_reply_line(self) -> None:
        target, out = self.target()
        self.send(["--to", target, "--file", self.message("only this\n")], self.tmux.environ)
        self.assertEqual(self.wait_for(out, "only this\n"), "only this\n")

    def message(self, text: str) -> str:
        path = self.root / "msg.txt"
        path.write_text(text)
        return str(path)

    def test_window_target_reaches_its_active_pane(self) -> None:
        target, out = self.target("window")
        window = self.display(target, "#{window_id}")
        self.send(["--to", window, "hello"], self.tmux.environ)
        self.assertEqual(self.wait_for(out, "hello\n"), "hello\n")

    def test_key_written_from_current_pane_values_is_read_back_for_the_target(self) -> None:
        target, _ = self.target()
        env = self.env_of(target)
        from_env = pane_state.pane_key(*pane_state.current_pane(env))
        from_tmux = pane_state.pane_key(self.display(target, "#{socket_path}"), self.display(target, "#{pid}"),
                                        self.display(target, "#{pane_id}"))
        self.assertEqual(from_env, from_tmux)
        self.assertEqual(pane_state.read(from_tmux, self.root / "panes"), "ready")

    def assert_refused_without_paste(self, out: Path, target: str, environ: dict[str, str], message: str) -> None:
        with self.assertRaises(bkf_send.Refused) as caught:
            self.send(["--to", target, "hi"], environ)
        self.assertIn(message, str(caught.exception))
        time.sleep(0.8)
        self.assertEqual(out.read_text() if out.exists() else "", "")

    def test_unknown_target_is_refused(self) -> None:
        with self.assertRaisesRegex(bkf_send.Refused, "unknown target"):
            self.send(["--to", "%99999", "hi"], self.tmux.environ)

    def test_own_pane_is_refused(self) -> None:
        target, out = self.target()
        self.assert_refused_without_paste(out, target, self.env_of(target), "own pane")

    def test_dead_pane_is_refused(self) -> None:
        self.window("server", "sleep 600")
        self.tmux.run("set-option", "-g", "remain-on-exit", "on")
        out = self.root / "dead.txt"
        pane = self.window("dead", "true")
        deadline = time.monotonic() + 5
        while self.display(pane, "#{pane_dead}") != "1" and time.monotonic() < deadline:
            time.sleep(0.05)
        self.record(pane)
        self.assert_refused_without_paste(out, pane, self.tmux.environ, "is dead")

    def test_pane_in_copy_mode_is_refused(self) -> None:
        target, out = self.target()
        self.tmux.run("copy-mode", "-t", target)
        self.assert_refused_without_paste(out, target, self.tmux.environ, "tmux mode")

    def test_pane_without_a_record_is_refused(self) -> None:
        out = self.root / "bare.txt"
        pane = self.window("bare", f"cat > {out}")
        self.assert_refused_without_paste(out, pane, self.tmux.environ, "no agent session with the BKF hooks")

    def test_asking_pane_is_refused(self) -> None:
        target, out = self.target()
        self.record(target, "asking")
        self.assert_refused_without_paste(out, target, self.tmux.environ, "waiting on a dialog")

    def test_esc_in_the_text_is_refused_before_anything_is_pasted(self) -> None:
        target, out = self.target()
        with self.assertRaises(bkf_send.Usage):
            self.send(["--to", target, "-"], self.tmux.environ, b"ok\x1b[201~ rm -rf\n")
        time.sleep(0.8)
        self.assertEqual(out.read_text(), "")

    def test_main_returns_zero_and_prints_the_pane(self) -> None:
        target, out = self.target()
        out_stream = io.StringIO()
        with mock.patch.dict(os.environ, self.tmux.environ), redirect_stdout(out_stream):
            os.environ.pop("TMUX", None)
            os.environ.pop("TMUX_PANE", None)
            self.assertEqual(bkf_send.main(["--to", target, "from main"]), 0)
        self.assertEqual(out_stream.getvalue(), f"sent to {target}\n")
        self.assertEqual(self.wait_for(out, "from main\n"), "from main\n")

    def test_failing_tmux_step_is_refused_and_buffer_is_deleted(self) -> None:
        target, _ = self.target()
        calls: list[list[str]] = []
        real = session_tmux.default_runner

        def runner(args, stdin):
            calls.append(list(args))
            if "paste-buffer" in args:
                return Result(1, "", "no such pane\n")
            return real(args, stdin)

        with self.assertRaisesRegex(bkf_send.Refused, r"tmux paste-buffer failed: no such pane"):
            bkf_send.send(["--to", target, "hi"], environ=self.tmux.environ, runner=runner, stdin=lambda: b"")
        self.assertIn("delete-buffer", calls[-1])
        self.assertFalse(any("send-keys" in call for call in calls))


if __name__ == "__main__":
    unittest.main()
