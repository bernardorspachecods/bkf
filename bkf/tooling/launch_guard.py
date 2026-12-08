from __future__ import annotations

import os
import re
import shlex
import time
from pathlib import Path

from hook_events import _prune, _state

WRAPPERS = {"bash", "sh", "zsh", "env", "nohup", "time", "exec", "command", "setsid"}
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
SEPARATORS = {"&&", "||", ";", "|", "&", "\n"}
OPENERS = {"do", "then", "else", "elif", "if", "while", "until", "!", "{", "(", "time"}
LOOPS = {"for", "while", "until", "select"}
FANOUT = {"xargs", "parallel"}
SHELLS = {"bash", "sh", "zsh"}
HELP = {"-h", "--help"}
REASON = (
    "Launch it with run_in_background: true so the state is visible in the session. "
    "A call that starts `bkf unit launch` or `codex exec` must not run in the foreground, "
    "must not be backgrounded by hand (nohup, a trailing &, a subshell), must not sit in a loop, "
    "xargs or parallel, and must start one launcher only: put every brief of a wave in that one "
    "`bkf unit launch` call, which runs them in parallel, never one call per brief."
)
AGY_REASON = (
    "Launch it with WaitMsBeforeAsync: 500 (not IsDaemon: true) so the state is visible in the session. "
    "A call that starts `bkf unit launch` or `codex exec` must not wait in the foreground, "
    "must not use IsDaemon: true, must not be backgrounded by hand (nohup, a trailing &, a subshell), "
    "must not sit in a loop, xargs or parallel, and must start one launcher only: put every brief of a wave "
    "in that one `bkf unit launch` call, which runs them in parallel, never one call per brief."
)
LAUNCH_WINDOW = 3.0
SPLIT_REASON = (
    "Another `bkf unit launch` of this session started seconds ago and is already running. "
    "A wave is one call with every brief (`bkf unit launch agy <brief> <brief> ...`), "
    "so put the briefs not in that call together in one new call."
)


def is_agy(data: dict) -> bool:
    return "hookEventName" in data or "conversationId" in data or "toolCall" in data


def agy_tool_call(data: dict) -> tuple[str, dict] | None:
    tool_call = data.get("toolCall")
    if not isinstance(tool_call, dict):
        return None
    name = tool_call.get("name")
    args = tool_call.get("args")
    if not isinstance(name, str) or not isinstance(args, dict):
        return None
    return name, args


HEREDOC = re.compile(r"<<-?\s*(?:'([^']+)'|\"([^\"]+)\"|([A-Za-z_][A-Za-z0-9_]*))")


def _without_heredoc_bodies(command: str) -> str:
    kept: list[str] = []
    ending: str | None = None
    for line in command.split("\n"):
        if ending is not None:
            if line.strip() == ending:
                ending = None
            continue
        kept.append(line)
        match = HEREDOC.search(line)
        if match:
            ending = next(group for group in match.groups() if group)
    return "\n".join(kept)


def _segments(command: str) -> list[tuple[list[str], str]]:
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        lexer.commenters = ""
        words = list(lexer)
    except ValueError:
        return []
    segments: list[tuple[list[str], str]] = []
    current: list[str] = []
    for word in words:
        if word and set(word) <= set(";&|") and word in SEPARATORS | {";;", "|&"}:
            segments.append((current, word))
            current = []
        else:
            current.append(word)
    segments.append((current, ""))
    return segments


def _program(words: list[str]) -> tuple[str, list[str]] | None:
    rest = list(words)
    while rest:
        head = rest[0]
        stripped = head.lstrip("({")
        if stripped != head:
            rest = ([stripped] if stripped else []) + rest[1:]
        elif head in OPENERS:
            rest = rest[1:]
        elif ASSIGNMENT.match(head):
            rest = rest[1:]
        elif os.path.basename(head) in WRAPPERS:
            rest = rest[1:]
            while rest and rest[0].startswith("-"):
                rest = rest[1:]
        else:
            return os.path.basename(head), rest[1:]
    return None


