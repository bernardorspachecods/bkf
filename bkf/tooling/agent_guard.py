from __future__ import annotations

REASON = (
    "Launch every agent with run_in_background: false, so its report comes back as this call's result and no "
    "notification wakes you midway. Make your own edits before launching, not while agents run. To run agents in "
    "parallel, launch them all in one response."
)


def check(data: dict) -> dict | None:
    if data.get("tool_name") not in ("Agent", "Task"):
        return None
    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict):
        tool_input = {}
    if tool_input.get("isolation") == "remote":
        return None
    if tool_input.get("run_in_background") is False:
        return None
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": REASON,
    }}
