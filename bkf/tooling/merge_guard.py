"""Keep subagents out of the merge queue: only the main agent enters, waits, verifies, lands, fails or leaves.

Claude's subagents share the window of the main agent, and their Bash calls carry an `agent_id`; the main agent's
do not. A subagent that runs `bkf merge` would act on the window's task, so the call is denied with the reason.
The check is a pattern over the command text, so a shell form cannot hide a call (`bash -lc`, a subshell, `timeout`,
a command substitution, a backquote). It may deny a mention such as `echo bkf merge land`: a subagent does not need
to print that. `bkf merge status` only reads the queue and is allowed.
"""

from __future__ import annotations

import re

from launch_guard import _without_heredoc_bodies

# The `bkf merge` subcommands that change the queue or the task (status only reads them).
CHANGING = ("enter", "wait", "verify", "land", "fail", "leave")
# `bkf`, optionally with a folder, then merge and a changing subcommand as a word; the call starts at a word edge.
CHANGING_CALL = re.compile(
    r"(?<![\w.-])(?:[\w.~-]*/)*bkf\s+merge\s+(?:" + "|".join(CHANGING) + r")(?![\w-])"
)
REASON = (
    "A subagent does not merge: bkf merge enter, wait, verify, land, fail and leave belong to the main agent, "
    "which runs the merge flow of its own window. Finish the work, and tell the main agent it is ready."
)


def check(data: dict) -> dict | None:
    """Return the PreToolUse deny payload for a subagent's Bash call that runs a changing `bkf merge` subcommand."""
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
