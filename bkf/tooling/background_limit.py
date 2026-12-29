from __future__ import annotations

import json
import re
from pathlib import Path

from launch_guard import _deny, agy_tool_call, command_segments, is_agy, program, program_inside_timeout

STARTED = re.compile(r"^Command (?:running in background with ID: |was manually backgrounded by user with ID: |did not complete within its \S+ timeout and was moved to the background \(ID: )([A-Za-z0-9]+)")
FINISHED = re.compile(r"<task-id>([A-Za-z0-9]+)</task-id>")
BOUNDED = re.compile(r"(?<![\w.-])(?:g?timeout\s+(?:-\S+\s+(?:\d\S*\s+)?)*\d|bkf\s+unit\s)")
SHOWN = 120


GUARD_REASON = (
    "Give this background command a time limit of its own: put `timeout <seconds>` before the part that can run "
    "long, well above its normal duration (for a test suite or a gate, 1800), or wrap several commands in "
    "`timeout <seconds> zsh -c '...'`. Bash's timeout does not stop a background command and only its exit wakes "
    "you, so without a limit a hang leaves the session idle until the user comes back. A server that must keep "
    "running gets a limit as long as the user needs it."
)


BY_HAND_REASON = (
    "Do not background a command by hand with `&` and then wait for it in a loop or leave it running: the shell "
    "job is invisible to the session, nothing wakes you when it ends, and it outlives the call. Run the long part "
    "with run_in_background: true under `timeout <seconds>` (for a test suite or a gate, 1800) and you are woken "
    "when it exits, or run it in the foreground under `timeout <seconds>`. Commands run in parallel with `&` in one "
    "call are fine when the same call ends with `wait`."
)
AGY_BY_HAND_REASON = (
    "Do not background a command by hand with `&` and then wait for it in a loop or leave it running: the shell "
    "job is invisible to the session and outlives the call. Run the long part under `timeout <seconds>` with "
    "WaitMsBeforeAsync so the command continues asynchronously, or in the foreground under `timeout <seconds>`. "
    "Commands run in parallel with `&` in one call are fine when the same call ends with `wait`."
)


AWAKE_REASON = (
    "This Mac never sleeps: the user's app Agentic keeps it awake all the time. Run the work without caffeinate."
)


def keeps_awake(command: str) -> bool:
    if "caffeinate" not in command:
        return False
    programs = [program_inside_timeout(words) for words, _ in command_segments(command)]
    return any(found is not None and found[0].rstrip(")}") == "caffeinate" for found in programs)


def backgrounded_by_hand(command: str) -> bool:
    segments = command_segments(command)
    if not any(separator == "&" for _, separator in segments):
        return False
    programs = [program(words) for words, _ in segments]
    return not any(found is not None and found[0].rstrip(")}") == "wait" for found in programs)


def bounded(command: str) -> bool:
    return BOUNDED.search(command) is not None


def guard(data: dict) -> dict | None:
    if is_agy(data):
        call = agy_tool_call(data)
        if call is None or call[0] != "run_command":
            return None
        command = call[1].get("CommandLine")
        if isinstance(command, str) and keeps_awake(command):
            return _deny(AWAKE_REASON, True)
        if isinstance(command, str) and backgrounded_by_hand(command):
            return _deny(AGY_BY_HAND_REASON, True)
        return None
    if data.get("tool_name") != "Bash":
        return None
    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict) or not isinstance(tool_input.get("command"), str):
        return None
    command = tool_input["command"]
    if keeps_awake(command):
        return _deny(AWAKE_REASON, False)
    if backgrounded_by_hand(command):
        return _deny(BY_HAND_REASON, False)
    if tool_input.get("run_in_background") is not True or bounded(command):
        return None
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": GUARD_REASON,
    }}


def _result_text(block: dict) -> str:
    content = block.get("content")
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content if isinstance(content, str) else ""


def unbounded_running(transcript: Path) -> list[tuple[str, str]]:
    commands: dict[str, str] = {}
    started: list[tuple[str, str]] = []
    finished: set[str] = set()
    with transcript.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            finished.update(FINISHED.findall(line))
            if '"tool_use"' not in line and '"tool_result"' not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            message = entry.get("message") if isinstance(entry, dict) else None
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use" and block.get("name") == "Bash":
                    command = (block.get("input") or {}).get("command")
                    if isinstance(command, str):
                        commands[str(block.get("id"))] = command
                elif block.get("type") == "tool_result":
                    match = STARTED.match(_result_text(block))
                    if match:
                        started.append((match.group(1), str(block.get("tool_use_id"))))
    return [
        (task, commands[call])
        for task, call in started
        if task not in finished and call in commands and not bounded(commands[call])
    ]


def _reason(running: list[tuple[str, str]]) -> str:
    listed = "\n".join(f"- {task}: `{' '.join(command.split())[:SHOWN]}`" for task, command in running)
    return (
        "These background commands are still running with no time limit of their own:\n"
        f"{listed}\n"
        "Only a background command's exit wakes you, and Bash's timeout does not stop a command, so if one hangs "
        "the session sits idle until the user comes back. Before ending the turn, check that each is advancing; "
        "if one can hang, stop it with TaskStop and the id above, and run it again under `timeout <seconds>`. If one "
        "is meant to keep running, such as a server the user will use, say so in your reply."
    )


def stop_check(data: dict, warned: Path) -> dict | None:
    transcript = data.get("transcript_path")
    if not isinstance(transcript, str) or not transcript:
        return None
    try:
        running = unbounded_running(Path(transcript))
    except OSError:
        return None
    seen = set(warned.read_text(encoding="utf-8").split()) if warned.exists() else set()
    fresh = [(task, command) for task, command in running if task not in seen]
    if not fresh:
        return None
    warned.parent.mkdir(parents=True, exist_ok=True)
    with warned.open("a", encoding="utf-8") as handle:
        handle.write("".join(f"{task}\n" for task, _ in fresh))
    return {"decision": "block", "reason": _reason(fresh)}
