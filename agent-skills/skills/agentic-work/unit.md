# Delegated work: roles, the unit and its brief

Work handed to agents is split into units, each implemented, reviewed (and gated where the repository has checks) on its own. **When the work is more than one unit, or `bkf models` gives it to a weaker model than Opus, also read [plan.md](plan.md).**

**A unit is one connected change that a reviewer judges in one read.** Its parts share a decision, a contract or a flow, so whoever does one has to understand the others. Parts that only share a theme, a screen or a folder are separate units: two features under one title are two units, while one feature through every layer is one. A weaker model takes [a smaller piece](plan.md#1-the-goal-and-the-units), even of one connected change. Small leftovers with nothing in common can still share a unit, because each unit costs a brief, a launch, a gate and a review.

## Agentic roles

| Role | Exists to | Protects | Sees |
| --- | --- | --- | --- |
| Coordinator | Own the goal and the contracts: write the briefs and checks, decide within the agreed intent, integrate, report | That the user's intent survives the run | Everything |
| Author (a unit's implementer) | Do the piece of work its brief names and nothing around it | Scope: other pieces rely on what it left alone | Its brief, and its earlier handoff on a retry |
| Reviewer | Stand in for the user on one question: does this work do what the brief asked | Independent judgment | The brief, the work, the check results, and the handoff as leads to verify, never as evidence |

You may hold any other role, never authoring and reviewing the same piece; fixing a [small defect](SKILL.md#small-defects-your-review-finds-fix-them-yourself) your own review found is not authoring it. You write and correct briefs yourself, whatever model the user names for reviews or implementers; only the review of a brief goes to another agent.

## One unit

1. **Brief.** Write it from the request; when the request already says what is wanted, there is no goal or split to confirm. It is all the implementer and the reviewer share, so it stands alone. For code, read `code-work` and its [design.md](../code-work/design.md) first: the implementer applies only the rules of `code-work`, so the design decisions must be in the brief. **Check what the brief says already exists** (how the code behaves, what a document rules, what a guard lets through) against its source before you launch: the implementer builds on it, and a green gate does not catch that it was false. What you cannot check goes in the brief as the first thing to verify, with `BLOCKED` when it is false. When the brief sets a rule that sorts or cuts inputs (a pattern list, a parser's cases, a size or count limit), try it on two or three real inputs too, and write in the brief what you tried and what came out.
2. **Level.** Give each agent's work a [level](#levels), then run `bkf models` and do what its first line says. On `on`, launch with `--level`, without asking. On `ask`, propose a model and effort in one line with the reason, and launch only once the user agrees. A model the user names for a task always wins.
3. **Run it** as [conversation-run.md](conversation-run.md) says.

Leave out a section marked *only when* that does not apply:

~~~markdown
## Result
What exists when this unit is done, and when to stop.

## Owner
*Only when the unit fixes a bug or gives a rule its canonical form.* The one place that owns the rule, and every copy this unit deletes or routes through it, found by searching the whole repository. Where a copy could come back, a test that fails while one remains.

## Start from
*Only when existing code shows the way.* The files to read first (with lines), the code to copy and the known pitfalls; not a list of the files that may change.

## Removes
*Only when the unit deletes files.* `path/to/remove`

## Creates
*Only when the unit adds files.* `path/to/create`

## Out of scope
What this unit must not touch, written by exclusion, never as the list of files that may change. Tests and documents made wrong by the change belong to this unit and are adapted without weakening assertions.

## Gate
*The fence only for a line [Gates](#gates) calls for; otherwise say so in one line.*
```gate
bkf test e2e:sign-in
```

## Criteria
What the reviewer judges that no command checks.
~~~

## Levels

The level is the difficulty left once the brief is written. `bkf models` holds the model of each, and only the user changes it: when they do in conversation ("hard on opus", "back to asking"), run `bkf models set` or `bkf models ask`.

| Level | The unit |
| --- | --- |
| `hardest` | The brief cannot settle something the agent must work out: an unknown root cause, concurrency, a risky migration; also a review |
| `hard` | The design is settled, but the unit needs judgment across several parts; also a unit that only reads and reports |
| `medium` | The brief settles the design and the agent builds it. **When in doubt, this one** |
| `mechanical` | Nothing to decide: renames, moves, the same edit across many files |

A vague brief does not raise the level: fix the brief. When a review sends a unit back because the agent reasoned badly on a good brief, move it up one level and say so in the report.

## Gates

**Where `bkf.json` declares `check` (not off),** `bkf check --fast` is every unit's gate and is added by itself: do not choose tests. Add a line only when a criterion of this unit depends on it, naming only what the unit touches: `bkf test FILE...` or `bkf test KIND:CASE...`. Whole heavy suites run at the merge and in CI, not between units and waves:

- **A whole `slow` step** needs no line: `bkf merge verify` runs it once, when the plan lands.
- **A whole `ci` step,** which `bkf merge verify` leaves out, runs once, in the gate of the plan's last wave, when the plan touches what it covers: add `bkf check STEP` to the brief that `bkf unit wave` writes, before running `bkf unit check` on it.
- **The exception** is a unit whose result is the suite itself, or a fault that only the whole suite shows: its gate names the step, and its brief says which of the two it is.

`bkf unit` refuses any other line and names what it takes.

**Where `check` is off, never invent a gate:** no new test setup, no ad-hoc script, no command guessed from the stack. Use only a check you have seen (a documented script, a test suite, CI) that can decide the unit; otherwise the reviewer judges alone, as for a unit that creates the tests.

A criterion that such a line decides goes in the gate; one that needs a one-off run, such as the old code on the same input, is the reviewer's.
