"""Run the agentic-work unit driver for `bkf unit`: the subcommands, arguments and exit codes of plan-unit.sh."""

from __future__ import annotations

import sys
from pathlib import Path


HARNESS_DIR = Path(__file__).resolve().parents[2] / "agent-skills" / "harness"
SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "agent-skills" / "skills" / "agentic-work" / "scripts"


def main(argv: list[str] | None = None) -> int:
    for folder in (SCRIPTS_DIR, HARNESS_DIR):
        sys.path.insert(0, str(folder))
    import plan_unit

    return plan_unit.main(argv, prog="bkf unit")