def _expand_shell_strings(segments: list[tuple[list[str], str]]) -> list[tuple[list[str], str]]:
    expanded = list(segments)
    for words, outer in segments:
        for position, word in enumerate(words):
            code = None
            if word == "-c" and position + 1 < len(words) and any(os.path.basename(w) in SHELLS for w in words[:position]):
                code = words[position + 1]
            elif word == "eval" and position + 1 < len(words):
                code = " ".join(words[position + 1:])
            if code:
                for line in code.replace("\\\n", " ").split("\n"):
                    inner = _segments(line)
                    if outer == "&" and inner:
                        inner[-1] = (inner[-1][0], "&")
                    expanded.extend(inner)
    return expanded


def _fanout_launch(args: list[str]) -> bool:
    for index, arg in enumerate(args):
        base = os.path.basename(arg)
        if arg == "codex":
            return True
        if base == "bkf" and args[index + 1 : index + 3] == ["unit", "launch"]:
            return True
    return False


def _launch(words: list[str]) -> str | None:
    found = _program(words)
    if found is None:
        return None
    name, args = found
    if HELP & set(args):
        return None
    if name == "codex":
        return "codex" if args and args[0] == "exec" else None
    if name == "bkf":
        return "bkf" if args[:2] == ["unit", "launch"] else None
    if name in FANOUT:
        return "fanout" if _fanout_launch(args) else None
    return None


def _deny(reason: str, agy: bool) -> dict:
    if agy:
        return {"decision": "deny", "reason": reason}
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}


def _check_window(data: dict, agy: bool, state_dir: Path | None) -> dict | None:
    session_id = data.get("conversationId" if agy else "session_id", "")
    if not isinstance(session_id, str) or not session_id.strip():
        return None
    state_path = _state(session_id, "launch", state_dir)
    now = time.time()
    previous: float | None = None
    try:
        if state_path.exists():
            previous = float(state_path.read_text(encoding="utf-8").strip())
    except (OSError, UnicodeError, ValueError):
        previous = None
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(f"{now}\n", encoding="utf-8")
        _prune(state_path.parent)
    except OSError:
        return None
    if previous is not None and now - previous < LAUNCH_WINDOW:
        return _deny(SPLIT_REASON, agy)
    return None


def check(data: dict, state_dir: Path | None = None) -> dict | None:
    agy = is_agy(data)
    if agy:
        call = agy_tool_call(data)
        if call is None or call[0] != "run_command":
            return None
        tool_input = call[1]
        command = tool_input.get("CommandLine")
    else:
        if data.get("tool_name") != "Bash":
            return None
        tool_input = data.get("tool_input")
        if not isinstance(tool_input, dict):
            return None
        command = tool_input.get("command")
    if not isinstance(command, str) or not command.strip():
        return None
    segments: list[tuple[list[str], str]] = []
    for line in _without_heredoc_bodies(command).replace("\\\n", " ").split("\n"):
        segments.extend(_segments(line))
    segments = _expand_shell_strings(segments)
    launches = [(index, kind) for index, (words, _) in enumerate(segments) if (kind := _launch(words)) is not None]
    if not launches:
        return None
    by_hand = len(launches) > 1
    for index, _ in launches:
        words, separator = segments[index]
        if "nohup" in [os.path.basename(word) for word in words[:3]] or separator == "&":
            by_hand = True
        program = _program(words)
        if program is not None and program[0] in FANOUT:
            by_hand = True
    if any(words and words[0] in LOOPS for words, _ in segments):
        by_hand = True
    if agy:
        wait_ms = tool_input.get("WaitMsBeforeAsync")
        allowed = tool_input.get("IsDaemon") is not True and type(wait_ms) is int and wait_ms <= 1000 and not by_hand
        if not allowed:
            return _deny(AGY_REASON, True)
    else:
        if not (tool_input.get("run_in_background") is True and not by_hand):
            return _deny(REASON, False)
    if launches[0][1] != "bkf":
        return None
    return _check_window(data, agy, state_dir)
