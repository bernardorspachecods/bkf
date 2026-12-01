"""Keep subagents from waiting with Monitor: a subagent may follow a log or read a web socket, not wait on a command.

Claude's subagents carry an `agent_id` on their tool calls; the main agent's do not. A subagent's Monitor call that
has a `command` is allowed only when it follows a log: a `tail` with -f or -F that does not sleep and does not follow
/dev/null. A call with no `command` reads a web socket and is allowed. The main agent's Monitor is never checked.
"""

from __future__ import annotations

import re

# A `tail` and its arguments, up to the next pipe, separator or background mark.
TAIL = re.compile(r"(?<![\w./-])tail(?=\s)([^;&|\n]*)")
FOLLOW_FLAG = re.compile(r"\s-[A-Za-z]*[fF](?![\w-])")
NULL_FILE = re.compile(r"\s/dev/null(?![\w/-])")
SLEEP = re.compile(r"(?<![\w.-])sleep(?![\w-])")
REASON = (
    "Monitor does not block: waiting with it costs one request every few seconds. To wait for a command that takes "
    "more than 3 minutes, run it with run_in_background: true and end it with `; echo $? > FILE`, with FILE a new "
    "path. Then run this in the foreground, with timeout 180000, and repeat it while it prints `waiting`: "
    "`for i in {1..85}; do [ -f FILE ] && break; sleep 2; done; cat FILE 2>/dev/null || echo waiting`. "
    "Do not poll in any other way."
)


def _follows_log(command: str) -> bool:
    if SLEEP.search(command):
        return False
    return any(
        FOLLOW_FLAG.search(match.group(1)) and not NULL_FILE.search(match.group(1))
        for match in TAIL.finditer(command)
    )


def check(data: dict) -> dict | None:
    """Return the PreToolUse deny payload for a subagent's Monitor call that waits instead of following a log."""
    if data.get("tool_name") != "Monitor" or data.get("agent_id") is None:
        return None
    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict) or "command" not in tool_input:
        return None
    command = tool_input["command"]
    if isinstance(command, str) and command.strip() and _follows_log(command):
        return None
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": REASON,
    }}
