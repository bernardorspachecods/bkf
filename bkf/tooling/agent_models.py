from __future__ import annotations

import re

CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
FULL_NAME_EXAMPLE = "claude-opus-5-6"
CLAUDE_MODEL = re.compile(r"(?:opus|sonnet|haiku|fable|opusplan|claude-[a-z0-9]+(?:-[a-z0-9]+)+)(?:\[1m\])?")


def takes_a_whole_change(model: str) -> bool:
    return "opus" in model and not model.startswith("opusplan")


def claude_problem(model: str | None, effort: str | None) -> str | None:
    if model is not None and not CLAUDE_MODEL.fullmatch(model):
        return (f"Claude Code does not know the model {model!r}: use an alias (opus, sonnet, haiku, fable) "
                f"or a full name such as {FULL_NAME_EXAMPLE}")
    if effort is not None and effort not in CLAUDE_EFFORTS:
        return f"Claude Code does not know the effort {effort!r}: use one of {', '.join(CLAUDE_EFFORTS)}"
    return None
