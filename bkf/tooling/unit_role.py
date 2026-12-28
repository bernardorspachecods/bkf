from __future__ import annotations

import re
from pathlib import Path


PLAN_REVIEW_BRIEF = "plan-review.md"
IMPLEMENTATION_GUIDE = "agentic-work-implementation.md"
REVIEW_GUIDE = "agentic-work-review.md"
PLAN_REVIEW_GUIDE = "agentic-work-plan-review.md"

_OTHERS_WORK = re.compile(r"units/[^/\s`'\"]+/(?:rounds|worktree)|diff\.patch")
_ASKS_VERDICT = re.compile(r"\b(?:verdict|veredicto)\b|`(?:pass|back)`|\bpass or back\b|\bpassa ou volta\b",
                           re.IGNORECASE)


def is_plan_review(brief: str | Path) -> bool:
    path = Path(brief).resolve()
    return path.name == PLAN_REVIEW_BRIEF and (path.parent / "plan.md").is_file()


def reviews_another_unit(text: str, unit: str) -> bool:
    own = r"units/{0}/(?:rounds|worktree)[^\s`'\"]*".format(re.escape(unit))
    return bool(_OTHERS_WORK.search(re.sub(own, " ", text)) and _ASKS_VERDICT.search(text))


def guide_of(brief: str | Path, unit: str) -> str:
    if is_plan_review(brief):
        return PLAN_REVIEW_GUIDE
    if reviews_another_unit(Path(brief).read_text(encoding="utf-8"), unit):
        return REVIEW_GUIDE
    return IMPLEMENTATION_GUIDE


def _reported(launch: Path) -> bool:
    try:
        return ((launch / "exit").read_text(encoding="utf-8").strip() == "0"
                and bool((launch / "last-message.md").read_text(encoding="utf-8").strip()))
    except OSError:
        return False


def plan_reviewed(plan: Path) -> bool:
    return any(_reported(launch) for launch in (plan / Path(PLAN_REVIEW_BRIEF).stem / "launches").glob("*"))
