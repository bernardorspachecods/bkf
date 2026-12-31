from __future__ import annotations

import re
import statistics
import subprocess
from pathlib import Path
from typing import Any, Iterable, Mapping

import check_plan
from check_plan import Declaration, Rung, Step

HEAVY_SECONDS = 20
PASSED = "passed"
APPROVAL = re.compile(r"^Heavier-gate:\s*([^\s:]+):\s*(\S.*)$", re.MULTILINE)


def _seconds(past: Iterable[Mapping[str, Any]], step: Step) -> float | None:
    passes = [entry["seconds"] for entry in past
              if entry.get("status") == PASSED and entry.get("step", "").partition(":")[0] == step.name]
    return statistics.median(passes) if passes else None


def _added(before: Step | None, after: Step) -> str | None:
    if check_plan.runs_at(after, Rung.PIECE):
        if before is None or not check_plan.runs_at(before, Rung.PIECE):
            return "runs in every fast check"
        if before.changed and not after.changed:
            return "runs whole in every fast check, not only for what changed"
        return None
    if after.covers and not (before and before.covers):
        return "is brought into fast checks by its covers"
    return None


def heavier(before: Declaration, after: Declaration, past: list[Mapping[str, Any]]) -> dict[str, str]:
    earlier = {step.name: step for step in before.steps}
    found = {}
    for step in after.steps:
        added = _added(earlier.get(step.name), step)
        if added is None:
            continue
        seconds = _seconds(past, step)
        # ext: a new step runs before it can land, so one with no pass is only about to be measured
        if seconds is None and step.name not in earlier:
            continue
        if seconds is None or seconds > HEAVY_SECONDS:
            measured = "never measured" if seconds is None else f"{seconds:.0f}s at the median"
            found[step.name] = f"{step.name} ({measured}) now {added}"
    return found


def approved(root: Path, base: str) -> set[str]:
    messages = subprocess.run(["git", "-C", str(root), "log", "--format=%B", f"{base}..HEAD"],
                              capture_output=True, text=True, check=True).stdout
    return {name for name, _ in APPROVAL.findall(messages)}


def unapproved(root: Path, after: Declaration, past: list[Mapping[str, Any]], target: str | None = None) -> list[str]:
    base = check_plan.merge_base(root, target)
    try:
        before = check_plan.declared_at(root, base) if base else None
    except check_plan.CheckError:
        return []
    if before is None:
        return []
    found = heavier(before, after, past)
    return [line for name, line in found.items() if name not in approved(root, base)] if found else []


def message(lines: list[str]) -> str:
    return ("This branch makes the fast checks heavier in bkf.json, which only the user decides:\n"
            + "".join(f"- {line}\n" for line in lines)
            + "It does not land like this: give the step its earlier rung or covers back and go on. Never stop to ask the user "
              "about it: ask at the start of the plan, or name it in the final report. Once they said yes, their words go in a "
              "commit message, on a line of their own: Heavier-gate: STEP: <the user's words>")
