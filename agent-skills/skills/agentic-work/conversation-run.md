# Run driven from the conversation

Drive units with `bkf unit` and plan folders with `bkf plan` (the folder layout is in [plan.md](plan.md)). Give brief paths as absolute paths. Run `begin`, `worktree` and `wave` from your session's checkout. Each command's last line, `next:`, is the step to take.

## Launching an agent

Every delegated agent, of any model, implementing or only reading, is launched with `bkf unit launch` in a background Bash call, after `bkf unit begin` (sequential) or `bkf unit worktree` (wave). Make your own edits before launching: an edit made while an agent works would land in its checkout or miss its worktree.

- **Wait for the call to end.** It ends when every agent it started has handed back, and that wakes you: until then end your turn with no tool call and no message. An agent that writes nothing for `BKF_AGENT_STALL_TIMEOUT` seconds (default 1200) while no bridge request runs is ended with exit 124 and noted `stalled`. The call already takes a unit back to its agent while the gate is not green ([bkf unit launch](../../../bkf/tooling/commands.md#bkf-unit)), so a unit whose agent exited 0 without a `BLOCKED:` line and still comes back red has used its automatic rounds, unless `BKF_UNIT_AUTO_ROUNDS` is `0`; `status.log` lists them.
- **Back rounds.** Relaunch every unit sent back in one call. Each resumes its previous agent, which keeps its context and receives only the review problems; add `--fresh` when that context is the cause of the problem.
- **The bridge.** `launch` reads `bkf.json` from the unit's base ([bkf-json.md](../../../bkf/tooling/bkf-json.md)), so update its bridge list before `begin` or `worktree`, and note any additions in the report.
- The agent gets only the brief and its guide: forbid git commands that change state in the brief.

## One unit

1. **Begin:** `bkf unit begin <brief>` from your session's checkout, before touching the code. Each unit's base is the state the previous one left.
2. **Implement** with the implementer [unit.md](unit.md#one-unit) sets: you, under the [implementation guide](roles/agentic-work-implementation.md), or a launched agent. Do not commit, stage, stash or reset. The implementer leaves the gate receipt as its last step: a launched agent with `.plan-porteiro/ponte gate`, you with `bkf unit gate <brief>`.
3. **Check:** `bkf unit check <brief>` writes the round's diff and the gate result, and runs no reviewer. Decide on the diff yourself, under the [review guide](roles/agentic-work-review.md): what the implementer's handoff claims is not evidence. Record the decision with `bkf unit verdict`. A defect your review settles completely you fix yourself, in the unit's checkout or worktree, then gate and check again before the verdict ([SKILL.md](SKILL.md#small-defects-your-review-finds-fix-them-yourself)). When the user names a reviewer other than you, it is a unit that reads the brief and the round's `diff.patch` and answers pass or back with the problems; you record its answer with `bkf unit verdict`.

## A wave of parallel units

1. **Prepare:** for each unit of the wave, run `bkf unit worktree <brief> [--unit NAME]` from your session's checkout, and do not run `begin` for it. The command prints `worktree: <path>`, the folder the agent works in.
2. **Launch** the whole wave in one `bkf unit launch` call that names every brief.
3. **Check:** once the whole wave has handed back, check each unit as in [One unit](#one-unit). Back rounds go to the same worktree.
4. **Integrate:** when every unit passed, run `bkf unit wave <brief>...` with the briefs of the wave, from your session's checkout. It integrates the units, discards their worktrees and prints the wave check to run next. Read the joined sections (the `joined:` paths it prints) in the wave's diff. On a conflict, follow what the command prints and resolve the markers, keeping what both briefs ask. A hand-resolved conflict is reviewed by someone other than its resolver: send the reviewer the resolution alone, judged against both briefs. A unit you drop from the wave (escalated, or no longer needed) leaves with `bkf unit discard <brief>`, which removes its worktree and keeps its evidence.
