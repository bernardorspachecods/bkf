from __future__ import annotations

import sys
from pathlib import Path


TOOLING_DIR = Path(__file__).resolve().parent
HARNESS_DIR = Path(__file__).resolve().parents[2] / "agent-skills" / "harness"
SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "agent-skills" / "skills" / "agentic-work" / "scripts"


def main(argv: list[str] | None = None) -> int:
    for folder in (TOOLING_DIR, SCRIPTS_DIR, HARNESS_DIR):
        if str(folder) not in sys.path:
            sys.path.insert(0, str(folder))
    import plan_unit

    return plan_unit.main(argv, prog="bkf unit")
