# Agentic work: package files

For maintainers of this skill; a run does not need this page.

- Delegated path: [unit.md](unit.md) (roles, one unit, brief, gates); [SKILL.md](SKILL.md) keeps only the simple-or-delegate decision and what every run shares.
- Role guides: [implementation](roles/agentic-work-implementation.md), [review](roles/agentic-work-review.md).
- Interface: `bkf unit` and `bkf plan` ([commands](../../../bkf/tooling/commands.md)). `bkf unit` is implemented in `bkf/tooling` ([bkf_unit.py](../../../bkf/tooling/bkf_unit.py), the `unit_*` modules, [unit_launch.py](../../../bkf/tooling/unit_launch.py)), with the launch steps in [conversation-run.md](conversation-run.md#launching-an-agent).
- Environment: `BKF_AGENT_STALL_TIMEOUT` (default 1200 s; 0 turns it off), `PLAN_GATE_TIMEOUT` (default 900 s per command), `PLAN_CODEX_TIER` (launched codex tier, such as `fast`; unset or empty keeps the account default), `PLAN_GUIDES` (replaces the `roles/` folder).
- Tests: in the tooling suite; the [tooling map](../../../bkf/tooling/MAP.md) says how to run it.
- Invocation and display metadata: [agents/openai.yaml](agents/openai.yaml).
