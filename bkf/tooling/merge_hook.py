from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from typing import TextIO

import agent_modes
import bkf_store
import merge_git
import merge_store
import session_tmux

BY_HAND = (
    "You merged {target} by hand. If this work needs something that landed there, carry on. If the work is done, stop "
    "here and run `bkf merge` now: it takes your place in the queue and merges {target} once, on your turn."
)


def run(environ: Mapping[str, str] | None = None, stream: TextIO | None = None) -> int:
    env = os.environ if environ is None else environ
    _read_input(stream)
    try:
        if session_tmux.pane_of(env) is None:
            return 0
        window = session_tmux.where(env).window_id
        merge_store.touch_from_hook(bkf_store.store_dir(env), window, env)
    except Exception:
        pass
    return 0


def _read_input(stream: TextIO | None) -> None:
    try:
        json.loads((sys.stdin if stream is None else stream).read())
    except Exception:
        return


def hint(data: dict) -> dict | None:
    tool_input = data.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if (data.get("hook_event_name") != "PostToolUse" or data.get("tool_name") != "Bash" or not isinstance(command, str)
            or os.environ.get("BKF_DELEGATED")):
        return None
    merged = [args for script in (command, *agent_modes.expansions(command))
              for name, args in agent_modes.git_invocations(script) or [] if name == "merge"]
    folder = data.get("cwd")
    if not merged or not isinstance(folder, str) or merge_git.toplevel(folder) is None:
        return None
    try:
        target = merge_git.detect_target(folder)
    except merge_git.GitError:
        return None
    names = {target, f"origin/{target}"}
    if merge_git.branch_of(folder) in (None, target) or not any(names & set(args) for args in merged):
        return None
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": BY_HAND.format(target=target)}}
