# Agentic work: package files

For maintainers of this skill; a run does not need this page.

- Delegated path: [unit.md](unit.md) (roles, one unit, brief, gates); [SKILL.md](SKILL.md) keeps only the simple-or-delegate decision and what every run shares.
- Role guides: [implementation](roles/agentic-work-implementation.md), [review](roles/agentic-work-review.md).
- Interface: `bkf unit` and `bkf plan` ([commands](../../../bkf/tooling/commands.md)). `bkf unit` is implemented in `bkf/tooling` ([bkf_unit.py](../../../bkf/tooling/bkf_unit.py), the `unit_*` modules, [unit_launch.py](../../../bkf/tooling/unit_launch.py), and the reviewer's prompts and limits in [unit_review.py](../../../bkf/tooling/unit_review.py)), with the [delegated launcher instructions](codex-launch.md).
- `bkf unit` subcommands: `begin`, `gate`, `check`, `verdict`, `worktree`, `integrate`, `wave`, `discard`, `launch`. Environment: `BKF_UNIT_BACKEND` (reviewer backend, default `codex`), `BKF_AGENT_STALL_TIMEOUT` (default 1200 s; 0 turns it off), `PLAN_GATE_TIMEOUT` (default 900 s per command), `PLAN_MIN_CHECKED` (lines a review must give under `## What I checked`, default 3), `PLAN_CODEX_TIER` (reviewer tier, default `fast`; empty keeps the account default), `PLAN_GUIDES` (replaces the `roles/` folder).
- Tests: in the tooling suite ([tooling map](../../../bkf/tooling/MAP.md)), run from the repository root with `PYTHONPATH=bkf/tooling "$(uv tool dir)/bkf-tooling/bin/python3" -m unittest discover -s bkf/tooling/tests`.
- Invocation and display metadata: [agents/openai.yaml](agents/openai.yaml).
