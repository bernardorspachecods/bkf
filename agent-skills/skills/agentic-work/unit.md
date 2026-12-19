# Delegated work: roles, the unit and its brief

Read this when a piece of the work is not simple (see [SKILL.md](SKILL.md)). Work handed to agents is split into units, each implemented, reviewed (and gated where the repository has checks) on its own: pass, back or escalate. A unit is one change a reviewer judges in one read. **When the work is more than one unit, also read [plan.md](plan.md)** (the goal, the split, the contracts between units).

## Agentic roles

| Role | Exists to | Protects | Sees |
| --- | --- | --- | --- |
| Coordinator | Own the goal and the contracts: write the briefs and checks, decide within the agreed intent, close small gaps once the user agrees ([SKILL.md](SKILL.md#simple-work-do-it-yourself-if-the-user-agrees)), fix the small defects its review settles ([SKILL.md](SKILL.md#small-defects-your-review-finds-fix-them-yourself)), integrate parallel units, write the report | That the user's intent survives the run | Everything |
| Author | Do the piece of work its brief names and nothing around it | Scope: other pieces rely on what it left alone | Its brief, and its earlier handoff on a retry |
| Reviewer | Stand in for the user on one question: does this work do what the brief asked | Independent judgment | The brief, the work and the check results; never the author's reasoning or handoff |

You are the coordinator; a unit's author is its implementer. You may hold any other role, never authoring and reviewing the same piece; fixing a small defect your own review found ([SKILL.md](SKILL.md#small-defects-your-review-finds-fix-them-yourself)) is not authoring it. Only the review of a brief goes to another agent: the coordinator writes and corrects briefs itself, whatever model the user names for reviews or implementers. Every unit is reviewed; only the user can waive a review, and the report says so. A failed or escalated unit is not a block: read the rounds, fix the cause (usually the brief or the inputs), and resume. Before acting on a `BLOCKED`, rerun the command it cites: a claim about what the repository has or lacks can be wrong. If an agent cannot proceed without missing guidance or a major assumption, ask the user. When the user agrees that you implement, work under the [implementation guide](roles/agentic-work-implementation.md).

## One unit

1. **Brief.** Write it from the request; when the request already says what is wanted, there is no goal or split to confirm. The brief is all the implementer and the reviewer share, so it stands alone. For code, read `code-work` and its [design.md](../code-work/design.md) first: the implementer applies only the rules of `code-work` and stays inside the brief, so the design decisions must be in the brief. When the brief sets a rule that sorts or cuts inputs (a pattern list that decides what is allowed, a parser's cases, a size or count limit), try it on two or three real inputs first and write in the brief what you tried and what came out: a rule that reads right on paper can admit or drop nearly every real input, and a green gate does not catch that.
2. **Implementer and reviewer.** Decide them with the user, by the unit's difficulty: propose a model and effort for each in one line with the reason, and launch only once the user agrees. You are the reviewer unless the user names another.

   A unit that only reads and reports starts from the model that [reviews the briefs](plan.md): `bkf unit launch claude --model sonnet --effort high`. In a plan, agree them for every unit at the start checkpoint.

3. **Run it** as [conversation-run.md](conversation-run.md) says: begin, implement, check, act on the result.

~~~markdown
## Result
What exists when this unit is done, and when to stop.

## Owner
*Only when the unit fixes a bug or gives a rule its canonical form.* The one place that owns the rule, and every copy this unit deletes or routes through it, found by searching the whole repository. Where [Gates](#gates) allow a command of your own, a search that fails while a copy remains.

## Start from
*Only when existing code shows the way.* The files to read first (with lines), the code to copy and the known pitfalls. A list to read, not a list of the files that may change.

## Removes
*Only when the unit deletes files.* `path/to/remove`

## Creates
*Only when the unit adds files.* `path/to/create`

## Out of scope
What this unit must not touch, written by exclusion, never as the list of files that may change. Tests and documents made wrong by the change belong to this unit and are adapted without weakening assertions.

## Gate
*Only when a criterion depends on a command the gate does not run by itself ([Gates](#gates)); otherwise omit the fence and say so in one line.*
```gate
bkf check e2e
```

## Criteria
What the reviewer judges that no command checks.
~~~

The tools read the `gate` fence and the Removes and Creates sections; a section marked *only when* is left out otherwise. They do not read Start from.

## Gates

**Where `bkf.json` declares `check` (not off), `bkf unit` runs `bkf check --fast` as every unit's gate,** before the brief's own lines: do not choose tests. Add a line only where a criterion of this unit depends on it. Where `check` is version 2, that line is a declared `slow` or `ci` step by name or `bkf test` of specific files, and you never write another command ([what `bkf unit` takes](../../../bkf/tooling/commands.md#bkf-unit)); in version 1, write one only for a criterion no declared step decides.

**Where `check` is off, gates are optional.** Use one only where the repository clearly already has tests or checks that can decide the unit, commands you have seen (a documented script, a test suite, CI). Never invent a gate: no new test setup, no ad-hoc `grep` or script, no command guessed from the stack. With nothing that applies, the reviewer alone judges the unit (so does a unit that creates the tests). A criterion such a command decides goes in the gate, however slow (an end-to-end run, a journey against the running app); a criterion that needs a one-off run, such as the old code on the same input, is the reviewer's. An implementer's report is never the proof of either. **The gate leaves a receipt** that the check and the reviewer use instead of [running it again](conversation-run.md#one-unit).
