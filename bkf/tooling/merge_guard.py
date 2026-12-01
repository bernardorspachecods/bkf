from __future__ import annotations

import re

from launch_guard import _without_heredoc_bodies

CHANGING = ("enter", "wait", "verify", "land", "fail", "leave")
CHANGING_CALL = re.compile(
    r"(?<![\w.-])(?:[\w.~-]*/)*bkf\s+merge\s+(?:" + "|".join(CHANGING) + r")(?![\w-])"
)
REASON = (
    "A subagent does not merge: bkf merge enter, wait, verify, land, fail and leave belong to the main agent, "
    "which runs the merge flow of its own window. Finish the work, and tell the main agent it is ready."
)


def check(data: dict) -> dict | None:
    if data.get("tool_name") != "Bash" or data.get("agent_id") is None:
        return None
    tool_input = data.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not command.strip():
        return None
    text = _without_heredoc_bodies(command).replace("\\\n", " ")
    if not CHANGING_CALL.search(text):
        return None
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": REASON,
    }}
