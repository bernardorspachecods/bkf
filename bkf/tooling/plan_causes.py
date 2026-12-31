from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import unit_role


DUE_FILE = "cause-review-due"
SETTLED_FILE = "settled.md"
NO_FINDINGS = "No findings."
FOR_THE_USER = "user"
_FINDING = re.compile(r"- \*\*(unfinished|cause|user)\*\* `([^`]+)`")
_SETTLED = re.compile(r"- `([^`]+)`")


class CauseError(Exception):
    pass


@dataclass(frozen=True)
class Finding:
    kind: str
    key: str


def findings(plan: Path) -> list[Finding] | None:
    report = unit_role.review_report(plan, unit_role.CAUSE_REVIEW_BRIEF)
    if report is None:
        return None
    lines = report.splitlines()
    found = [Finding(match[1], match[2]) for line in lines if (match := _FINDING.match(line))]
    if not found and NO_FINDINGS not in (line.strip() for line in lines):
        return None
    return found


def _settled_path(plan: Path) -> Path:
    return plan / Path(unit_role.CAUSE_REVIEW_BRIEF).stem / SETTLED_FILE


def open_findings(plan: Path) -> list[Finding]:
    path = _settled_path(plan)
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    settled = {match[1] for line in lines if (match := _SETTLED.match(line))}
    return [finding for finding in findings(plan) or []
            if finding.kind != FOR_THE_USER and finding.key not in settled]


def settle(plan: Path, key: str, text: str, *, left: bool) -> Path:
    line = " ".join(text.split())
    if not line:
        raise CauseError("say what closed it, or with --left why it is the user's")
    still_open = [finding.key for finding in open_findings(plan)]
    if key not in still_open:
        raise CauseError(f"no open finding {key}; open: {', '.join(still_open) or 'none'}")
    path = _settled_path(plan)
    with path.open("a", encoding="utf-8") as output:
        output.write(f"- `{key}`{' left to the user' if left else ''}: {line}\n")
    return path


def refusal(plan: Path, *, units_left: bool) -> str | None:
    if not (plan / DUE_FILE).is_file():
        return None
    name = plan.name
    if findings(plan) is None:
        if units_left:
            return None
        brief = plan / unit_role.CAUSE_REVIEW_BRIEF
        return (f"plan {name} has no unit left, and nobody has looked yet for the causes of its weak points: write in "
                f"{brief} the ones you know, one line each, and run bkf unit launch claude {brief} in a background "
                "call. If more waves are to come, write the next brief first. Only the user waives it: "
                f'bkf plan decide {name} --no-cause-review "<their words>"')
    still_open = open_findings(plan)
    if not still_open:
        return None
    listing = ", ".join(f"{finding.key} ({finding.kind})" for finding in still_open)
    return (f"plan {name} has findings of its cause review open: {listing}. Close each one in this plan, then "
            f'bkf plan settle {name} KEY "the unit or commit that closed it"; one that only the user can decide, '
            "as the agentic-work skill says, with --left and the reason")


def landed(plan: Path) -> None:
    if findings(plan) is not None and not open_findings(plan):
        (plan / DUE_FILE).unlink(missing_ok=True)
