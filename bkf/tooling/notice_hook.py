"""Block the notice that repeats a subagent's report after SubagentHandback already delivered it as a message.

A prompt is a repeat only when it is exactly one task notification whose result is the sentence that points to the
hand-back, and the session's transcript holds that hand-back. Every other prompt passes, and so does any prompt the
check cannot decide. `is_repeat` is the one predicate; the other UserPromptSubmit handlers ask it through
`is_repeat_quietly`, so a repeat leaves them no state.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

EVENT = "UserPromptSubmit"
OPEN = "<task-notification>"
CLOSE = "</task-notification>"
ALREADY_SENT = re.compile(
    r"This agent's report was delivered to you as a message from \"([^\"\n]+)\" \(its SubagentHandback call\)\. "
    r"Read it there; it is not repeated here\."
)
HAND_BACK = b"Subagent hand-back"
SENDER = b"agent-message from="
REASON = "This agent's report already arrived as a message from it, so this repeated notice was not sent to the model."


def _field(text: str, tag: str) -> str | None:
    """Return the content of the one `<tag>` element in the text, or None when it is missing or repeated."""
    found = re.findall(rf"<{tag}>(.*?)</{tag}>", text, re.DOTALL)
    return found[0] if len(found) == 1 else None


def _escaped(value: str) -> bytes:
    """The value as it appears inside a JSON string of the transcript."""
    return json.dumps(value, ensure_ascii=False)[1:-1].encode("utf-8")


def _hand_back_in(transcript: Path, needles: list[bytes]) -> bool:
    """True when a line of the transcript holds the hand-back marker and names a needle as its whole sender.

    A transcript that cannot be read holds no hand-back. The lines are streamed: a transcript can be tens of MB.
    """
    try:
        with transcript.open("rb") as handle:
            for line in handle:
                if HAND_BACK in line and any(SENDER + b'\\"' + needle + b'\\"' in line for needle in needles):
                    return True
    except OSError:
        return False
    return False


def is_repeat(data: Mapping[str, Any]) -> bool:
    """True only for a notice that repeats a report already delivered. Raises when the check itself fails."""
    if data.get("hook_event_name") != EVENT:
        return False
    prompt = data.get("prompt")
    if not isinstance(prompt, str):
        return False
    text = prompt.strip()
    if not (text.startswith(OPEN) and text.endswith(CLOSE)) or text.count(OPEN) != 1 or text.count(CLOSE) != 1:
        return False
    status = _field(text, "status")
    summary = _field(text, "summary")
    result = _field(text, "result")
    if status is None or summary is None or result is None:
        return False
    if status.strip() != "completed" or not summary.startswith('Agent "'):
        return False
    sentence = ALREADY_SENT.fullmatch(result.strip())
    if sentence is None:
        return False
    needles = [_escaped(sentence.group(1))]
    task_id = _field(text, "task-id")
    if task_id is not None and task_id.strip():
        needles.append(_escaped(task_id.strip()))
    transcript = data.get("transcript_path")
    if not isinstance(transcript, str) or not transcript:
        return False
    return _hand_back_in(Path(transcript), needles)


def is_repeat_quietly(data: Mapping[str, Any]) -> bool:
    """`is_repeat` for the other UserPromptSubmit handlers: a check that fails passes the prompt.

    The notice hook reports the failure, so the same prompt is not reported once per handler.
    """
    try:
        return is_repeat(data)
    except Exception:
        return False


def handle(data: Mapping[str, Any]) -> dict | None:
    """The notice hook's output: a block with the reason for a repeat, nothing otherwise."""
    return {"decision": "block", "reason": REASON} if is_repeat(data) else None
