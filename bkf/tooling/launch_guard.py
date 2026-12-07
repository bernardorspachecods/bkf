from __future__ import annotations

import os
import re
import shlex

LAUNCHERS = {
    "delegate-run.sh": None,
}
WRAPPERS = {"bash", "sh", "zsh", "env", "nohup", "time", "exec", "command", "setsid"}
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
SEPARATORS = {"&&", "||", ";", "|", "&", "\n"}
OPENERS = {"do", "then", "else", "elif", "if", "while", "until", "!", "{", "(", "time"}
LOOPS = {"for", "while", "until", "select"}
FANOUT = {"xargs", "parallel"}
SHELLS = {"bash", "sh", "zsh"}
REASON = (
    "Launch it with run_in_background: true so the state is visible in the session. "
    "A call that starts a run script, `bkf unit launch`, or `codex exec`, must not run in the foreground, "
    "must not be backgrounded by hand (nohup, a trailing &, a subshell), must not sit in a loop, "
    "xargs or parallel, and must start only one run: use one Bash call per run, "
    "several in the same response for runs in parallel."
)
AGY_REASON = (
    "Launch it with WaitMsBeforeAsync: 500 (not IsDaemon: true) so the state is visible in the session. "
    "A call that starts a run script, `bkf unit launch`, or `codex exec`, must not wait in the foreground, "
    "must not use IsDaemon: true, must not be backgrounded by hand (nohup, a trailing &, a subshell), "
    "must not sit in a loop, xargs or parallel, and must start only one run: use one run_command call per run, "
    "several in the same response for runs in parallel."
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
        if base in LAUNCHERS or arg == "codex":
            return True
        if base == "bkf" and args[index + 1 : index + 3] == ["unit", "launch"]:
            return True
        if base == "plan-unit.sh" and args[index + 1 : index + 2] == ["launch"]:
            return True
    return False


def _launch(words: list[str]) -> bool:
    found = _program(words)
    if found is None:
        return False
    name, args = found
    if name == "codex":
        return bool(args) and args[0] == "exec"
    if name == "bkf":
        return args[:2] == ["unit", "launch"]
    if name == "plan-unit.sh":
        return args[:1] == ["launch"]
    if name in FANOUT:
        return _fanout_launch(args)
    if name not in LAUNCHERS:
        return False
    allowed = LAUNCHERS[name]
    return allowed is None or bool(args and args[0] in allowed)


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
    segments: list[tuple[list[str], str]] = []
    for line in _without_heredoc_bodies(command).replace("\\\n", " ").split("\n"):
        segments.extend(_segments(line))
    segments = _expand_shell_strings(segments)
    launches = [index for index, (words, _) in enumerate(segments) if _launch(words)]
    if not launches:
        return None
    by_hand = len(launches) > 1
    for index in launches:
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
        if tool_input.get("IsDaemon") is not True and type(wait_ms) is int and wait_ms <= 1000 and not by_hand:
            return None
        return {"decision": "deny", "reason": AGY_REASON}
    if tool_input.get("run_in_background") is True and not by_hand:
        return None
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": REASON,
    }}
