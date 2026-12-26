# Plan: more than one unit

Read this with [unit.md](unit.md) when the work is more than one unit, or a weaker model than Opus implements it.

## 1. The goal and the units

Create the plan folder with `bkf plan new <name>`, never in the scratchpad. Write the goal once, as `align-intent` defines the intent, and have the user confirm it and the split.

**Split what is not [connected](unit.md), except small leftovers, then size each unit to the model that implements it:** the weaker the model, the smaller the unit. Run `bkf models` before you split; while it says `ask`, propose the model together with the split.

- **A strong model, such as Opus,** takes a whole connected change: every layer it crosses, its callers, its tests and its documents, however many files that is. Split one only when a part depends on what another finds, or when a reviewer could not judge the whole diff in one read. Any other split of a connected change makes the work slower and wastes what the model can do, because each agent sees only its piece.
- **A small model, such as Haiku,** takes a piece of about four non-mechanical files and about 55 requests, where it passes 200k tokens of context, even when that splits a connected change. When the Result needs an "and", split it, unless it lists small leftovers.
- **For a model in between, such as Sonnet,** start from the whole change and split off the parts that need judgment the brief cannot settle.

When this leaves one unit, there is no plan: run it as [one unit](unit.md#one-unit).

**Split along the seams of the work,** not the order of effort: each part can be built, checked and judged on its own.

**Mechanical changes** (moves, renames, the same edit or search across many files) are units of their own when they stand alone or a small model implements them, each naming its files in its Result, in batches that fit the model: about 15 files for a small one. Parallel units save time, not tokens, unless the wave is reviewed once.

**When the split depends on something you do not know yet,** first run a unit that only [reads and reports](unit.md#one-unit).

**Gates** follow [unit.md](unit.md#gates). Where `check` is off, include the repository's quick check, if it has one. When the last wave's gate needs a `ci` step, write it in that wave's entry in `Waves`, where its coordinator finds it.

**Review the briefs before the start checkpoint when the plan is long and needs much review; you judge which.** A short, simple plan needs none; if you review it anyway, ask only for flagrant errors. This review is the one unit whose model is never agreed with the user: launch it with `--level hardest`, or, while `bkf models` says `ask`, with Sonnet and effort `high`, unless the user named another. Its brief goes in the plan folder outside `briefs/`, so launch takes `--dir` and the level or model instead of reading Models. It reads the plan, the briefs and `decisions.md` with fresh context and answers whether the plan serves the goal, any brief is incomplete or says something false about what exists, any unit joins parts that are neither connected nor small leftovers, or is the wrong size for its model, independent units remain in sequence, an implementer can build each unit on the first attempt from its brief, and `In force` lost or contradicts a decision that still binds. Put its findings in the plan and fix the briefs from them yourself.

## 2. The full brief

A unit of a plan adds to the [brief](unit.md#one-unit) the contracts between units, the same facts on both sides:

~~~markdown
## Receives
*Only when an earlier unit leaves something this one needs.* Concrete facts this unit can rely on, with a command that proves them. Name only what it cannot do without: in `fast`, this alone decides when the unit can launch.
```premise
grep -q "photo" db/schema.sql
```

## Leaves ready
*Only when a later unit needs something from this one.* Concrete facts later units can rely on.
~~~

**Check each gate line against the state the unit finds and the one it leaves:** a check of a rule a later unit closes cannot pass yet.

**Run independent units in waves,** in parallel by default; units in one wave may change the same files. Run units in sequence only when one receives what another leaves ready, a command its gate needs included.

## 3. Models and approval

Before the start checkpoint, write each unit's [level](unit.md#levels) with its reason in the Models section with `bkf plan models` (`default: medium`, then `u3: hard (<reason>)` for each exception), and show the levels at the checkpoint. While `bkf models` says `ask`, propose models there instead, and write the ones the user chose, the coordinator's among them. A unit with a level follows `bkf models` at each launch, so a change by the user reaches a running plan. Models never go in `In force` or `Resume`. Record decisions and write `Resume` as [conversation-run.md](conversation-run.md#record-decisions) says.

**Approving hands the plan to a fresh coordinator.** When the user approves the start checkpoint, complete the plan and its `Resume`, then run `bkf plan approve <name>`. Add `--stay` only when the user asks to keep this session open. A coordinator whose own brief already approved the plan uses `--here` instead.

**When a weaker model than you will coordinate the plan,** the plan carries all the guidance you have: every brief complete, `Start from` included, even where you would leave it out for yourself; in `plan.md`, for each wave, what a pass looks like, the failures you expect and how to fix them, and the decisions it may take alone (anything else is an escalation); and your own decisions recorded with their reason through `bkf plan decide --rule`.
