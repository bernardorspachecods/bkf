import os
from pathlib import Path


def gate_timeout():
    return float(os.environ.get("PLAN_GATE_TIMEOUT", "900"))


def codex_tier():
    return os.environ.get("PLAN_CODEX_TIER", "fast") or None


def guides_path():
    return os.environ.get("PLAN_GUIDES") or str(
        Path(__file__).resolve().parents[2] / "agent-skills" / "skills" / "agentic-work" / "roles"
    )
