from __future__ import annotations

import json
import os
import re
from pathlib import Path

import bkf_store
import hook_events
import merge_store
import pane_state

COMMAND = re.compile(r"\s*/(?:(back)|(away)(?:\s+(\S.*?))?)\s*", re.DOTALL)
UNIT_ENTRYPOINT = "sdk-cli"
PLAIN, GREEN = "\x1b[0m", "\x1b[32m"
REMINDER = "Away is on: sessions decide without you. /back turns it off."
LEFT = (
    "The user is away and nobody answers until they are back; this comes before any step that says to ask them. "
    "Where you would ask, take your own recommendation, note the decision and go on: visual preferences and small "
    "changes to the plan never stop the work. What changes the goal, puts data or Production at risk or cannot be "
    "undone waits for them: set that part aside and finish the rest. If another session waits for this work, send it a "
    "message once it landed."
)
RETURNED = "The user is back: ask again where a decision is theirs. The report still lists what you decided without them."


def _state_path(home: Path) -> Path:
    return home / ".agent-hooks" / "away.json"


def absence(home: Path) -> dict[str, str] | None:
    try:
        return json.loads(_state_path(home).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def command(prompt: object) -> tuple[str, str | None] | None:
    match = COMMAND.fullmatch(prompt) if isinstance(prompt, str) else None
    return (match[1] or match[2], match[3]) if match else None


def switch(name: str, extra: str | None, home: Path) -> str:
    path = _state_path(home)
    if name == "back":
        path.unlink(missing_ok=True)
        head = "Away is off"
    else:
        current = absence(home)
        if current is None or extra not in (None, current["extra"]):
            path.parent.mkdir(parents=True, exist_ok=True)
            current = {"since": merge_store.stamp(merge_store.now_utc()), "extra": extra or ""}
            bkf_store.write_atomic(path, json.dumps(current) + "\n")
        head = f"{GREEN}Away is on{PLAIN}  /back turns it off"
        if current["extra"]:
            head += f"\n{PLAIN}Added to what sessions are told: {current['extra']}"
    return f"{PLAIN}{head}\n{PLAIN}Open sessions: {', '.join(_open_sessions(home))}"


def notice(session_id: str, home: Path, starting: bool = False) -> str | None:
    if os.environ.get("BKF_DELEGATED"):
        return None
    told = hook_events._state(session_id, "away", home / ".agent-hooks" / "state")
    current = absence(home)
    known = told.read_text(encoding="utf-8") if told.exists() else None
    if current is None:
        told.unlink(missing_ok=True)
        return None if known is None else RETURNED
    if known == current["since"] and not starting:
        return None
    told.parent.mkdir(parents=True, exist_ok=True)
    told.write_text(current["since"], encoding="utf-8")
    return f"{LEFT}\n{current['extra']}".rstrip()


def _open_sessions(home: Path) -> list[str]:
    names = []
    for path in (home / ".claude" / "sessions").glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("entrypoint") != UNIT_ENTRYPOINT and pane_state.running(data.get("pid")):
            names.append(data.get("name") or "unnamed")
    return sorted(names)
