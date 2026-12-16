from __future__ import annotations

import json
import os
import re
import shlex
import time
from pathlib import Path

from hook_events import _prune, _state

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
    "Another `bkf unit launch` with the same agent, model and effort started seconds ago and is already running. "
    "Put the briefs not in that call together in one new call, or launch with another model or effort."
)
LAUNCH_VALUE_OPTIONS = {"--model", "--effort", "--dir", "--unit"}
LAUNCH_FLAGS = {"--fresh"}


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


HEREDOC = re.compile(r"<<(-?)\s*(['\"]?)(\w+)\2")


def _heredocs(line: str, quote: str | None) -> tuple[list[re.Match], str | None]:
    found = []
    index = 0
    while index < len(line):
        char = line[index]
        if quote == "'":
            if char == "'":
                quote = None
        elif char == "\\":
            index += 1
        elif quote == '"':
            if char == '"':
                quote = None
        elif char == "#" and (index == 0 or line[index - 1] in " \t;&|()"):
            break
        elif char in "'\"":
            quote = char
        elif line.startswith("<<<", index):
            index += 3
            continue
        elif line.startswith("<<", index):
            match = HEREDOC.match(line, index)
            if match:
                found.append(match)
                index = match.end()
                continue
        index += 1
    return found, quote


def _without_heredoc_bodies(command: str) -> str:
    kept: list[str] = []
    endings: list[tuple[str, bool]] = []
    quote: str | None = None
    for line in command.split("\n"):
        if endings:
            delimiter, dash = endings[0]
            if (line.lstrip("\t") if dash else line) == delimiter:
                del endings[0]
            continue
        kept.append(line)
        found, quote = _heredocs(line, quote)
        endings.extend((match.group(3), match.group(1) == "-") for match in found)
    return "\n".join(kept)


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


def _expand_shell_strings(segments: list[tuple[list[str], str]]) -> list[tuple[list[str], str]]:
    expanded = list(segments)
    for words, outer in segments:
        for position, word in enumerate(words):
            code = None
            if SHELL_CODE_FLAG.fullmatch(word) and position + 1 < len(words) and any(os.path.basename(w) in SHELLS for w in words[:position]):
                code = words[position + 1]
            elif word == "eval" and position + 1 < len(words):
                code = " ".join(words[position + 1:])
            if code:
                inner = _segments(code)
                if outer == "&" and inner:
                    inner[-1] = (inner[-1][0], "&")
                expanded.extend(inner)
    return expanded


def command_segments(command: str) -> list[tuple[list[str], str]]:
    return _expand_shell_strings(_segments(_without_heredoc_bodies(command)))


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


def _launch_words(words: list[str]) -> list[str]:
    return program(words)[1][2:]


def _launch_signature(words: list[str]) -> list[str | None]:
    values: dict[str, str | None] = {"--model": None, "--effort": None}
    positional: list[str] = []
    rest = _launch_words(words)
    index = 0
    while index < len(rest):
        word = rest[index]
        index += 1
        name, equals, inline = word.partition("=")
        if name in LAUNCH_VALUE_OPTIONS:
            if equals:
                value = inline
            else:
                value = rest[index] if index < len(rest) else None
                index += 1
            if name in values:
                values[name] = value
        elif word not in LAUNCH_FLAGS:
            positional.append(word)
    agent = positional[0] if positional else None
    return [agent, values["--model"], values["--effort"]]


def _deny(reason: str, agy: bool) -> dict:
    if agy:
        return {"decision": "deny", "reason": reason}
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}


def _previous_launch(state_path: Path) -> tuple[float, list | None] | None:
    try:
        if not state_path.exists():
            return None
        value = json.loads(state_path.read_text(encoding="utf-8"))
        if type(value) in (int, float):
            return float(value), None
        if isinstance(value, dict):
            when, signature = value.get("time"), value.get("signature")
            if type(when) in (int, float) and isinstance(signature, list) and len(signature) == 3:
                return float(when), signature
    except (OSError, UnicodeError, ValueError, OverflowError):
        return None
    return None


def _check_window(data: dict, agy: bool, state_dir: Path | None, signature: list) -> dict | None:
    session_id = data.get("conversationId" if agy else "session_id", "")
    if not isinstance(session_id, str) or not session_id.strip():
        return None
    state_path = _state(session_id, "launch", state_dir)
    now = time.time()
    previous = _previous_launch(state_path)
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps({"time": now, "signature": signature}), encoding="utf-8")
        _prune(state_path.parent)
    except OSError:
        return None
    if (
        previous is not None
        and previous[1] is not None
        and previous[1] == signature
        and now - previous[0] < LAUNCH_WINDOW
    ):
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
    segments = command_segments(command)
    launches = [(index, kind) for index, (words, _) in enumerate(segments) if (kind := _launch(words)) is not None]
    if not launches:
        return None
    by_hand = len(launches) > 1
    for index, _ in launches:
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
    if launches[0][1] != "bkf":
        return None
    signature = _launch_signature(segments[launches[0][0]][0])
    return _check_window(data, agy, state_dir, signature)
