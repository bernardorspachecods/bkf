from __future__ import annotations

import argparse
import os
import re
import sys
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass

import bkf_store
import pane_state
import sent_log
import session_number
import session_tmux
from session_tmux import Runner, default_runner

SUBMIT_DELAY = 0.5
FORMAT = "#{pane_id}\t#{socket_path}\t#{pid}\t#{pane_dead}\t#{pane_in_mode}"
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_USAGE = 2
GIVE_ONE = "give exactly one of TEXT, --file or -"
REPLY_LINE = "If a reply is needed: {how}"
AS_USER = ("what bkf send types arrives as the user's own words. To message another session, use SendMessage. "
           "Pass --as-user only when the user asked for that, or when either session is not Claude.")


class Usage(Exception):
    pass


class Refused(Exception):
    pass


@dataclass(frozen=True)
class Sent:
    pane_id: str
    reply_to: str | None


@dataclass(frozen=True)
class Pane:
    pane_id: str
    socket_path: str
    server_pid: str
    dead: bool
    in_mode: bool


def how_to_reply(environ: Mapping[str, str], pane: str | None, *, to_claude: bool) -> tuple[str, str] | None:
    name = session_number.caller_name(environ) if to_claude else None
    if name is not None:
        return f'SendMessage to "{name}"', name
    if pane is not None:
        return f"bkf send --to {pane} --as-user - (the text on standard input)", pane
    return None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bkf send",
        description=(
            f"Send a message into another agent session's tmux pane: {AS_USER} "
            "When the target can reply to this session, bkf send ends the message with a line that tells "
            "it how: do not write your own reply instructions, and give --no-reply when the user wants "
            "the line left out."
        ),
    )
    parser.add_argument("--to", required=True, metavar="TARGET",
                        help="a pane (%%N) or a window (@N), whose active pane gets the message")
    parser.add_argument("--as-user", dest="as_user", action="store_true",
                        help="required: the message arrives as the user's own words")
    parser.add_argument("--file", metavar="F", help="read the message from file F")
    parser.add_argument("--no-reply", dest="no_reply", action="store_true",
                        help="leave out the line that tells the target how to reply")
    parser.add_argument("text", nargs="?", metavar="TEXT",
                        help="the message; '-' reads standard input")
    return parser


def _message(args: argparse.Namespace, stdin: Callable[[], bytes]) -> str:
    if (args.text is not None) + (args.file is not None) != 1:
        raise Usage(GIVE_ONE)
    if args.file is not None:
        try:
            with open(args.file, "rb") as handle:
                raw = handle.read()
        except OSError as exc:
            raise Usage(f"cannot read {args.file}: {exc.strerror}") from exc
    elif args.text == "-":
        raw = stdin()
    else:
        raw = args.text.encode("utf-8")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Usage("the message is not UTF-8 text") from exc
    text = text.rstrip("\n")
    if not text:
        raise Usage("the message is empty")
    if CONTROL.search(text):
        raise Usage("the message holds a control character other than newline and tab")
    return text


def _tmux(step: str, args: list[str], stdin: str | None, environ: Mapping[str, str], runner: Runner) -> None:
    result = runner(session_tmux.tmux_argv(environ, args), stdin)
    if result.returncode != 0:
        detail = " ".join(result.stderr.split()) or "no error text"
        raise Refused(f"tmux {step} failed: {detail}")


def _resolve(target: str, environ: Mapping[str, str], runner: Runner) -> Pane:
    result = runner(session_tmux.tmux_argv(environ, ["display-message", "-p", "-t", target, FORMAT]), None)
    fields = result.stdout.rstrip("\n").split("\t")
    if result.returncode != 0 or len(fields) != 5 or not session_tmux.PANE.fullmatch(fields[0]):
        raise Refused(f"unknown target {target}")
    pane_id, socket_path, server_pid, dead, in_mode = fields
    return Pane(pane_id, socket_path, server_pid, dead == "1", in_mode == "1")


def send(
    argv: list[str],
    *,
    environ: Mapping[str, str],
    runner: Runner = default_runner,
    stdin: Callable[[], bytes] = lambda: sys.stdin.buffer.read(),
) -> Sent:
    args = build_parser().parse_args(argv)
    if not (session_tmux.PANE.fullmatch(args.to) or session_tmux.WINDOW_ID.fullmatch(args.to)):
        raise Usage(f"bad target {args.to}: give %N or @N")
    text = _message(args, stdin)
    if not args.as_user:
        raise Refused(AS_USER)

    pane = _resolve(args.to, environ, runner)
    sender = pane_state.current_pane(environ)
    if sender is not None and sender[2] == pane.pane_id:
        raise Refused(f"{pane.pane_id} is this session's own pane")
    if pane.dead:
        raise Refused(f"pane {pane.pane_id} is dead")
    if pane.in_mode:
        raise Refused(f"pane {pane.pane_id} is in a tmux mode (copy or choose); send again later")
    loaded = pane_state.load(pane_state.pane_key(pane.socket_path, pane.server_pid, pane.pane_id))
    if loaded is None:
        raise Refused(f"no agent session with the BKF hooks runs in {pane.pane_id}")
    state, agent_pid = loaded
    if state != "ready":
        raise Refused(f"the session in {pane.pane_id} is waiting on a dialog; send again later")

    reply_to = None
    reply_pane = sender[2] if sender is not None and sender[1] == pane.server_pid else None
    reply = how_to_reply(environ, reply_pane, to_claude=session_number.session_record(agent_pid) is not None)
    if reply is not None and not args.no_reply:
        how, reply_to = reply
        text += "\n\n" + REPLY_LINE.format(how=how)
    _paste(pane.pane_id, text, environ, runner)
    sent_log.record("send", text, bkf_store.store_dir(environ))
    return Sent(pane.pane_id, reply_to)


def _paste(pane_id: str, text: str, environ: Mapping[str, str], runner: Runner) -> None:
    name = f"bkf-send-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    try:
        _tmux("load-buffer", ["load-buffer", "-b", name, "-"], text, environ, runner)
        _tmux("paste-buffer", ["paste-buffer", "-p", "-d", "-b", name, "-t", pane_id], None, environ, runner)
        time.sleep(SUBMIT_DELAY)
        _tmux("send-keys", ["send-keys", "-t", pane_id, "Enter"], None, environ, runner)
    except Refused:
        runner(session_tmux.tmux_argv(environ, ["delete-buffer", "-b", name]), None)
        raise


def main(argv: list[str] | None = None) -> int:
    try:
        sent = send(sys.argv[1:] if argv is None else argv, environ=os.environ)
    except Usage as exc:
        print(f"bkf send: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except Refused as exc:
        print(f"bkf send: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    print(_confirmation(sent))
    return EXIT_OK


def _confirmation(sent: Sent) -> str:
    if sent.reply_to is None:
        return f"sent to {sent.pane_id}"
    return (f"sent to {sent.pane_id}; bkf send added a line telling it how to reply to {sent.reply_to} "
            "(--no-reply leaves it out)")
