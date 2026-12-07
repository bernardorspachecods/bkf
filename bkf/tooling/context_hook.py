from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import hook_events
import mission_hook

SUBAGENT_TOOLS = ("Agent", "Task")
AGENT_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]+")
DEFAULT_WARN_PERCENT = 45
DEFAULT_COMPACT_PERCENT = 55
DEFAULT_WINDOW_TOKENS = 1_000_000
FINAL_MARGIN_PERCENT = 3
TITLE_TAIL_BYTES = hook_events.TITLE_TAIL_BYTES

def load_config(home: Path) -> dict[str, int]:
    defaults = {
        "warn_percent": DEFAULT_WARN_PERCENT,
        "compact_percent": DEFAULT_COMPACT_PERCENT,
        "window_tokens": DEFAULT_WINDOW_TOKENS,
    }
    try:
        configured = json.loads((home / ".agent-hooks" / "context.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return defaults
    if not isinstance(configured, dict):
        return defaults
    for key, maximum in (("warn_percent", 100), ("compact_percent", 100), ("window_tokens", None)):
        value = configured.get(key)
        valid = type(value) is int and value > 0 if key == "window_tokens" else type(value) is int and 0 <= value <= maximum
        if valid:
            defaults[key] = value
    return defaults


def _tail_lines(transcript: Path) -> list[str] | None:
    try:
        with transcript.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            start = max(0, handle.tell() - TITLE_TAIL_BYTES)
            at_line_start = start == 0
            if start:
                handle.seek(start - 1)
                at_line_start = handle.read(1) in {b"\n", b"\r"}
            handle.seek(start)
            content = handle.read().decode("utf-8")
    except (OSError, UnicodeError):
        return None
    lines = content.splitlines()
    if start and not at_line_start and lines:
        lines = lines[1:]
    return lines


def _latest_usage(transcript: Path) -> dict | None:
    lines = _tail_lines(transcript)
    if lines is None:
        return None
    entries: list[dict] = []
    for line in lines:
        try:
            entry = json.loads(line)
        except (TypeError, ValueError):
            return None
        if isinstance(entry, dict):
            entries.append(entry)
    boundary = max(
        (index for index, entry in enumerate(entries)
         if entry.get("type") == "system" and entry.get("subtype") == "compact_boundary"),
        default=-1,
    )
    for entry in reversed(entries[boundary + 1:]):
        if entry.get("type") != "assistant" or entry.get("isSidechain") is True:
            continue
        message = entry.get("message")
        usage = message.get("usage") if isinstance(message, dict) else None
        if not isinstance(usage, dict):
            return None
        if "input_tokens" not in usage:
            return None
        parts = [usage["input_tokens"], usage.get("cache_creation_input_tokens", 0), usage.get("cache_read_input_tokens", 0)]
        if any(type(part) is not int or part < 0 for part in parts):
            return None
        return {"input_tokens": sum(parts)}
    return None


def _context_path(home: Path, session_id: str) -> Path:
    return hook_events._state(session_id, "md", home / ".agent-hooks" / "continue")


def handle(data: dict, home: Path | None = None) -> dict | None:
    home = (home or Path.home()).expanduser().resolve()
    if "hookEventName" in data or "conversationId" in data:
        if data.get("hookEventName") == "Stop":
            return mission_hook.stop(data, home)
        return _handle_agy(data, home)
    event = data.get("hook_event_name")
    if event == "Stop":
        return mission_hook.stop(data, home)
    session_id = data.get("session_id", "")
    state_dir = home / ".agent-hooks" / "state"
    warned = hook_events._state(session_id, "context-warned", state_dir)
    final = hook_events._state(session_id, "context-final", state_dir)
    mission = mission_hook.flag(session_id, home)

    if event == "SessionStart":
        if data.get("source") != "compact":
            return None
        restored = _restore_continuation(home, session_id)
        texts = [text for text in (restored, mission_hook.reminder(mission_hook.CLAUDE_SKILLS) if mission.exists() else None) if text]
        output: dict = {}
        if texts:
            output["hookSpecificOutput"] = {
                "hookEventName": "SessionStart",
                "additionalContext": "\n\n".join(texts),
            }
        if restored is None and warned.exists():
            output["systemMessage"] = "bkf context: compacted without a continuation message"
        warned.unlink(missing_ok=True)
        final.unlink(missing_ok=True)
        hook_events._prune(state_dir)
        return output or None

    if event not in {"PostToolUse", "UserPromptSubmit"} or data.get("agent_id"):
        return None
    if event == "UserPromptSubmit":
        mission_hook.mark(data.get("prompt"), mission, data.get("transcript_path"))
    notice = _compaction_notice(data) if event == "PostToolUse" else None
    warning = _context_warning(data, home)
    texts = [text for text in (notice, warning) if text]
    if not texts:
        return None
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": "\n\n".join(texts)}}


def _restore_continuation(home: Path, session_id: str) -> str | None:
    continuation = _context_path(home, session_id)
    try:
        content = continuation.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    if not content:
        return None
    used = home / ".agent-hooks" / "continue" / "used"
    used.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destination = used / f"{continuation.stem}.{timestamp}.md"
    continuation.replace(destination)
    return (
        "This session was just compacted. The following message, written by the agent before compaction, "
        "says how to continue:\n\n" + content
    )


def _first_warning_message(percent: float, compact_percent: int, skill_path: str, continuation: Path) -> str:
    return (
        f"BKF context hook: context is at {round(percent)}% of the window. This session will be compacted "
        f"automatically at about {compact_percent}%. At the next safe point (not in the middle of an edit), "
        f"read {skill_path} and follow its automatic mode: write to documents what "
        f"the work needs to continue, then write the continuation message to {continuation} (absolute path). A "
        "second warning comes just before compaction to bring it up to date. Then carry on with the task; do not "
        "ask the user to compact."
    )


def _final_warning_message(percent: float, compact_percent: int, continuation: Path) -> str:
    return (
        f"BKF context hook: context is at {round(percent)}% of the window; compaction at about "
        f"{compact_percent}% is a few turns away. At the next safe point, rewrite the continuation "
        f"message at {continuation} so it matches the current state: what is done, what is in progress, and the "
        "next step, pointing to the documents that hold the details. Then carry on with the task. "
        "If you coordinate an agentic-work plan, first update it with bkf plan decide and bkf plan resume, and make the "
        "message say to resume with bkf plan status <name>."
    )


def _compaction_notice(data: dict) -> str | None:
    if data.get("tool_name") not in SUBAGENT_TOOLS:
        return None
    response = data.get("tool_response")
    agent_id = response.get("agentId") if isinstance(response, dict) else None
    if not isinstance(agent_id, str) or not AGENT_ID_PATTERN.fullmatch(agent_id):
        return None
    transcript = data.get("transcript_path")
    if not isinstance(transcript, str) or not transcript:
        return None
    subagent = Path(transcript).with_suffix("") / "subagents" / f"agent-{agent_id}.jsonl"
    compactions = _subagent_compactions(subagent)
    if not compactions:
        return None
    pre_tokens = [pre for pre in compactions if pre is not None]
    detail = f" (largest context before compaction: {max(pre_tokens)} tokens)" if pre_tokens else ""
    return (
        f"BKF context hook: subagent {agent_id} was compacted {len(compactions)} time(s) before it handed back{detail}. "
        'Unit was probably too big, learn from it for the next units. "Keep units small"'
    )


def _subagent_compactions(path: Path) -> list[int | None]:
    found: list[int | None] = []
    try:
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                if "compact_boundary" not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(entry, dict) or entry.get("type") != "system" or entry.get("subtype") != "compact_boundary":
                    continue
                metadata = entry.get("compactMetadata")
                pre = metadata.get("preTokens") if isinstance(metadata, dict) else None
                found.append(pre if type(pre) is int else None)
    except (OSError, UnicodeError):
        return []
    return found


def _context_warning(data: dict, home: Path) -> str | None:
    session_id = data.get("session_id", "")
    state_dir = home / ".agent-hooks" / "state"
    warned = hook_events._state(session_id, "context-warned", state_dir)
    final = hook_events._state(session_id, "context-final", state_dir)
    transcript = data.get("transcript_path")
    if not isinstance(transcript, str) or not transcript:
        return None
    usage = _latest_usage(Path(transcript))
    if usage is None:
        return None
    config = load_config(home)
    percent = usage["input_tokens"] / config["window_tokens"] * 100
    final_percent = config["compact_percent"] - FINAL_MARGIN_PERCENT
    if percent < config["warn_percent"]:
        return None
    continuation = _context_path(home, session_id)
    if not warned.exists():
        message = _first_warning_message(
            percent,
            config["compact_percent"],
            "~/.claude/skills/before-context-loss/SKILL.md",
            continuation,
        )
        marks = [warned, final] if percent >= final_percent else [warned]
    elif percent >= final_percent and not final.exists():
        message = _final_warning_message(percent, config["compact_percent"], continuation)
        marks = [final]
    else:
        return None
    for mark in marks:
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.write_text("warned\n", encoding="utf-8")
    hook_events._prune(state_dir)
    return message


def _agy_transcript_state(transcript: Path) -> tuple[int | None, dict | None] | None:
    lines = _tail_lines(transcript)
    if lines is None:
        return None
    entries: list[dict] = []
    for line in lines:
        try:
            entry = json.loads(line)
        except (TypeError, ValueError):
            return None
        if isinstance(entry, dict):
            entries.append(entry)
    boundary = -1
    checkpoint_marker: int | None = None
    for index, entry in enumerate(entries):
        entry_type = entry.get("type")
        if isinstance(entry_type, str) and ("CHECKPOINT" in entry_type.upper() or "COMPACT" in entry_type.upper()):
            boundary = index
            step_index = entry.get("step_index")
            checkpoint_marker = step_index if type(step_index) is int else index
    usage: dict | None = None
    for entry in reversed(entries[boundary + 1:]):
        if entry.get("type") != "PLANNER_RESPONSE":
            continue
        if "input_tokens" not in entry:
            break
        input_tokens = entry["input_tokens"]
        cache_read = entry.get("cache_read_tokens", 0)
        if type(input_tokens) is not int or input_tokens < 0:
            break
        if type(cache_read) is not int or cache_read < 0:
            break
        usage = {"input_tokens": input_tokens + cache_read}
        break
    return checkpoint_marker, usage


def _read_peak(warned: Path) -> int | None:
    try:
        data = json.loads(warned.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    if isinstance(data, dict):
        peak = data.get("peak")
        if type(peak) is int:
            return peak
    return None


def _write_peak(warned: Path, tokens: int) -> None:
    warned.parent.mkdir(parents=True, exist_ok=True)
    warned.write_text(json.dumps({"peak": tokens}), encoding="utf-8")


def _agy_inject(system_message: str, user_markdown: str | None = None) -> dict:
    payload: dict = {"systemMessage": system_message}
    if user_markdown is not None:
        payload["metadata"] = {"user_markdown": user_markdown}
    return {"injectSteps": [{"systemMessage": payload}]}


def _handle_agy(data: dict, home: Path) -> dict | None:
    if data.get("hookEventName") != "PreInvocation":
        return None
    raw_session = data.get("conversationId")
    session_id = raw_session if isinstance(raw_session, str) else ""
    state_dir = home / ".agent-hooks" / "state"
    warned = hook_events._state(session_id, "context-warned", state_dir)
    final = hook_events._state(session_id, "context-final", state_dir)
    compacted = hook_events._state(session_id, "context-compacted", state_dir)
    mission = mission_hook.flag(session_id, home)
    mission_hook.mark(data.get("lastUserInput"), mission, data.get("transcriptPath"))

    transcript = data.get("transcriptPath")
    checkpoint_marker: int | None = None
    usage: dict | None = None
    if isinstance(transcript, str) and transcript:
        parsed = _agy_transcript_state(Path(transcript))
        if parsed is not None:
            checkpoint_marker, usage = parsed

    config = load_config(home)
    saved_marker: str | None = None
    if compacted.exists():
        try:
            saved_marker = compacted.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            saved_marker = None

    checkpoint_compacted = checkpoint_marker is not None and str(checkpoint_marker) != saved_marker
    drop_compacted = False
    if usage is not None and warned.exists():
        peak = _read_peak(warned)
        if peak is not None:
            warn_tokens = config["window_tokens"] * config["warn_percent"] / 100
            drop_compacted = usage["input_tokens"] < min(warn_tokens, peak // 2)

    if checkpoint_compacted or drop_compacted:
        if checkpoint_compacted:
            compacted.parent.mkdir(parents=True, exist_ok=True)
            compacted.write_text(f"{checkpoint_marker}\n", encoding="utf-8")
        restored = _restore_continuation(home, session_id)
        texts = [text for text in (restored, mission_hook.reminder(mission_hook.AGY_SKILLS) if mission.exists() else None) if text]
        missing = "bkf context: compacted without a continuation message" if restored is None and warned.exists() else None
        output = _agy_inject("\n\n".join(texts), missing) if texts or missing else None
        warned.unlink(missing_ok=True)
        final.unlink(missing_ok=True)
        hook_events._prune(state_dir)
        return output

    if usage is None:
        return None

    current_tokens = usage["input_tokens"]
    percent = current_tokens / config["window_tokens"] * 100
    final_percent = config["compact_percent"] - FINAL_MARGIN_PERCENT
    if percent < config["warn_percent"]:
        return None

    continuation = _context_path(home, session_id)
    if not warned.exists():
        message = _first_warning_message(
            percent,
            config["compact_percent"],
            "~/.agents/skills/before-context-loss/SKILL.md",
            continuation,
        )
        _write_peak(warned, current_tokens)
        if percent >= final_percent:
            final.parent.mkdir(parents=True, exist_ok=True)
            final.write_text("warned\n", encoding="utf-8")
        hook_events._prune(state_dir)
        return _agy_inject(message)

    peak = _read_peak(warned)
    if peak is None or current_tokens > peak:
        _write_peak(warned, current_tokens)

    if percent >= final_percent and not final.exists():
        message = _final_warning_message(percent, config["compact_percent"], continuation)
        final.parent.mkdir(parents=True, exist_ok=True)
        final.write_text("warned\n", encoding="utf-8")
        hook_events._prune(state_dir)
        return _agy_inject(message)

    return None
