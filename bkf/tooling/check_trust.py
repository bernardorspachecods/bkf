from __future__ import annotations

import enum
from typing import Any, Iterable, Mapping, Sequence

PASSED = "passed"
TIMED_OUT = "timed out"
EDITED = "files changed while it ran"
EXIT_PREFIX = "exit "
FIRST_CRASH_CODE = 125
RIGHT_REDS_TO_TRUST = 3
SECONDS_BETWEEN_COUNTED = 30 * 60
UNCHECKED_REDS_IN_A_ROW = 9


class Verdict(enum.Enum):
    UNTRUSTED = enum.auto()
    TRUSTED = enum.auto()
    STILL_CHECKED = enum.auto()


def is_crash(status: str) -> bool:
    if not status.startswith(EXIT_PREFIX):
        return status == TIMED_OUT
    return not 0 <= int(status.removeprefix(EXIT_PREFIX)) < FIRST_CRASH_CODE


def _says_something(status: str) -> bool:
    return status != EDITED and not is_crash(status)


def _is_trusted_red(entry: Mapping[str, Any]) -> bool:
    return "machine" in entry and entry["status"] != PASSED


def _ran_after_a_red_there(entry: Mapping[str, Any]) -> tuple[str, ...]:
    tried = entry.get("tried")
    repeated = (tried["machine"],) if tried is not None and not is_crash(tried["status"]) else ()
    doubted = (entry["red_there"],) if "red_there" in entry else ()
    return (*repeated, *doubted)


def bears_on_trust(entry: Mapping[str, Any]) -> bool:
    return "step" in entry and (_is_trusted_red(entry) or bool(_ran_after_a_red_there(entry)))


def judge(entries: Iterable[Mapping[str, Any]], step: str, machine: str, status: str) -> Verdict:
    if is_crash(status):
        return Verdict.UNTRUSTED
    right, counted_at, unchecked = 0, None, 0
    for entry in entries:
        if entry.get("step") != step:
            continue
        if _is_trusted_red(entry) and entry["machine"] == machine:
            unchecked += 1
        if machine not in _ran_after_a_red_there(entry):
            continue
        unchecked = 0
        if not _says_something(entry["status"]):
            continue
        if entry["status"] == PASSED:
            right, counted_at = 0, None
        elif counted_at is None or entry["at"] - counted_at >= SECONDS_BETWEEN_COUNTED:
            right, counted_at = right + 1, entry["at"]
    if right < RIGHT_REDS_TO_TRUST:
        return Verdict.UNTRUSTED
    return Verdict.STILL_CHECKED if unchecked >= UNCHECKED_REDS_IN_A_ROW else Verdict.TRUSTED


def doubted_red(entries: Sequence[Mapping[str, Any]], step: str, content: str, status: str) -> str | None:
    if not _says_something(status):
        return None
    latest = next((entry for entry in reversed(entries)
                   if entry.get("step") == step and entry.get("content") == content), None)
    return latest["machine"] if latest is not None and _is_trusted_red(latest) else None
