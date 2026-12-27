from __future__ import annotations

import time

from unit_agent import CacheState


RESUMABLE_CONTEXT_TOKENS = 125_000
_START_SECONDS = 300


def fresh_reason(idle: float | None, lifetime: int | None, context: int | None,
                 launched_model: str | None, model: str) -> str | None:
    if launched_model is None or context is None or context <= RESUMABLE_CONTEXT_TOKENS:
        return None
    if launched_model != model:
        cause = f"the model changed from {launched_model} to {model}"
    elif idle is not None and lifetime is not None and idle > lifetime - _START_SECONDS:
        cause = f"{int(idle // 60)} minutes idle"
    else:
        return None
    return f"started a fresh agent: {_thousands(context)} tokens of context no longer cached, {cause}"


def agent_line(state: CacheState | None) -> str | None:
    if state is None or state.lifetime is None or state.last_event is None:
        return None
    until = time.strftime("%H:%M", time.localtime(state.last_event + state.lifetime - _START_SECONDS))
    after = (
        "a back round after that starts a fresh agent"
        if state.context > RESUMABLE_CONTEXT_TOKENS
        else "a back round resumes it anyway"
    )
    return f"agent: {_thousands(state.context)} tokens of context, cached until {until}; {after}"


def _thousands(tokens: int) -> str:
    return f"{round(tokens / 1000)}k"
