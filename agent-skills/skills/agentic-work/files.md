# Agentic work: package files

For maintainers of this skill; a run does not need this page.

- Delegated path: [unit.md](unit.md) (roles, one unit, brief, gates); [SKILL.md](SKILL.md) keeps only the simple-or-delegate decision and what every run shares.
- Role guides: [implementation](roles/agentic-work-implementation.md), [review](roles/agentic-work-review.md).
- Interface: `bkf unit` and `bkf plan` ([commands](../../../bkf/tooling/commands.md)). `bkf unit` runs the driver [plan-unit.sh](scripts/plan-unit.sh) with [plan_unit.py](scripts/plan_unit.py), [unit_launch.py](../../../bkf/tooling/unit_launch.py), and the reviewer's prompts and limits in [unit_review.py](scripts/unit_review.py); the [delegated launcher instructions](codex-launch.md) and legacy standalone script [delegate-run.sh](scripts/delegate-run.sh).
- `bkf unit` subcommands: `begin`, `gate`, `check`, `verdict`, `worktree`, `integrate`, `discard`, `launch`. Environment: `PLAN_GATE_TIMEOUT` (default 900 s per command), `PLAN_MIN_CHECKED` (lines a review must give under `## What I checked`, default 3), `PLAN_CODEX_TIER` (default `fast`; empty keeps the account default), `PLAN_GUIDES` (replaces the `roles/` folder).
- Tests: [test_plan_unit.py](tests/test_plan_unit.py), run with `PYTHONPATH=agent-skills/harness python3 -m unittest agent-skills/skills/agentic-work/tests/test_plan_unit.py`; shell test [test-delegate-run.sh](tests/test-delegate-run.sh).
- Invocation and display metadata: [agents/openai.yaml](agents/openai.yaml).
