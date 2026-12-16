from __future__ import annotations

import os
import re

from agent_modes import _without_heredoc_bodies
from launch_guard import agy_tool_call, command_segments, is_agy, program

CHANGING = ("enter", "wait", "verify", "land", "fail", "leave")
READ_ONLY_ARGS = {"status", "-h", "--help"}
DURATION = re.compile(r"\d+(\.\d+)?[smhd]?")
PYTHON = re.compile(r"python[\d.]*")
SUBSTITUTION = re.compile(r"\$\(([^()]*)\)|`([^`]*)`")
REASON = (
    "A delegated agent or subagent does not merge: bkf merge enter, wait, verify, land, fail and leave belong to the main agent, "
    "which runs the merge flow of its own window. Finish the work, and tell the main agent it is ready."
)


def _is_agy_subagent(data: dict) -> bool:
    root = data.get("rootConversationId")
    conv = data.get("conversationId")
    return isinstance(root, str) and bool(root) and isinstance(conv, str) and root != conv


def _is_changing(args: list[str]) -> bool:
    return bool(args) and args[0] == "merge" and (len(args) < 2 or args[1] not in READ_ONLY_ARGS)


def _runs_changing_merge(words: list[str]) -> bool:
    found = program(words)
    if found is None:
        return False
    name, args = found
    if name == "bkf":
        return _is_changing(args)
    if name == "timeout":
        for index, arg in enumerate(args):
            if DURATION.fullmatch(arg):
                return _runs_changing_merge(args[index + 1:])
        return False
    if PYTHON.fullmatch(name):
        for index, arg in enumerate(args):
            if not arg.startswith("-"):
                return os.path.basename(arg) == "bkf_cli.py" and _is_changing(args[index + 1:])
    return False


def _commands(command: str) -> list[tuple[list[str], str]]:
    text = _without_heredoc_bodies(command)
    segments = command_segments(text)
    for match in SUBSTITUTION.finditer(text):
        inner = next(group for group in match.groups() if group is not None)
        segments.extend(command_segments(inner))
    return segments


def check(data: dict) -> dict | None:
    agy = is_agy(data)
    if agy:
        if not os.environ.get("BKF_DELEGATED") and not _is_agy_subagent(data):
            return None
        call = agy_tool_call(data)
        if call is None or call[0] != "run_command":
            return None
        command = call[1].get("CommandLine")
    else:
        if data.get("tool_name") != "Bash":
            return None
        if not os.environ.get("BKF_DELEGATED"):
            return None
        tool_input = data.get("tool_input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not command.strip():
        return None
    if not any(_runs_changing_merge(words) for words, _ in _commands(command)):
        return None
    if agy:
        return {"decision": "deny", "reason": REASON}
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": REASON,
    }}
