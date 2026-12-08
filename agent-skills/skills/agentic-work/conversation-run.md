# Run driven from the conversation

Drive units with `bkf unit` and plan folders with `bkf plan` (the folder layout is in [plan.md](plan.md)). Give brief paths as absolute paths, because implementers run `bkf unit gate` from their worktree. Run `begin`, `worktree` and `wave` from your session's checkout.

## Launching Claude subagents

This section applies only to repositories without `cell`. Every Claude subagent, in one unit or in a wave, is launched with `run_in_background: false`, so its report comes back as the call's result. Parallel subagents go in one response. Make your own edits before launching: the coordinator is blocked until they hand back, and an edit made while an implementer works would land in its checkout or miss its worktree. A user message or a `BLOCKED` report is seen only when the launch returns.

**Back rounds.** To send a Claude implementer back, resume it with `SendMessage` to its `agentId`; it keeps its context. The resume runs in the background and its report arrives as a notification. In a repository with `cell` there is no subagent to resume: relaunch the implementer with `bkf unit launch`, as [codex-launch.md](codex-launch.md) describes. After the send, end your turn: no tool call, no edit, no check and no progress report until that report arrives. The `guard` hook does not see `SendMessage`; this rule is the only check.

## One unit

1. **Begin:** `bkf unit begin <brief>` from your session's checkout, before touching the code. Each unit's base is the state the previous one left.
2. **Implement** with the implementer [unit.md](unit.md#one-unit) sets: you, under the [implementation guide](roles/agentic-work-implementation.md); a Claude subagent, whose prompt is the brief followed by that guide; or a launched `agy` or `codex` agent ([codex-launch.md](codex-launch.md)). Do not commit, stage, stash or reset. The implementer leaves the gate receipt as its last step: `bkf unit gate <brief>` (a Claude agent in its own shell; tell it the exact command), or `.plan-porteiro/ponte gate` for a launched `agy` or `codex` agent. In a repository whose `bkf.json` declares `cell`, the implementer is launched with `bkf unit launch claude|codex` instead, never as a subagent; the launcher writes the receipt, so the implementer runs neither `bkf unit gate` nor `ponte gate`.
3. **Check:** when you review (the default), as [below](#when-you-or-the-user-review). For a reviewer the user named, pass its model with `--review-model` to `bkf unit check <brief>`.

## When you or the user review

Run `bkf unit check <brief> --gate-only`, which runs no reviewer. Decide on the diff yourself, under the [review guide](roles/agentic-work-review.md): what the implementer's handoff claims is not evidence. Record the decision with `bkf unit verdict`.

## A wave of parallel units

Launched `agy` and `codex` agents of one wave run in one background call, which notifies you once, when the whole wave has handed back. Do not wait with Monitor or by polling: until that notification, end your turn with no tool call and no message.

1. **Prepare:** for each unit of the wave, run `bkf unit worktree <brief> [--unit NAME]` from your session's checkout, and do not run `begin` for it. The command prints `worktree: <path>`, the folder the implementer works in.
2. **Launch:** launch every implementer in one response. A Claude subagent's prompt is the brief, then the [implementation guide](roles/agentic-work-implementation.md), then the worktree path with "work only in this folder" and its exact gate command, `bkf unit gate <brief>`. A launched `agy` or `codex` agent runs `.plan-porteiro/ponte gate` instead; the wave's launched agents start together in one `bkf unit launch` call ([codex-launch.md](codex-launch.md)). In a repository whose `bkf.json` declares `cell`, no implementer is a subagent: the whole wave goes in that one background `bkf unit launch claude|codex <brief>...` call.
3. **Check:** once the whole wave has handed back, check each unit as in [One unit](#one-unit) (`--gate-only` when you review). Back rounds go to the same worktree.
4. **Integrate:** when every unit passed, run `bkf unit wave <brief>...` with the briefs of the wave, from your session's checkout. It integrates the units, discards their worktrees and prints the wave check to run next. Read the joined sections (the `joined:` paths it prints) in the wave's diff. On a conflict, follow what the command prints and resolve the markers, keeping what both briefs ask. A hand-resolved conflict is reviewed by someone other than its resolver: send the reviewer the resolution alone, judged against both briefs.

Without `cell`, a Claude implementer is always a subagent: in your session's checkout for a sequential unit, and in its worktree for a wave. An `agy` or `codex` implementer is launched with `bkf unit launch` as [codex-launch.md](codex-launch.md) says.
