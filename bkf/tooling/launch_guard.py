from __future__ import annotations

import os
import re
import shlex
from collections.abc import Iterator

from agent_modes import _without_heredoc_bodies, expansions

WRAPPERS = {"bash", "sh", "zsh", "env", "nohup", "time", "exec", "command", "setsid", "uvx"}
UV_VALUE_OPTIONS = {"--from", "--with", "--python", "-p", "--project", "--directory", "--env-file"}
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
SEPARATORS = {"&&", "||", ";", "|", "&", "\n"}
OPENERS = {"do", "then", "else", "elif", "if", "while", "until", "!", "{", "(", "time"}
LOOPS = {"for", "while", "until", "select"}
FANOUT = {"xargs", "parallel"}
SHELLS = {"bash", "sh", "zsh"}
SHELL_CODE_FLAG = re.compile(r"-[A-Za-z]*c[A-Za-z]*")
HELP = {"-h", "--help"}
REASON = (
    "Launch it with run_in_background: true so the state is visible in the session. "
    "A call that starts `bkf unit launch` or `codex exec` must not run in the foreground, "
    "must not be backgrounded by hand (nohup, a trailing &, a subshell), must not sit in a loop, "
    "xargs or parallel, and must start one launcher only: give each brief of a wave a call of its own, "
    "with --wave, so that each unit wakes you when it ends."
)
AGY_REASON = (
    "Launch it with WaitMsBeforeAsync: 500 (not IsDaemon: true) so the state is visible in the session. "
    "A call that starts `bkf unit launch` or `codex exec` must not wait in the foreground, "
    "must not use IsDaemon: true, must not be backgrounded by hand (nohup, a trailing &, a subshell), "
    "must not sit in a loop, xargs or parallel, and must start one launcher only: give each brief of a wave "
    "a call of its own, with --wave, so that each unit wakes you when it ends."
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


FD_DUPLICATION = re.compile(r"\d*[<>]&(?:\d+-?|-)")
OUTPUT_TO_FILE = re.compile(r"&>>?|>&(?=\s*[^\s\d-])")


PARAMETER_EXPANSION = re.compile(r"\$\{[^{}]*\}")


def _without_redirections(command: str) -> str:
    return OUTPUT_TO_FILE.sub(">", FD_DUPLICATION.sub(" ", PARAMETER_EXPANSION.sub("$_", command)))


def _words(command: str) -> list[str]:
    lexer = shlex.shlex(_without_redirections(command), posix=True, punctuation_chars=";&|\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    words: list[str] = []
    for word in lexer:
        if "\n" in word and set(word) <= set(";&|\n"):
            words.extend(part for part in (word.replace("\n", ""), "\n") if part)
        else:
            words.append(word)
    return words


def _segments(command: str) -> list[tuple[list[str], str]]:
    command = command.replace("\\\n", " ")
    try:
        words = _words(command)
    except ValueError:
        return [segment for line in command.split("\n") for segment in _line_segments(line)]
    return _split(words)


def _line_segments(line: str) -> list[tuple[list[str], str]]:
    try:
        return _split(_words(line))
    except ValueError:
        return []


def _split(words: list[str]) -> list[tuple[list[str], str]]:
    segments: list[tuple[list[str], str]] = []
    current: list[str] = []
    for word in words:
        if word and set(word) <= set(";&|\n") and word in SEPARATORS | {";;", "|&"}:
            segments.append((_closed(current), word))
            current = []
        else:
            current.append(word)
    segments.append((_closed(current), ""))
    return segments


def _closed(words: list[str]) -> list[str]:
    if not words:
        return words
    last = words[-1].rstrip(")}")
    return words[:-1] + ([last] if last else [])


TIMEOUTS = {"timeout", "gtimeout"}
TIMEOUT_VALUE_OPTIONS = {"-k", "--kill-after", "-s", "--signal"}


def program_inside_timeout(words: list[str]) -> tuple[str, list[str]] | None:
    found = program(words)
    while found is not None and found[0] in TIMEOUTS:
        rest = found[1]
        while rest and rest[0].startswith("-"):
            if rest[0] == "--":
                rest = rest[1:]
                break
            rest = rest[2:] if rest[0] in TIMEOUT_VALUE_OPTIONS else rest[1:]
        found = program(rest[1:])
    return found


def program(words: list[str]) -> tuple[str, list[str]] | None:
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
        elif os.path.basename(head) == "uv" and rest[1:2] == ["run"]:
            rest = rest[2:]
            while rest and rest[0].startswith("-"):
                rest = rest[2:] if rest[0] in UV_VALUE_OPTIONS else rest[1:]
        elif os.path.basename(head) in WRAPPERS:
            rest = rest[1:]
            while rest and rest[0].startswith("-"):
                rest = rest[2:] if rest[0] in UV_VALUE_OPTIONS else rest[1:]
        else:
            return os.path.basename(head).split("@", 1)[0], rest[1:]
    return None


def shell_strings(words: list[str]) -> Iterator[str]:
    for position, word in enumerate(words):
        code = None
        if SHELL_CODE_FLAG.fullmatch(word) and position + 1 < len(words) and any(os.path.basename(w) in SHELLS for w in words[:position]):
            code = words[position + 1]
        elif word == "eval" and position + 1 < len(words):
            code = " ".join(words[position + 1:])
        if code:
            yield code


def _expand_shell_strings(segments: list[tuple[list[str], str]]) -> list[tuple[list[str], str]]:
    expanded = list(segments)
    for words, outer in segments:
        for code in shell_strings(words):
            inner = _segments(code)
            if outer == "&" and inner:
                inner[-1] = (inner[-1][0], "&")
            expanded.extend(inner)
    return expanded


def top_segments(command: str) -> list[tuple[list[str], str]]:
    return _segments(_without_heredoc_bodies(command))


def command_segments(command: str) -> list[tuple[list[str], str]]:
    segments = _expand_shell_strings(top_segments(command))
    for inner in expansions(command):
        segments.extend(command_segments(inner))
    return segments


def _fanout_launch(args: list[str]) -> bool:
    for index, arg in enumerate(args):
        base = os.path.basename(arg)
        if arg == "codex":
            return True
        if base == "bkf" and args[index + 1 : index + 3] == ["unit", "launch"]:
            return True
    return False


def _launch(words: list[str]) -> str | None:
    found = program(words)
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


def _ask(reason: str, agy: bool) -> dict:
    if agy:
        return {"decision": "force_ask", "reason": reason}
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "ask",
        "permissionDecisionReason": reason,
    }}


def check(data: dict) -> dict | None:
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
    segments = command_segments(command)
    launches = [index for index, (words, _) in enumerate(segments) if _launch(words) is not None]
    if not launches:
        return None
    by_hand = len(launches) > 1
    for index in launches:
        words, separator = segments[index]
        if "nohup" in [os.path.basename(word) for word in words[:3]] or separator == "&":
            by_hand = True
        found = program(words)
        if found is not None and found[0] in FANOUT:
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
    return None
