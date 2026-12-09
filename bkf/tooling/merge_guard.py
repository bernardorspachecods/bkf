from __future__ import annotations

import os
import re

from launch_guard import _without_heredoc_bodies, agy_tool_call, is_agy

CHANGING = ("enter", "wait", "verify", "land", "fail", "leave")
CHANGING_CALL = re.compile(
    r"(?<![\w.-])(?:[\w.~-]*/)*bkf\s+merge\s+(?:" + "|".join(CHANGING) + r")(?![\w-])"
)
REASON = (
    "A subagent does not merge: bkf merge enter, wait, verify, land, fail and leave belong to the main agent, "
    "which runs the merge flow of its own window. Finish the work, and tell the main agent it is ready."
)


def _is_agy_subagent(data: dict) -> bool:
    root = data.get("rootConversationId")
    conv = data.get("conversationId")
    return isinstance(root, str) and bool(root) and isinstance(conv, str) and root != conv


def check(data: dict) -> dict | None:
    agy = is_agy(data)
    if agy:
        if data.get("agent_id") is None and not os.environ.get("BKF_DELEGATED") and not _is_agy_subagent(data):
            return None
        call = agy_tool_call(data)
        if call is None or call[0] != "run_command":
            return None
        command = call[1].get("CommandLine")
    else:
        if data.get("tool_name") != "Bash":
            return None
        if data.get("agent_id") is None and not os.environ.get("BKF_DELEGATED"):
            return None
        tool_input = data.get("tool_input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not command.strip():
        return None
    text = _without_heredoc_bodies(command).replace("\\\n", " ")
    if not CHANGING_CALL.search(text):
        return None
    if agy:
        return {"decision": "deny", "reason": REASON}
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": REASON,
    }}
