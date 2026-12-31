from __future__ import annotations

import re
from pathlib import Path


PLAN_REVIEW_BRIEF = "plan-review.md"
CAUSE_REVIEW_BRIEF = "cause-review.md"
IMPLEMENTATION_GUIDE = "agentic-work-implementation.md"
REVIEW_GUIDE = "agentic-work-review.md"
PLAN_REVIEW_GUIDE = "agentic-work-plan-review.md"
CAUSE_REVIEW_GUIDE = "agentic-work-cause-review.md"
_PLAN_GUIDES = {PLAN_REVIEW_BRIEF: PLAN_REVIEW_GUIDE, CAUSE_REVIEW_BRIEF: CAUSE_REVIEW_GUIDE}

_OTHERS_WORK = re.compile(r"units/[^/\s`'\"]+/(?:rounds|worktree)|diff\.patch")
_ASKS_VERDICT = re.compile(r"\b(?:verdict|veredicto)\b|`(?:pass|back)`|\bpass or back\b|\bpassa ou volta\b",
                           re.IGNORECASE)


def is_plan_review(brief: str | Path) -> bool:
    path = Path(brief).resolve()
    return path.name in _PLAN_GUIDES and (path.parent / "plan.md").is_file()


def reviews_another_unit(text: str, unit: str) -> bool:
    own = r"units/{0}/(?:rounds|worktree)[^\s`'\"]*".format(re.escape(unit))
    return bool(_OTHERS_WORK.search(re.sub(own, " ", text)) and _ASKS_VERDICT.search(text))


def guide_of(brief: str | Path, unit: str) -> str:
    if is_plan_review(brief):
        return _PLAN_GUIDES[Path(brief).resolve().name]
    if reviews_another_unit(Path(brief).read_text(encoding="utf-8"), unit):
        return REVIEW_GUIDE
    return IMPLEMENTATION_GUIDE


def _reported(launch: Path) -> bool:
    try:
        return ((launch / "exit").read_text(encoding="utf-8").strip() == "0"
                and bool((launch / "last-message.md").read_text(encoding="utf-8").strip()))
    except OSError:
        return False


def review_report(plan: Path, brief: str) -> str | None:
    launches = [launch for launch in (plan / Path(brief).stem / "launches").glob("*") if _reported(launch)]
    if not launches:
        return None
    return (max(launches, key=lambda launch: int(launch.name)) / "last-message.md").read_text(encoding="utf-8")


def plan_reviewed(plan: Path) -> bool:
    return review_report(plan, PLAN_REVIEW_BRIEF) is not None
