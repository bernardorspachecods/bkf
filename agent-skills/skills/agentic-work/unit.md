# The brief and the plan

## The unit

**A unit is one connected change that a reviewer judges in one read.** Its parts share a decision, a contract or a flow. Parts that only share a theme, a screen or a folder are separate units: two features under one title are two, one feature through every layer is one. Small leftovers can share a unit, because each one costs a brief, a launch, a gate and a review.

**It stays within about 800 changed lines,** tests and documents included, generated files and mechanical edits not. The size is the same for every model, because they all work in the same context window. Opus may go to about 1,000 lines when the cut would fall inside a connected change. Above that, cut along the seams of the work (a layer, a contract, a flow), and no smaller than the size asks. A mechanical change across many files is a unit of its own.

When the split depends on something you do not know yet, first run a unit that only reads and reports.

## The brief

It is all that the implementer and the reviewer share. You write and correct it yourself.

- **Design goes in the brief.** For code, read `code-work` and its [design.md](../code-work/design.md) first: the implementer applies only the first.
- **Check what it says already exists** against the source: the implementer builds on it, and a green gate does not catch that it was false. What you cannot check is the first thing the implementer verifies, with `BLOCKED` when it is false.
- **Try a rule that sorts or cuts inputs** (a pattern, a parser, a limit) on two or three real inputs, and write what came out.

Leave out what does not apply:

~~~markdown
## Result
What exists when this unit is done, and when to stop.

## Owner
*For a bug, or a rule that gets its canonical form.* The one place that owns the rule, and every copy to delete, found by searching the whole repository. Where a copy could come back, a test that fails while one remains.

## Start from
The files to read first, the code to copy and the known pitfalls; not a list of the files that may change.

## Removes
`path/to/remove`

## Creates
`path/to/create`

## Receives
*From an earlier unit.* Only what this one cannot do without, with a command that proves it.
```premise
grep -q "photo" db/schema.sql
```

## Leaves ready
*For a later unit.* The same facts, as that one receives them.

## Out of scope
What it must not touch, by exclusion. Tests and documents the change makes wrong belong to the unit.

## Gate
```gate
bkf test e2e:sign-in
```

## Criteria
What the reviewer judges that no command checks.
~~~

**The gate.** Where `bkf.json` declares `check`, `bkf check --fast` is added by itself: write a line only for a criterion that needs one, as `bkf test FILE...`, `bkf test KIND:CASE...` or, for a flow, `bkf check STEP:FLOW`. Where `check` is off, never invent a gate: use a check you have seen, or let the reviewer judge alone.

## The level

The difficulty left once the brief is written. A vague brief does not raise it: fix the brief.

| Level | The unit |
| --- | --- |
| `hardest` | The brief cannot settle something: an unknown root cause, concurrency, a risky migration; also a review by another agent |
| `hard` | It needs judgment across several parts; also a unit that only reads and reports |
| `medium` | The brief settles the design. **When in doubt, this one** |
| `mechanical` | Nothing to decide |

Run `bkf models` and do what its first line says. Only the user changes it; when they do in conversation, record it there. A model the user names for a task wins.

## The plan

For more than one unit. `bkf plan new <name>` makes its folder; the user confirms the goal, as `align-intent` defines it, the split and the levels.

- **Independent units run together,** in waves, even when they change the same files. One waits only for what another leaves ready.
- **Look at the ground first.** Name the rules of the app that the feature will pass through (who saves, who closes, who decides what is shown, who counts), and find who owns each. One that lives in several places gets its owner in the first wave, before the feature adds another copy.
- **Every plan is reviewed before the start checkpoint,** by an agent that did not write it, under the [plan review guide](roles/agentic-work-plan-review.md). In `plan-review.md`, in the plan folder, write only what its reviewer should look at first in this plan, launch `bkf unit launch claude` on that file, and correct the briefs from its report yourself.
- **Approving hands the plan to a fresh coordinator,** who has none of what you learned. First write every brief of the first wave, your decisions with `bkf plan decide --rule`, and `Resume`; then run `bkf plan approve <name>`, with `--stay` only when the user asks to keep this chat. When a weaker model will coordinate, write also what a pass looks like, the failures you expect and what it may decide alone.
