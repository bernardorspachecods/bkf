from __future__ import annotations

import re
from pathlib import Path

import hook_events

COMMAND = re.compile(r"\s*/mission(?:\s|$)")
CLAUDE_SKILLS = "~/.claude/skills"
AGY_SKILLS = "~/.agents/skills"


def reminder(skills: str) -> str:
    return (
        "Mission mode is on in this session: the user started it with /mission. Keep following "
        f"{skills}/mission/SKILL.md, and read it again now if its steps are no longer in your context: "
        "send the user no message until the final report, unless the skill says to stop."
    )


def flag(session_id: str, home: Path) -> Path:
    return hook_events._state(session_id, "mission", home / ".agent-hooks" / "state")


def mark(prompt: object, path: Path) -> None:
    if isinstance(prompt, str) and COMMAND.match(prompt) and not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
