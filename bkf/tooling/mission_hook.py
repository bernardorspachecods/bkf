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
    "Keep working toward the agreed end and send no status. If the user asked you something directly, "
    "answer it and stop again."
)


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
        _save(path, {"phase": "align", "offset": _size(transcript)})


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
    texts, offset = _assistant_texts(transcript, state["offset"])
    if state["phase"] == "align":
        started = [index for index, text in enumerate(texts) if WORK_MARKER in text]
        if not started:
            _save(path, {"phase": "align", "offset": offset})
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
    else:
        outcome = "blocked"
    _save(path, {"phase": "work", "offset": offset})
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
        return {"phase": "align", "offset": 0}
    return state


def _save(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state) + "\n", encoding="utf-8")


def _record(home: Path, entry: dict) -> None:
    report = home / ".agent-hooks" / "reports" / "mission.jsonl"
    report.parent.mkdir(parents=True, exist_ok=True)
    with report.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _assistant_texts(transcript: object, offset: int) -> tuple[list[str], int]:
    if not isinstance(transcript, str) or not transcript:
        return [], offset
    try:
        with Path(transcript).open("rb") as handle:
            if handle.seek(0, 2) < offset:
                offset = 0
            handle.seek(offset)
            content = handle.read()
    except OSError:
        return [], offset
    complete = content[: content.rfind(b"\n") + 1]
    texts: list[str] = []
    for line in complete.decode("utf-8", errors="replace").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            texts.extend(_entry_texts(entry))
    return texts, offset + len(complete)


def _entry_texts(entry: dict) -> list[str]:
    if entry.get("type") == "PLANNER_RESPONSE":
        content = entry.get("content")
        return [content] if isinstance(content, str) and content.strip() else []
    if entry.get("type") != "assistant" or entry.get("isSidechain") is True:
        return []
    message = entry.get("message")
    blocks = message.get("content") if isinstance(message, dict) else None
    if not isinstance(blocks, list):
        return []
    return [
        block["text"] for block in blocks
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str) and block["text"].strip()
    ]
