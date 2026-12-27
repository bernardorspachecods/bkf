"""Open an interactive Claude, Codex or agy session in tmux: the one way skills start one."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

import agent_models
import bkf_models
import bkf_settings
import bkf_store
import claude_harness
import context_hook
import pane_state
import sent_log
import session_number
import session_prepare
import session_tmux
import session_worktree


AGENTS = ("claude", "codex", "agy")
WORKTREE_MODES = ("none", "new", "auto")
MODE_PREFIXES = {"free": "", "implement": "w: ", "talk": "t: "}
ROLES = ("implementer", "reviewer")
TITLE_LIMIT = 80
FALLBACK_TITLE = "session"
STATE_DIR_ENV = "BKF_STATE_DIR"
DELEGATED_ENV = "BKF_DELEGATED"
AGENT_PID_ENV = "CLAUDE_PID"
AGY_COMPACT_ENV = "AGY_CLI_AUTO_COMPACT_OVERRIDE"
SIZE = re.compile(r"([1-9][0-9]*)x([1-9][0-9]*)")
LAUNCH_ONLY = (
    "agent", "prompt_file", "model", "effort", "name", "permission_mode", "remote_control", "window",
    "delegated", "title", "worktree", "no_attach", "size", "json", "mode", "role", "other", "handoff",
    "reply_to_caller",
)


class Refusal(Exception):
    pass


class Usage(Exception):
    pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bkf launch", description=__doc__)
    parser.add_argument("agent", nargs="?", choices=AGENTS, help="the agent to run (not needed with --session-name)")
    parser.add_argument("--dir", required=True, metavar="D", help="the folder the session works in")
    parser.add_argument("--prompt-file", dest="prompt_file", metavar="F",
                        help="the first message, read from F (or - for standard input)")
    parser.add_argument("--model", metavar="M", help="with --handoff, required unless bkf models is on, which gives the coordinator's")
    parser.add_argument("--effort", metavar="E", help="required with --handoff for claude")
    parser.add_argument("--name", metavar="N", help="claude only: the session name")
    parser.add_argument("--permission-mode", dest="permission_mode", metavar="P", help="claude only")
    parser.add_argument("--remote-control", dest="remote_control", action="store_true",
                        help="claude and agy; a Claude session that has it on passes it to the claude session it opens")
    parser.add_argument("--window", metavar="W", help="the tmux window name (default: the title)")
    parser.add_argument("--mode", choices=tuple(MODE_PREFIXES),
                        help="composes the prompt: free (default, no prefix), implement (w: ) or talk (t: )")
    parser.add_argument("--role", choices=ROLES,
                        help="composes the prompt: implementer (default) or reviewer; needs --other")
    parser.add_argument("--other", metavar="TEXT", help="composes the prompt: the other agent, such as 'haiku (low)'")
    parser.add_argument("--delegated", action="store_true", help="set BKF_DELEGATED=1 in the window")
    parser.add_argument("--title", metavar="T", help="the window name and the worktree's name")
    parser.add_argument("--worktree", choices=WORKTREE_MODES,
                        help="new: a git worktree of --dir's repository for the session; none: the --dir folder; "
                             "auto: new when --dir is a repository's main checkout, else none "
                             "(default: auto with --handoff, none without)")
    parser.add_argument("--size", type=_size, metavar="COLSxROWS", help="the size of a new tmux session")
    parser.add_argument("--no-attach", dest="no_attach", action="store_true", help="do not attach a terminal")
    parser.add_argument("--json", action="store_true", help="print one JSON object instead of the lines")
    parser.add_argument("--handoff", action="store_true",
                        help="the new session continues this one's task: close the calling agent session")
    parser.add_argument("--reply-to-caller", dest="reply_to_caller", action="store_true",
                        help="end the prompt with how to answer this pane with bkf send; only when the user "
                             "asked the two sessions to talk, since otherwise the new session talks to the user")
    parser.add_argument("--session-name", dest="session_name", action="store_true",
                        help="print the tmux session of --dir's repository and launch nothing")
    return parser


def _size(text: str) -> tuple[int, int]:
    match = SIZE.fullmatch(text)
    if match is None:
        raise argparse.ArgumentTypeError("expected COLSxROWS, such as 200x50")
    return int(match[1]), int(match[2])


def _given(value: Any) -> bool:
    return value is not None and value is not False


def _check(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.session_name:
        if any(_given(getattr(args, name)) for name in LAUNCH_ONLY):
            parser.error("--session-name takes only --dir")
        return
    if args.role is not None and args.other is None:
        parser.error("--role needs --other")
    if args.handoff and args.reply_to_caller:
        parser.error("--reply-to-caller cannot go with --handoff: the calling session closes")
    if args.handoff and args.model is None:
        parser.error("--handoff needs --model: use the model the user named, or ask the user which one (bkf models says ask)")
    if args.agent is None:
        parser.error("an agent is required: claude, codex or agy")
    if args.agent == "claude":
        if args.handoff and args.effort is None:
            parser.error("--handoff needs --effort: use the effort the user named, or ask the user which one")
        problem = agent_models.claude_problem(args.model, args.effort)
        if problem is not None:
            parser.error(problem)
    if args.agent != "claude":
        for flag, name in (("--name", "name"), ("--permission-mode", "permission_mode")):
            if _given(getattr(args, name)):
                parser.error(f"{flag} works only with claude")
    if args.agent not in ("claude", "agy") and _given(args.remote_control):
        parser.error("--remote-control works only with claude or agy")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.handoff and args.agent == "claude" and args.model is None and args.effort is None:
        try:
            coordinator = bkf_settings.read(bkf_settings.config_path(os.environ)).models.default(bkf_models.COORDINATOR)
        except bkf_settings.SettingsError as error:
            parser.error(str(error))
        if coordinator is not None:
            args.model, args.effort = coordinator
    _check(parser, args)
    if args.handoff and args.agent == "claude":
        try:
            args.model, args.effort = agent_models.cap("the new session", (args.model, args.effort), os.environ)
        except agent_models.CapError as error:
            print(f"bkf launch: {error}", file=sys.stderr)
            return 1
    try:
        if args.session_name:
            if not os.path.isdir(args.dir):
                raise Refusal(f"--dir is not a folder: {args.dir}")
            directory = os.path.abspath(args.dir)
            print(session_tmux.repo_session_name(bkf_store.repo_identity(directory)))
            return 0
        return _launch(args)
    except Usage as exc:
        print(f"bkf launch: {exc}", file=sys.stderr)
        return 2
    except (Refusal, bkf_store.StoreError, OSError, session_tmux.TmuxError) as exc:
        print(f"bkf launch: {exc}", file=sys.stderr)
        return 1


def _launch(args: argparse.Namespace) -> int:
    if not os.path.isdir(args.dir):
        raise Refusal(f"--dir is not a folder: {args.dir}")
    directory = os.path.abspath(args.dir)
    if shutil.which(args.agent) is None:
        raise Refusal(f"{args.agent} is not installed or not on PATH")
    prompt_text = _read_prompt(args.prompt_file)
    composed = _compose(args, prompt_text) if _composing(args) else None
    if args.agent == "claude" and _caller_has_remote_control():
        args.remote_control = True
    pane = pane_state.current_pane(os.environ)
    prompt = composed if composed is not None else prompt_text
    reply = args.reply_to_caller and pane is not None and prompt is not None
    if reply:
        prompt = _with_reply_line(prompt, pane[2])
    store = bkf_store.store_dir()

    worktree: dict[str, Any] | None = None
    if _worktree_mode(args, directory) == "new":
        worktree = _worktree(directory, _title(args, prompt_text))
    session_dir = worktree["path"] if worktree else directory

    prompt_path = _prompt_path(args, prompt, reply=reply)
    prepare = session_prepare.declared(session_dir)
    notice = str(session_prepare.notice_path(store, session_dir)) if prepare else None
    command = _command(args, prompt_path, notice=notice)

    environment: dict[str, str] = {}
    if os.environ.get(STATE_DIR_ENV):
        environment[STATE_DIR_ENV] = os.environ[STATE_DIR_ENV]
    if args.delegated:
        environment[DELEGATED_ENV] = "1"
    if args.agent != "claude":
        environment[claude_harness.SESSION_ENV] = ""
    if args.agent == "agy":
        override = os.environ.get(AGY_COMPACT_ENV)
        if override:
            environment[AGY_COMPACT_ENV] = override
        else:
            compact = context_hook.load_config(Path.home())["compact_percent"]
            environment[AGY_COMPACT_ENV] = f"{compact}%"
    if prepare:
        session_prepare.write_pending_notice(store, session_dir)
        command = f"trap : INT; {_prepare_command(session_dir)}; {command}"
        if session_prepare.TIMEOUT_VARIABLE in os.environ:
            environment[session_prepare.TIMEOUT_VARIABLE] = os.environ[session_prepare.TIMEOUT_VARIABLE]

    window = session_tmux.open_window(
        directory=session_dir, command=command, window_name=_window_name(args), environment=environment,
        repo=bkf_store.repo_identity(directory), size=args.size, attach=not args.no_attach,
    )

    if prompt is not None:
        sent_log.record("launch", prompt, store)

    closes = session_tmux.close_caller_later(os.environ) if args.handoff else None
    if args.json:
        print(json.dumps({
            "session": window.session,
            "window": window.window_id,
            "pane": session_tmux.pane_of_window(window.window_id, environ=os.environ),
            "worktree": worktree["path"] if worktree else None,
            "branch": worktree["branch"] if worktree else None,
            "needs_attach": window.needs_attach,
            "caller_closes": closes,
        }, ensure_ascii=False, sort_keys=True))
    else:
        print(f"{window.session}:{window.window_id}")
        if window.needs_attach:
            print("attach with: " + session_tmux._attach_command(os.environ, window.session, control=False))
    if closes is not None and not args.json:
        print(handoff_line(closes))
    return 0


def _caller_has_remote_control() -> bool:
    pid = os.environ.get(AGENT_PID_ENV)
    if not pid:
        return False
    try:
        record = json.loads((session_number.SESSIONS_DIR / f"{pid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(record, dict) and bool(record.get("bridgeSessionId"))


def handoff_line(closes: bool) -> str:
    if closes:
        return (f"handoff: this session closes in {session_tmux.CALLER_CLOSE_DELAY} s. "
                "The new session has the task: end your turn now, without a message.")
    return ("handoff: this session cannot close itself (it is not an agent session in tmux). "
            "The new session has the task: end your turn now, without a message.")


def _read_prompt(path: str | None) -> str | None:
    if path is None:
        return None
    if path == "-":
        return sys.stdin.read()
    if not os.path.isfile(path):
        raise Refusal(f"no prompt file: {path}")
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise Refusal(f"cannot read the prompt file {path}: {exc}") from None


def _one_line(text: str) -> str:
    return " ".join(text.splitlines()).strip()


def _title(args: argparse.Namespace, prompt_text: str | None) -> str:
    first = ""
    if prompt_text:
        first = next((line.strip()[:TITLE_LIMIT] for line in prompt_text.splitlines() if line.strip()), "")
    for candidate in (args.title, args.window, args.name, first):
        if candidate and _one_line(candidate):
            return _one_line(candidate)
    return FALLBACK_TITLE


def _window_name(args: argparse.Namespace) -> str | None:
    if args.window:
        return args.window
    return _one_line(args.title or "") or None


def _worktree_mode(args: argparse.Namespace, directory: str) -> str:
    mode = args.worktree or ("auto" if args.handoff else "none")
    if mode != "auto":
        return mode
    main = bkf_store.git_repo(directory)
    return "new" if main is not None and main == bkf_store.checkout_root(directory) else "none"


def _worktree(directory: str, title: str) -> dict[str, Any]:
    if bkf_store.git_repo(directory) is None:
        raise Refusal("--worktree new needs a git repository")
    prepared = session_worktree.prepare(bkf_store.repo_identity(directory), title)
    return {"path": prepared.path, "branch": prepared.branch}


def _composing(args: argparse.Namespace) -> bool:
    return any(_given(getattr(args, name)) for name in ("mode", "role", "other"))


def _compose(args: argparse.Namespace, text: str | None) -> str:
    prefix = MODE_PREFIXES[args.mode or "free"]
    body = (text or "").strip()
    if args.title is not None:
        first, newline, rest = body.partition("\n")
        if args.title.strip() and first.strip() == args.title.strip():
            body = rest.strip() if newline else ""
    sections = []
    if args.title is not None:
        sections.append(f"{prefix}Task: {args.title}")
    elif not body:
        raise Usage("nothing to compose: give --title or a prompt")
    if body:
        sections.append(body if args.title is not None else prefix + body)
    sections.append(_role_line(args))
    return "\n\n".join(sections) + "\n"


def _role_line(args: argparse.Namespace) -> str:
    if args.other is None:
        return "Review: no separate review was requested."
    if (args.role or "implementer") == "reviewer":
        return (f"You are the reviewer. Implementer: {args.other}: "
                "send the implementation to it and review its result.")
    return f"Reviewer: {args.other}, independent of this session."


def _with_reply_line(text: str, pane: str) -> str:
    line = f"Reply to the session that opened this one with: bkf send --to {pane} - (the text on standard input)"
    return text.rstrip("\n") + "\n\n" + line + "\n"


def _prompt_path(args: argparse.Namespace, text: str | None, *, reply: bool) -> str | None:
    if text is None:
        return None
    if args.prompt_file != "-" and not _composing(args) and not reply:
        return os.path.abspath(args.prompt_file)
    descriptor, path = tempfile.mkstemp(prefix="bkf-launch-", suffix=".md")
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)
    return path


def bkf_command(*arguments: str) -> str:
    cli = str(Path(__file__).resolve().with_name("bkf_cli.py"))
    return " ".join(shlex.quote(word) for word in (sys.executable, cli, *arguments))


def _prepare_command(directory: str) -> str:
    return bkf_command("prepare", "--dir", directory)


def _command(args: argparse.Namespace, prompt_path: str | None, notice: str | None = None) -> str:
    quote = shlex.quote
    if args.agent == "claude":
        parts = [bkf_command("hand")]
        if args.name is not None:
            parts += ["--name", quote(args.name)]
        if args.permission_mode is not None:
            parts += ["--permission-mode", quote(args.permission_mode)]
        if args.remote_control:
            parts += ["--remote-control"]
        if args.model is not None:
            parts += ["--model", quote(args.model)]
        if args.effort is not None:
            parts += ["--effort", quote(args.effort)]
    elif args.agent == "agy":
        parts = ["agy"]
        if args.remote_control:
            parts += ["--remote-control"]
        if args.model is not None:
            parts += ["--model", quote(args.model)]
        if args.effort is not None:
            parts += ["--effort", quote(args.effort)]
    else:
        parts = ["codex"]
        if args.model is not None:
            parts += ["-m", quote(args.model)]
        if args.effort is not None:
            parts += ["-c", quote(f'model_reasoning_effort="{args.effort}"')]
    flag = ""
    if args.agent == "agy":
        flag = "-i="
    elif args.agent == "claude" and args.remote_control:
        flag = "-- "
    if notice is None:
        if prompt_path is not None:
            parts.append(f'{flag}"$(cat {quote(prompt_path)})"')
        return " ".join(parts)
    agent = " ".join(parts)
    plain = agent if prompt_path is None else f'{agent} {flag}"$(cat {quote(prompt_path)})"'
    if prompt_path is None:
        message = f'{flag}"$(cat {quote(notice)})"'
    else:
        message = f'{flag}"$(cat {quote(prompt_path)})\n\n$(cat {quote(notice)})"'
    return f"if [ -f {quote(notice)} ]; then {agent} {message}; else {plain}; fi"


if __name__ == "__main__":
    raise SystemExit(main())
