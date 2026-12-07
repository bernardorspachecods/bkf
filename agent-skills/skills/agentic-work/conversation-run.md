# Run driven from the conversation

Drive units with `bkf unit` and plan folders with `bkf plan`; their options are in `bkf help unit` and `bkf help plan`, and the folder layout is in [plan.md](plan.md). A single unit outside a plan also gets its folder from `bkf plan new <name>`. `--dir` can be left out when the brief is in the plan's `briefs/`. Give brief paths as absolute paths, because implementers run `bkf unit gate` from their worktree. Run `begin`, `worktree` and `integrate` from your session's checkout: they act on the checkout of the current directory, which is its linked worktree when `bkf orient` says so.

## Launching Claude subagents

Every Claude subagent, in one unit or in a wave, is launched with `run_in_background: false`, so its report comes back as the call's result with no notification in between. Parallel subagents go in one response. Make your own edits before launching, because the coordinator is blocked until they hand back, and an edit made while an implementer works would land in its checkout or miss its worktree. A user message or a `BLOCKED` report is seen only when the launch returns. The `guard` hook of `bkf hooks` turns any other launch into a foreground one.

**Back rounds.** To send a Claude implementer back, resume it with `SendMessage` to its `agentId`: it keeps its context and costs fewer tokens than a new launch. The resume runs in the background and its report arrives as a notification. After the send, end your turn: no tool call, no edit, no check and no progress report until that report arrives. The `guard` hook does not see `SendMessage`; this rule is the only check.

## One unit

1. **Begin:** `bkf unit begin <brief>` from your session's checkout, before touching the code. Each unit's base is the state the previous one left.
2. **Implement** as the user chose: you, under the [implementation guide](roles/agentic-work-implementation.md); a Claude subagent, whose prompt is the brief followed by that guide; or a launched `agy` or `codex` agent (`bkf unit launch <agy|codex> <brief>`; see [codex-launch.md](codex-launch.md)). Do not commit, stage, stash or reset. **The implementer leaves the gate receipt as its last step:** `bkf unit gate <brief>` (a Claude agent in its own shell; tell it the exact command), or `.plan-porteiro/ponte gate` for a launched `agy` or `codex` agent.
3. **Check:** `bkf unit check <brief> --review-model <model> [--review-backend codex|claude] [-r <effort>]`. `check` accepts a green receipt for the same tree and gate commands and does not run the gate again (`gate: pass (receipt, …)`); with no receipt, or a stale one, it runs the gate. Later checks resume the same reviewer.
4. **Act on the exit code.** `0` pass: next unit. `1` back: read `problems:` in the output, fix it (or send it back to the implementer) and `check` again. `2` escalate, or the reviewer says the brief is wrong: stop and tell the user; if the brief changes, `begin --restart`. `3` the check itself failed (no base, missing model, no reviewer output): fix the cause and repeat.

## When you or the user review

Run `bkf unit check <brief> --gate-only`: it uses the receipt or runs the gate, and writes the diff (`patch:`), with no reviewer. Then decide on the diff yourself, under the [review guide](roles/agentic-work-review.md): what the implementer's handoff claims is not evidence. Record the decision with `bkf unit verdict <brief> pass|back|escalate [--note TEXT]`.

## A wave of parallel units

Launched `agy` and `codex` agents run in the background, so the coordinator acts once, when the whole wave has handed back. Until then, each hand-back or notification gets one line and no tool call: no diff, no check, no progress report. The exit of a launched agent is its hand-back; a notification that repeats a hand-back you already have says nothing new. Act at once only on a `BLOCKED` hand-back, one that says the brief is wrong, or an agent that failed or was killed.

1. **Prepare:** For each unit of the wave, run `bkf unit worktree <brief> [--unit NAME] [--restart]` from your session's checkout. It snapshots that checkout's current state, including uncommitted and untracked files, creates a detached worktree at `<run>/units/<unit>/worktree`, applies the repository's [`bkf.json`](../../../bkf/tooling/bkf-json.md) setup, and begins the unit with that state as its base; do not run `begin` for it. `--restart` starts the unit over. The command prints `worktree: <path>`.
2. **Launch:** Launch every implementer in one response. A Claude subagent's prompt is the brief, then the [implementation guide](roles/agentic-work-implementation.md), then the worktree path printed by the command with "work only in this folder" and its exact gate command: `bkf unit gate <brief>`. An `agy` or `codex` agent: `bkf unit launch <agy|codex> <brief>` in the background (see [codex-launch.md](codex-launch.md)).
3. **Check:** A unit's `gate` and `check` work on its worktree from any directory. Once the whole wave has handed back, check the units together, each as in [One unit](#one-unit): `bkf unit check <brief> [--unit NAME] --review-model <model> [--review-backend codex|claude] [-r <effort>]`, or `bkf unit check <brief> [--unit NAME] --gate-only` when you review. Act on the same exit codes. Back rounds go to the same worktree.
4. **Integrate.** When every unit of the wave passed, write a wave brief with `## Result` listing the units integrated and `## Gate` containing the union of the units' gate lines. Run `bkf unit begin <wave brief>` in your session's checkout. Integrate one unit at a time with `bkf unit integrate <brief> [--unit NAME]`, from the same checkout. The command three-way merges the unit's changes into that checkout's current state, writes the prior tree id to `<run>/units/<unit>/pre-integration`, and never stages or commits.
   - Exit 0 means the integration is clean (`integrated: <n> file(s)`). Insertions at the same place are joined automatically and their paths appear after `joined:` and in `<run>/units/<unit>/joined.txt`, even if the integration also leaves conflicts. Read the joined sections in the wave's diff.
   - Exit 1 means conflicts remain. The paths appear after `conflicts:` and in `<run>/units/<unit>/conflicts.txt`; `integrate` saves the marked state in `<run>/units/<unit>/marked`. Resolve the markers while keeping what both briefs ask, then integrate the next unit. `git diff $(cat <run>/units/<unit>/marked) -- $(cat <run>/units/<unit>/conflicts.txt)` shows only the hand resolution; send that diff to a reviewer to judge against both briefs. Never review your own resolution.
   - Exit 3 means the command failed and the checkout was left as it was. The command refuses to integrate a unit again or to write a file that still contains conflict markers.

   Run `bkf unit check <wave brief> --gate-only` after all integrations. The wave gate runs once on the integrated checkout, and `patch:` is the whole wave's diff.
5. **Finish:** Run `bkf unit discard <brief> [--unit NAME]` for each unit to remove its worktree while keeping its unit folder. Update the plan's Resume with `bkf plan resume`.

A Claude implementer is always a subagent: in your session's checkout for a sequential unit, and in its worktree for a wave. An `agy` or `codex` implementer is launched with `bkf unit launch` as [codex-launch.md](codex-launch.md) says.
