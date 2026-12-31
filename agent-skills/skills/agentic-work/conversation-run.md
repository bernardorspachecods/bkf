# Launch, review, integrate, close

To pick up a plan, read `plan.md` and the files its `Resume` lists, nothing more.

## Launch

`bkf unit launch AGENT BRIEF`, in a background call for each brief, with `--wave` when the wave has more than one, so that each unit wakes you when it ends. Review it then, and relaunch at once one that goes back, while the others work.

- **Make your own edits first:** one made while an agent works lands in its checkout or misses its worktree.
- **Never poll.** The end of the call wakes you. Until then, once nothing is left to review or launch, end your turn with no message.
- **The pace is the user's** (`bkf pace`). In `fast`, review and launch what became possible while a gate runs. Never stop waiting for gates on your own.
- **When a unit compacted,** split those not yet started that are as large.

## Review

You review every unit. Another agent does only when the user asks for it, or when they agreed that you implement it, under the [implementation guide](roles/agentic-work-implementation.md). Only the user waives a review, and the report says so.

- **Judge the diff** under the [review guide](roles/agentic-work-review.md), from the patch, the gate result and the handoff that end the launch. Never run a gate by hand: the receipt decides. One too long for a single read is reviewed by file.
- **Send back a unit that worked around a refusal.**
- **Sort what its handoff noticed** before you record the verdict, as [weak points are work](SKILL.md#weak-points-are-work) says: unfinished goes back, or to a brief of this plan; a cause gets a brief. Nothing waits for the report.
- **Fix it yourself when the finding settles the fix completely** (a format error, a stale assertion, a wrong name, a call site left behind): a back round costs more. Then `bkf unit gate`, `bkf unit check` and a `pass` whose `--note` names the fix, which the report lists. New logic, a new test or a choice goes back, because nobody would review it.
- **A failed unit is not a block:** fix the cause, usually the brief, and resume. Rerun the command that a `BLOCKED` cites before you act on it. When an agent reasoned badly on a good brief, move the unit up one level and say so in the report.

## Integrate

`bkf unit wave <briefs>`, once every unit passed. Read its `joined:` paths in the wave's diff, and check your resolution of a conflict against both briefs.

## Decide

Record every decision with `bkf plan decide` before anyone acts on it: `--rule` when it binds later work. When it changes a brief, edit the brief. `Resume` holds where the run is, the next step and what the next coordinator must read.

## End

**Before you land,** write in `cause-review.md`, in the plan folder, the weak points you know of, one line each, without defending them, and launch `bkf unit launch claude` on it, which gives its agent the [cause review guide](roles/agentic-work-cause-review.md). Close what it finds as units of this plan, and `bkf plan settle` each finding. What it marks `log` goes to `bkf log`. When you think one is false, show it in the code.

When the repository has a plans folder, this plan has one line there while it runs. At the end, only what the user decided and the code does not say moves to the documents, as `repo-maintenance` rules. Delete the plan folder, or copy it to `records/plans/<name>/`, without `units/`, when it is worth comparing with the code later. Then [report](SKILL.md#the-report).
