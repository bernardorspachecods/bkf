from __future__ import annotations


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
        "permissionDecision": "allow",
        "updatedInput": {**tool_input, "run_in_background": False},
    }}
