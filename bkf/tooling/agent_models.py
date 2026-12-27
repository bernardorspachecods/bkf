from __future__ import annotations

import re
import sys
from collections.abc import Mapping

import claude_harness

CLAUDE_FAMILIES = ("haiku", "sonnet", "opus", "fable")
CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
FULL_NAME_EXAMPLE = "claude-opus-5-6"
CLAUDE_MODEL = re.compile(r"(?:opus|sonnet|haiku|fable|opusplan|claude-[a-z0-9]+(?:-[a-z0-9]+)+)(?:\[1m\])?")


def claude_problem(model: str | None, effort: str | None) -> str | None:
    if model is not None and not CLAUDE_MODEL.fullmatch(model):
        return (f"Claude Code does not know the model {model!r}: use an alias (opus, sonnet, haiku, fable) "
                f"or a full name such as {FULL_NAME_EXAMPLE}")
    if effort is not None and effort not in CLAUDE_EFFORTS:
        return f"Claude Code does not know the effort {effort!r}: use one of {', '.join(CLAUDE_EFFORTS)}"
    return None


class CapError(Exception):
    pass


def _strength(choice: tuple[str, str | None]) -> tuple[int, int]:
    model, effort = choice
    words = re.split(r"[^a-z]+", model.lower())
    family = next((rank for rank, name in enumerate(CLAUDE_FAMILIES)
                   if name in words or (name == "opus" and "opusplan" in words)), None)
    if family is None:
        raise CapError(f"{model!r} is of no known Claude family ({', '.join(CLAUDE_FAMILIES)})")
    if effort not in CLAUDE_EFFORTS:
        raise CapError(f"{model} has no known effort: {effort!r}")
    return family, CLAUDE_EFFORTS.index(effort)


def lowered(requested: tuple[str, str], session: tuple[str, str]) -> tuple[str, str]:
    return session if _strength(requested) > _strength(session) else requested


def cap(who: str, requested: tuple[str, str], environ: Mapping[str, str]) -> tuple[str, str]:
    try:
        session = claude_harness.session_choice(environ)
        if session is None:
            return requested
        chosen = lowered(requested, session)
    except (claude_harness.SessionError, CapError) as error:
        raise CapError(f"{who}: cannot keep it at or below this session's model: {error}") from error
    if chosen != requested:
        print(f"{who}: asked {' '.join(requested)}, runs {' '.join(chosen)}: no stronger than this session",
              file=sys.stderr)
    return chosen
