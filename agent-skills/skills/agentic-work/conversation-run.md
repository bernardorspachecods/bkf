# Run driven from the conversation

Drive units with `bkf unit` and plan folders with `bkf plan` (the folder layout is in [plan.md](plan.md)). Give brief paths as absolute paths. Run `begin`, `worktree` and `wave` from your session's checkout.

Every delegated agent, of any model, implementing or only reading, is launched with `bkf unit launch` as [launch.md](launch.md) says. Make your own edits before launching: an edit made while an agent works would land in its checkout or miss its worktree.

## One unit

1. **Begin:** `bkf unit begin <brief>` from your session's checkout, before touching the code. Each unit's base is the state the previous one left.
2. **Implement** with the implementer [unit.md](unit.md#one-unit) sets: you, under the [implementation guide](roles/agentic-work-implementation.md), or a launched agent. Do not commit, stage, stash or reset. The implementer leaves the gate receipt as its last step: a launched agent with `.plan-porteiro/ponte gate`, you with `bkf unit gate <brief>`.
3. **Check:** `bkf unit check <brief>` writes the round's diff and the gate result, and runs no reviewer. Decide on the diff yourself, under the [review guide](roles/agentic-work-review.md): what the implementer's handoff claims is not evidence. Record the decision with `bkf unit verdict`. When the user names a reviewer other than you, it is a unit that reads the brief and the round's `diff.patch` and answers pass or back with the problems; you record its answer with `bkf unit verdict`.

## A wave of parallel units

1. **Prepare:** for each unit of the wave, run `bkf unit worktree <brief> [--unit NAME]` from your session's checkout, and do not run `begin` for it. The command prints `worktree: <path>`, the folder the agent works in.
2. **Launch:** start the wave's agents together in one background `bkf unit launch` call that names every brief of the wave, never one call per brief: the call ends only when all of them have handed back, so it wakes you once. Until that notification, end your turn with no tool call and no message.
3. **Check:** once the whole wave has handed back, check each unit as in [One unit](#one-unit). Back rounds go to the same worktree.
4. **Integrate:** when every unit passed, run `bkf unit wave <brief>...` with the briefs of the wave, from your session's checkout. It integrates the units, discards their worktrees and prints the wave check to run next. Read the joined sections (the `joined:` paths it prints) in the wave's diff. On a conflict, follow what the command prints and resolve the markers, keeping what both briefs ask. A hand-resolved conflict is reviewed by someone other than its resolver: send the reviewer the resolution alone, judged against both briefs.
