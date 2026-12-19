# Plan: more than one unit

Read this when the work is more than one unit. Everything in [SKILL.md](SKILL.md) and [unit.md](unit.md) still holds; this page adds the goal, the split and the contracts between units.

## How the run is set

The run's checkpoints are the start (the goal and the split), the end and an escalation.

## 1. The goal and the units

Write the goal once, as `align-intent` defines the intent, and have the user confirm it and the split.

**Split along the seams of the work** (data, interface, behaviour), not the order of effort.

**Keep units small.** A unit is one change a reviewer can judge in one read. When its Result needs an "and", split it in two. Make mechanical changes (moves, renames, the same edit or search across many files) units of their own, apart from non-mechanical work, written as batches of about 15 files, each a unit whose Result names its files, launched together. About four non-mechanical files is the ceiling. A unit expected to need more than about 55 requests of an implementer (where a Haiku passes 200k tokens of context) is split before it is launched. Do not split a smaller unit for size: each unit also costs the coordinator about as much as a median Haiku unit, so splitting small work costs more than it saves. Parallel units save time, not tokens, unless the wave is reviewed once.

**When the split depends on something you do not know yet,** run a unit that only reads and reports first, with the [reading implementer](unit.md#one-unit).

**Gates** follow the rules in [unit.md](unit.md#gates). Where `check` is off, include the repository's quick check, if it has one. Where `bkf check --fast` is the gate, a slow step no brief names runs once, when `bkf merge verify` lands the plan.

**Review the briefs before the start checkpoint when the plan is long and needs much review; you judge which.** A short, simple plan needs no review; if you review it anyway, ask only for flagrant errors. The review is the one unit whose model is not agreed with the user: it runs on Sonnet with effort `high` unless the user named another. For a long plan, it reads with fresh context the plan and briefs. It answers whether the plan serves the goal, any brief is incomplete, any unit is too large, independent units remain in sequence, and an implementer can build each unit on the first attempt from its brief. It also reads `decisions.md` and says whether `In force` lost or contradicts a decision that still binds. Put its findings in the plan; the coordinator itself fixes the briefs from them.

## 2. The full brief

A unit of a plan adds to the minimal brief of [unit.md](unit.md#one-unit) the sections that carry facts between units. A section marked *only when* is left out otherwise.

~~~markdown
## Receives
*Only when an earlier unit leaves something this one needs.* Concrete facts this unit can rely on from earlier units.
```premise
grep -q "photo" db/schema.sql
```

## Leaves ready
*Only when a later unit needs something from this one.* Concrete facts later units can rely on.
~~~

Receives and leaves ready are the contracts between units, the same facts on both sides; the tools read the `premise` fence. **Check each gate line against the state the unit finds and the one it leaves:** a check of a rule a later unit closes cannot pass yet.

**Run independent units in waves.** Units with no dependency form a wave and run in parallel by default, each in its own worktree; units in one wave may change the same files. Run units in sequence only when one receives what another leaves ready, a command its gate needs included. The coordinator integrates the wave: a clean integration needs only the wave's gate. See [conversation-run.md](conversation-run.md) for mechanics.

## 3. Plan state

Create the plan folder with `bkf plan new <name>`, never in the scratchpad. The models the user chose at the start checkpoint go in the Models section with `bkf plan models` (its first line is the coordinator: `coordinator: <model> [<effort>]`), never in `In force`; no unit launches without them. `plan.md` holds what binds the rest of the run, not its history. Record every mid-plan decision with `bkf plan decide` before anyone acts on it: with `--rule <key>` when it binds later work (a rule, an accepted limit, a fact later units rely on), with no key when it only records what happened (a wave closed, a brief corrected), and `--drop <key>` when an entry no longer binds. A rule that replaces another drops it in the same call. A rule keeps to the rule and its reason; the detail goes in a file of the plan folder that the rule names. `bkf plan` refuses a long rule, and any write while `In force`, `Waves` or `Resume` is over its limit: then shrink that section. When a wave closes, its entry in `Waves` shrinks to one line: what it delivered. Rewrite `Resume` with `bkf plan resume` after each wave and at each checkpoint: the run's place, the next step, and the files the next coordinator must read beyond `plan.md` (the next wave's briefs, the reports it builds on). `Resume` is replaced, not added to; what happened goes to `bkf plan decide` with no key. When `bkf plan resume` ends with `next: bkf plan handoff`, run it: it opens a fresh coordinator and closes this session. When a decision changes a brief, edit that brief; units not yet started read its current version.

When the repository has a plans folder, keep its entry for this plan to the idea and one line: `Running in ~/.plan-runs/<repo>/<name>/ since <date>, session <name>`. Write it at the start and remove it at the end; other sessions ask the owning session. At the end, move to their owner documents only the decisions a future agent would undo by mistake, as intent and reason without the date, and remove the line. Copy the plan folder to `records/plans/<name>/` only when it is worth reviewing against the code later; otherwise delete it.

**Approving hands the plan to a fresh coordinator.** When the user approves the start checkpoint, complete the plan and its `Resume`, then run `bkf plan approve <name>`, which takes the coordinator's model and effort from the Models section; pass `--model <model> [--effort <effort>]` only to override it. The coordinator in Models is the model and effort the user chose at the start checkpoint, asked with the models of the units. Add `--stay` only when the user asks to keep this session open. A coordinator whose own brief already approved the plan, launched with no planning context to drop, runs `bkf plan approve <name> --here` instead: the plan moves to running and this session coordinates it. The coordinator reads `plan.md` and the files `Resume` lists, and opens `decisions.md` or the reports of closed waves only to answer a specific question.

**Sonnet judges less well than you,** so its plan carries all the guidance you have: every brief complete, `Start from` included (files with lines, the code to copy, the pitfalls), even where you would leave it out for yourself; in `plan.md`, for each wave, what a pass looks like, the failures you expect and how to fix them, and the decisions it may take alone (anything else is an escalation); and your own decisions recorded with their reason through `bkf plan decide --rule`. The first message points it to all of this.
