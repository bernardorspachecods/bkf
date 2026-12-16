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

1. **Brief.** Write it from the request; when the request already says what is wanted, there is no goal or split to confirm. The brief is all the implementer and the reviewer share, so it stands alone. For code, read `code-work` and its [design.md](../code-work/design.md) first: the implementer applies only the rules of `code-work` and stays inside the brief, so the design decisions must be in the brief.
2. **Implementer and reviewer.** Use these defaults without asking; only the user changes them, and you never switch them yourself.

   | You are | Implementer | Reviewer |
   | --- | --- | --- |
   | Claude | `bkf unit launch codex` (its defaults: `gpt-6-luna`, effort `high`) | you |

   A unit that only reads and reports takes the model that [reviews the briefs](plan.md) as its implementer: `bkf unit launch claude --model sonnet --effort high`. A `codex` implementer never gets a Sol model unless the user says.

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
*Only when the repository already has a check that applies; otherwise omit the fence and say so in one line.*
```gate
pnpm test:unit
```

## Criteria
What the reviewer judges that no command checks.
~~~

The tools read the `gate` fence and the Removes and Creates sections; a section marked *only when* is left out otherwise. They do not read Start from.

Plan state and briefs never go in the scratchpad; [plan.md](plan.md) says where they live.

## Gates

**Where `bkf.json` declares `check` (not off), the gate is `bkf check --fast`,** which picks the steps from what the unit changed: do not choose tests. Add a command only for a criterion of this unit that no declared step decides.

**Where `check` is off, gates are optional.** Use one only where the repository clearly already has tests or checks that can decide the unit, commands you have seen (a documented script, a test suite, CI). Never invent a gate: no new test setup, no ad-hoc `grep` or script, no command guessed from the stack. With nothing that applies, the reviewer alone judges the unit (so does a unit that creates the tests). A criterion such a command decides goes in the gate, however slow (an end-to-end run, a journey against the running app); a criterion that needs a one-off run, such as the old code on the same input, is the reviewer's. An implementer's report is never the proof of either. **The gate leaves a receipt:** the implementer runs it after its final edit, as often as it takes to go green, through a tool that leaves a receipt; the check and the reviewer use the receipt and never repeat it. Any later edit, yours too, brings the gate back. Never run a unit's gate commands by hand outside the check.
