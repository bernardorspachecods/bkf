# Run: launch, review, integrate, close

Drive units with `bkf unit` and the plan with `bkf plan`, from your session's checkout, with absolute brief paths. A last line `next:` is the step to take.

To pick up a running plan, read `plan.md` and the files its `Resume` lists. Open `decisions.md` or the reports of closed waves only to answer a specific question.

## Launch

Launch every delegated agent, of any model, implementing or only reading, with `bkf unit launch` in a background Bash call.

- **One call** takes a whole wave, or every unit sent back. It begins the units: a single brief in this checkout, or, in `fast`, in a worktree when other work is in the way; each brief of a wave in its own worktree. Run `bkf unit worktree <brief>` first only to give a single unit a worktree that the launch would not. Run `bkf unit begin <brief>` only for a unit the user agreed you implement, before touching code, under the [implementation guide](roles/agentic-work-implementation.md).
- **When the user moves a level to a weaker model,** split the units not yet started to [its size](plan.md#1-the-goal-and-the-units).
- **Make your own edits before launching:** one made while an agent works lands in its checkout or misses its worktree.
- **Wait only for the call to end, and never poll.** It ends when every agent has handed back, and it already sends a red gate back to its agent. Its end wakes you: until then, once nothing is left to review or launch, end your turn with no tool call and no message.
- **A back round** resumes the unit's agent, which keeps its context and receives only the review problems. Add `--fresh` when that context is the cause of the problem.

## Pace

The user chooses it with `bkf pace`, and the `next:` lines follow it.

- **`steady`:** launch the next wave once the last one's gate is green.
- **`fast`:** a gate holds the next integration, never a launch. Once a wave is integrated, start its check and launch every unit whose `Receives` this checkout already has, whatever its wave in the plan. While the gate runs, review what hands back and launch what became possible; end your turn only when neither is left. Fix a red gate before the next integration; the units already running go on.

Never decide yourself to stop waiting for gates: if the user wants faster, propose `bkf pace fast`.

## Review

Every unit is reviewed; only the user can waive it, and the report says so. You review, unless the user names another or you implemented the unit.

1. **Start from the check output that ends the launch:** each unit's patch, gate result and handoff. Run `bkf unit check <brief>` only after your own fix, for a unit you implemented, or on an integrated wave. Never run checks or gate commands by hand: the receipt decides.
2. **When the launch names a `denials.md`,** read it before the verdict and send back a unit that worked around a refusal.
3. **Judge the diff** under the [review guide](roles/agentic-work-review.md) and record it with `bkf unit verdict`. Fix [small defects](SKILL.md#small-defects-your-review-finds-fix-them-yourself) yourself first. A red gate has already recorded `back`; `bkf unit verdict <brief> back --note` adds your note.

A reviewer other than you is a unit that reads the brief and the round's `diff.patch` and answers pass or back with the problems; you record its answer.

**A failed or escalated unit is not a block:** read the rounds, fix the cause (usually the brief or the inputs), and resume. Before acting on a `BLOCKED`, rerun the command it cites: a claim about what the repository has or lacks can be wrong. If an agent cannot proceed without missing guidance or a major assumption, ask the user.

## Integrate a wave

When every unit passed, run `bkf unit wave <brief>...`. A clean integration needs only the wave's gate; read its `joined:` paths in the wave's diff. Drop a unit, in a wave or alone, with `bkf unit discard <brief>`.

## Record decisions

`plan.md` holds what binds the rest of the run, not its history. When `bkf plan` refuses, shrink the section it names.

- **Record every mid-plan decision with `bkf plan decide` before anyone acts on it:** `--rule <key>` when it binds later work (a rule, an accepted limit, a fact later units rely on), no key when it only records what happened, `--drop <key>` when an entry no longer binds, in the same call as the rule that replaces it. A rule keeps to the rule and its reason; the detail goes in a file of the plan folder that it names.
- **When a decision changes a brief, edit the brief:** units not yet started read its current version.
- **`Resume`** holds the run's place, the next step, and the files the next coordinator must read beyond `plan.md` (the next wave's briefs, the reports it builds on). Replace it, never add to it; at a checkpoint inside a wave, with `bkf plan resume`.

## Close a wave

Once the wave's check is green, or when `next:` says so, shrink its entry in `Waves` to one line, what it delivered, and run `bkf plan close-wave <name> "<that line>" "<Resume>"`.

## Start and end of the plan

When the repository has a plans folder, keep its entry for this plan to the idea and one line, written at the start and removed at the end: `Running in ~/.plan-runs/<repo>/<name>/ since <date>, session <name>`. Other sessions ask the owning session.

At the end, move to the documents only what the user decided and the code does not say, with its reason, as `repo-maintenance` rules; what the coordinator decided stays with the plan. Copy the plan to `records/plans/<name>/` only when it is worth reviewing against the code later: `plan.md`, `decisions.md`, the briefs and the reports, never `units/`. Otherwise delete the plan folder. Then [report](SKILL.md#what-the-user-receives).
