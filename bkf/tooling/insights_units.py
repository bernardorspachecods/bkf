from __future__ import annotations

import json
import re
from datetime import datetime, timezone

import bkf_store

PASSED = "passed"
GATE = "gate"
REVIEW = "review"
CHANGED_NOTHING = "changed nothing"
OPEN = "open"
AGENT_DIED = "agent died"
SAME_DIFF = "gate red, then green on the same diff"
JUDGED = (PASSED, GATE, REVIEW)
NOT_JUDGED = (CHANGED_NOTHING, OPEN, AGENT_DIED, SAME_DIFF)

LAUNCH = re.compile(r"^(\S+)\tlaunch \d+: (\S+) (\S+) (\S+) exit=", re.M)
RESULT = re.compile(r"round (\d+): (gate failed|verdict (?:pass|back))")
FAILED_STEP = re.compile(r"^(?:FAILED|failed)\s+([\w-]+)", re.M)


class Changing(Exception):
    pass


def folders(runs):
    return sorted(status.parent for status in runs.glob("*/*/units/*/status.log"))


def _changed_nothing(unit):
    stats = list(unit.glob("launches/*/diffstat.txt"))
    return not any(f.read_text(errors="replace").strip()
                   for f in stats or (unit / "rounds").glob("*/diff.patch"))


def _patch(unit, number):
    path = unit / "rounds" / str(number) / "diff.patch"
    return path.read_bytes() if path.exists() else b""


def first_result(unit, log):
    if _changed_nothing(unit):
        return CHANGED_NOTHING, None
    result = RESULT.search(log)
    if not result:
        return OPEN, None
    number, ended = int(result[1]), result[2]
    if ended == "verdict pass":
        return PASSED, number
    diff = _patch(unit, number)
    if not diff and re.search(r"launch 1: .* exit=[1-9]", log):
        return AGENT_DIED, number
    if ended == "verdict back":
        return REVIEW, number
    passed_next = f"round {number + 1}: verdict pass" in log
    return (SAME_DIFF if passed_next and diff == _patch(unit, number + 1) else GATE), number


def _failed_steps(unit, number):
    problems = unit / "rounds" / str(number) / "problems.md"
    text = problems.read_text(errors="replace") if problems.exists() else ""
    return sorted(set(FAILED_STEP.findall(text)))


def _entries(unit):
    return sorted(str(path) for pattern in ("*", "launches/*/*", "rounds/*/*") for path in unit.glob(pattern))


def _utc(local_stamp):
    return datetime.fromisoformat(local_stamp).astimezone(timezone.utc).strftime(bkf_store.STAMP_FORMAT)


def _read(unit):
    log = (unit / "status.log").read_text(errors="replace")
    launch = LAUNCH.search(log)
    if not launch:
        return None
    result, number = first_result(unit, log)
    sessions = [json.loads(path.read_text())["id"] for path in unit.glob("launches/*/session.json")]
    return {
        "plan": unit.parent.parent.name, "unit": unit.name, "launched_at": _utc(launch[1]),
        "backend": launch[2], "model": launch[3], "effort": launch[4],
        "first_result": result, "round": number,
        "failed_steps": _failed_steps(unit, number) if result == GATE else [],
        "sessions": sorted(set(sessions)),
    }


def read(unit):
    before = _entries(unit)
    try:
        found = _read(unit)
    except (FileNotFoundError, json.JSONDecodeError) as error:
        raise Changing(unit) from error
    if _entries(unit) != before:
        raise Changing(unit)
    return found
