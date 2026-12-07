from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import hook_events

COMMAND = re.compile(r"\s*/mission(?:\s|$)")
WORK_MARKER = "**Stops for good:**"
NOTHING_NEEDED = re.compile(r"\*\*Needed now:\*\*[ \t]*[*_\"'`]*(nothing|nada|none|nenhum|n/a|-|—)?[*_\"'`.]*[ \t]*$", re.IGNORECASE | re.MULTILINE)
END_MARKERS = ("**Goal met:**", "**Decision:**")
CLAUDE_SKILLS = "~/.claude/skills"
AGY_SKILLS = "~/.agents/skills"
BLOCK_REASON = (
    "Mission mode: a turn ends only with the final report, whose first line starts with **Goal met:**, "
    "or with a decision only the user can take, starting with **Decision:** (these markers stay in English). "
    "Keep working toward the agreed end and send no status."
)
_NON_HUMAN_PREFIXES = ("<task-notification>", "Stop hook feedback:", "<system-reminder>")
_TASK_ID = re.compile(r"<task-id>([^<]+)</task-id>")


def reminder(skills: str) -> str:
    return (
        "Mission mode is on in this session: the user started it with /mission. Keep following "
        f"{skills}/mission/SKILL.md, and read it again now if its steps are no longer in your context: "
        "send the user no message until the final report, unless the skill says to stop."
    )


def flag(session_id: str, home: Path) -> Path:
    return hook_events._state(session_id, "mission", home / ".agent-hooks" / "state")


def mark(prompt: object, path: Path, transcript: object) -> None:
    if isinstance(prompt, str) and COMMAND.match(prompt) and not path.exists():
        _save(path, {"phase": "align", "offset": _size(transcript), "pending": []})


def stop(data: dict, home: Path) -> dict | None:
    agy = hook_events.is_agy(data)
    termination = data.get("terminationReason")
    if agy and isinstance(termination, str) and termination and termination != "NO_TOOL_CALL":
        return None
    if data.get("agent_id"):
        return None
    session_id = hook_events._session_id(data)
    path = flag(session_id, home)
    state = _load(path)
    if state is None:
        return None
    transcript = hook_events._transcript_path(data)
    pending = set(state["pending"])
    texts, offset, plain_answer = _read_transcript(transcript, state["offset"], pending)
    if state["phase"] == "align":
        started = [index for index, text in enumerate(texts) if WORK_MARKER in text]
        if not started:
            _save(path, {"phase": "align", "offset": offset, "pending": sorted(pending)})
            return None
        texts = texts[started[-1]:]
    last = data.get("last_assistant_message")
    final = last if isinstance(last, str) and last.strip() else (texts[-1] if texts else "")
    narration = texts[:-1] if texts and texts[-1].strip() == final.strip() else texts
    if final.lstrip().startswith(END_MARKERS):
        outcome = "report" if final.lstrip().startswith(END_MARKERS[0]) else "decision"
    elif WORK_MARKER in final and not NOTHING_NEEDED.search(final):
        outcome = "start"
    elif data.get("stop_hook_active") is True or data.get("continuationActive") is True:
        outcome = "forced"
    elif not agy and pending:
        outcome = "waiting"
    elif not agy and plain_answer:
        outcome = "answer"
    else:
        outcome = "blocked"
    _save(path, {"phase": "work", "offset": offset, "pending": sorted(pending)})
    _record(home, {
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "session": session_id,
        "outcome": outcome,
        "narration_words": sum(len(text.split()) for text in narration if WORK_MARKER not in text),
        "final_words": len(final.split()),
    })
    if outcome != "blocked":
        return None
    return {"decision": "continue" if agy else "block", "reason": BLOCK_REASON}


def _size(transcript: object) -> int:
    try:
        return Path(transcript).stat().st_size if isinstance(transcript, str) and transcript else 0
    except OSError:
        return 0


def _load(path: Path) -> dict | None:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError, ValueError):
        state = None
    if not isinstance(state, dict) or state.get("phase") not in {"align", "work"} or type(state.get("offset")) is not int:
        return {"phase": "align", "offset": 0, "pending": []}
    pending = state.get("pending")
    if pending is None:
        state["pending"] = []
    elif not isinstance(pending, list) or not all(isinstance(item, str) for item in pending):
        return {"phase": "align", "offset": 0, "pending": []}
    return state


def _save(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state) + "\n", encoding="utf-8")


def _record(home: Path, entry: dict) -> None:
    report = home / ".agent-hooks" / "reports" / "mission.jsonl"
    report.parent.mkdir(parents=True, exist_ok=True)
    with report.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _read_transcript(transcript: object, offset: int, pending: set[str]) -> tuple[list[str], int, bool]:
    if not isinstance(transcript, str) or not transcript:
        return [], offset, False
    try:
        with Path(transcript).open("rb") as handle:
            if handle.seek(0, 2) < offset:
                offset = 0
            handle.seek(offset)
            content = handle.read()
    except OSError:
        return [], offset, False
    complete = content[: content.rfind(b"\n") + 1]
    texts: list[str] = []
    saw_human_prompt = False
    tool_call_after_prompt = False
    for line in complete.decode("utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("type") == "user":
            launched = _launched_task_id(entry)
            if launched:
                pending.add(launched)
            text, has_tool_result = _user_text(entry)
            if text is not None and "<task-notification>" in text:
                for task_id in _TASK_ID.findall(text):
                    pending.discard(task_id.strip())
            if _is_human_prompt(entry, text, has_tool_result):
                saw_human_prompt = True
                tool_call_after_prompt = False
            continue
        entry_texts, has_tool_use = _entry_texts(entry)
        texts.extend(entry_texts)
        if saw_human_prompt and has_tool_use:
            tool_call_after_prompt = True
    return texts, offset + len(complete), saw_human_prompt and not tool_call_after_prompt


def _launched_task_id(entry: dict) -> str | None:
    result = entry.get("toolUseResult")
    if not isinstance(result, dict):
        return None
    task_id = result.get("backgroundTaskId")
    if isinstance(task_id, str) and task_id:
        return task_id
    if result.get("status") == "async_launched":
        agent_id = result.get("agentId")
        if isinstance(agent_id, str) and agent_id:
            return agent_id
    return None


def _user_text(entry: dict) -> tuple[str | None, bool]:
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content, False
    if not isinstance(content, list):
        return None, False
    has_tool_result = any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)
    texts = [b["text"] for b in content if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)]
    if not texts:
        return None, has_tool_result
    return "\n".join(texts), has_tool_result


def _is_human_prompt(entry: dict, text: str | None, has_tool_result: bool) -> bool:
    if entry.get("isMeta") is True or entry.get("isSidechain") is True:
        return False
    if entry.get("toolUseResult") is not None:
        return False
    if text is None or has_tool_result:
        return False
    return not text.lstrip().startswith(_NON_HUMAN_PREFIXES)


def _entry_texts(entry: dict) -> tuple[list[str], bool]:
    if entry.get("type") == "PLANNER_RESPONSE":
        content = entry.get("content")
        return ([content] if isinstance(content, str) and content.strip() else []), False
    if entry.get("type") != "assistant" or entry.get("isSidechain") is True:
        return [], False
    message = entry.get("message")
    blocks = message.get("content") if isinstance(message, dict) else None
    if not isinstance(blocks, list):
        return [], False
    texts = [
        block["text"] for block in blocks
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str) and block["text"].strip()
    ]
    has_tool_use = any(isinstance(block, dict) and block.get("type") == "tool_use" for block in blocks)
    return texts, has_tool_use
