# Run driven from the conversation

Drive units with `bkf unit` and plan folders with `bkf plan` (the folder layout is in [plan.md](plan.md)). Give brief paths as absolute paths. Run `begin`, `worktree` and `wave` from your session's checkout. Each command's last line, `next:`, is the step to take.

## Launching an agent

Every delegated agent, of any model, implementing or only reading, is launched with `bkf unit launch` in a background Bash call. Make your own edits before launching: an edit made while an agent works would land in its checkout or miss its worktree.

- **Wait only for the call to end, and never poll.** It ends when every agent it started has handed back, and that wakes you: until then end your turn with no tool call and no message. An agent silent for `BKF_AGENT_STALL_TIMEOUT` seconds (default 1200) while no bridge request runs is ended and noted `stalled`. The call itself sends a unit whose gate is not green back to its agent, up to `BKF_UNIT_AUTO_ROUNDS` times ([bkf unit launch](../../../bkf/tooling/commands.md#bkf-unit)), so a unit still red after an exit 0 with no `BLOCKED:` line has used those rounds; `status.log` lists them.
- **Back rounds.** Relaunch every unit sent back in one call. Each resumes its previous agent, which keeps its context and receives only the review problems; add `--fresh` when that context is the cause of the problem.
- **The bridge.** `launch` reads `bkf.json` from the unit's base. Where `check` is version 2 there is no pnpm list: the bridge runs `gate` and `bkf test` ([bkf unit](../../../bkf/tooling/commands.md#bkf-unit)). Elsewhere, update its [bridge list](../../../bkf/tooling/bkf-json.md) before `begin` or `worktree`, and note any additions in the report.
- The agent gets only the brief and its guide: forbid git commands that change state in the brief.

## One unit

1. **Begin:** `bkf unit begin <brief>` before touching the code. Each unit's base is the state the previous one left.
2. **Implement** with the implementer [unit.md](unit.md#one-unit) sets: you, under the [implementation guide](roles/agentic-work-implementation.md), or a launched agent. Do not commit, stage, stash or reset.
3. **Check:** `bkf unit check <brief>`, then decide on the diff under the [review guide](roles/agentic-work-review.md) and record it with `bkf unit verdict`. Never run checks or the unit's gate commands by hand: the receipt and `bkf unit check` decide. When the launch names a `denials.md`, read it before the verdict and send back a unit that worked around a refusal (from a Codex launch it holds only the hook blocks of `stderr.log`, without the calls). A defect your review settles completely you fix yourself first ([SKILL.md](SKILL.md#small-defects-your-review-finds-fix-them-yourself)). When the user names a reviewer other than you, it is a unit that reads the brief and the round's `diff.patch` and answers pass or back with the problems; you record its answer with `bkf unit verdict`.

## A wave of parallel units

1. **Prepare:** for each unit of the wave, run `bkf unit worktree <brief> [--unit NAME]` instead of `begin`.
2. **Launch** the whole wave in one `bkf unit launch` call that names every brief.
3. **Check** each unit as in [One unit](#one-unit) once the whole wave has handed back. Back rounds go to the same worktree.
4. **Integrate:** when every unit passed, `bkf unit wave <brief>...` with the briefs of the wave. Read the joined sections (the `joined:` paths it prints) in the wave's diff. A unit you drop from the wave (escalated, or no longer needed) leaves with `bkf unit discard <brief>`.
