# Plan: more than one unit

Read this when the work is more than one unit. Everything in [SKILL.md](SKILL.md) and [unit.md](unit.md) still holds; this page adds the goal, the split and the contracts between units.

## How the run is set

The implementer and the reviewer are the [defaults](unit.md#one-unit) unless the user named others; do not ask about them.

The run's checkpoints are the start (the goal and the split), the end and an escalation.

## 1. The goal and the units

Write the goal once, as `align-intent` defines the intent, and have the user confirm it and the split.

**Split along the seams of the work** (data, interface, behaviour), not the order of effort.

**Keep units small.** A unit is one change a reviewer can judge in one read. When its Result needs an "and", split it in two. Make mechanical changes (moves, renames, the same edit or search across many files) units of their own, apart from non-mechanical work, written as batches of about 15 files, each a unit whose Result names its files, launched together. About four non-mechanical files is the ceiling. A unit expected to need more than about 55 requests of an implementer (where a Haiku passes 200k tokens of context) is split before it is launched. Do not split a smaller unit for size: each unit also costs the coordinator about as much as a median Haiku unit, so splitting small work costs more than it saves. Parallel units save time, not tokens, unless the wave is reviewed once.

**When the split depends on something you do not know yet,** run a unit that only reads and reports first, with the [reading implementer](unit.md#one-unit).

**Gates** follow the rules in [unit.md](unit.md#gates). Run each gate line once before the first unit, and include the repository's quick check, if it has one. Where `bkf.json` declares `check` (not off), every unit and wave runs `bkf check --fast`; the slow steps run once, when `bkf merge verify` lands the plan.

**Review the briefs before the start checkpoint when the plan is long and needs much review; you judge which.** A short, simple plan needs no review; if you review it anyway, use `--model haiku --effort medium` and ask only for flagrant errors. For a long plan, a unit that only reads, on Sonnet with effort `high` (Hydrogen with effort `high` when you are `agy`) unless the user names another, reads with fresh context the plan and briefs. It answers whether the plan serves the goal, any brief is incomplete, any unit is too large, independent units remain in sequence, and an implementer can build each unit on the first attempt from its brief. It also reads `decisions.md` and says whether `In force` lost or contradicts a decision that still binds. Put its findings in the plan; the coordinator itself fixes the briefs from them.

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

**Run independent units in waves.** Units with no dependency form a wave and run in parallel by default, each in its own worktree; units in one wave may change the same files. Run units in sequence only when one receives what another leaves ready, a command its gate needs included. The coordinator integrates the wave: a clean integration needs only the wave's gate. Send a hand-resolved conflict to a reviewer as the resolution diff, judged against both briefs. See [conversation-run.md](conversation-run.md) for mechanics.

## 3. Plan state

Create the plan folder with `bkf plan new <name>`, never in the scratchpad: it holds `plan.md`, `briefs/` and `units/`, and it stays pending until the user approves the start checkpoint, when `bkf plan approve <name>` moves it to the running root. `plan.md` holds what binds the rest of the run, not its history: the goal and done condition, the `In force` section, waves, gate lines and one `Resume` section. Record every mid-plan decision with `bkf plan decide` before anyone acts on it; the command keeps the dated log in `decisions.md`. Add `--rule <key>` when the decision binds later work (a rule, an accepted limit, a fact later units rely on): it sets that key's entry in `In force`, so a changed decision replaces the old one instead of piling up next to it. `--drop <key>` removes an entry that no longer binds. A decision that only records what happened, such as a wave closed or a brief corrected, takes no key. Unit states are not kept there: `bkf plan status` reads them from the unit folders. Rewrite `Resume` with `bkf plan resume` after each wave and at each checkpoint: the run's place, the next step, and the files the next coordinator must read beyond `plan.md` (the next wave's briefs, the reports it builds on). When a decision changes a brief, edit that brief; units not yet started read its current version.

When the repository has a plans folder, keep its entry for this plan to the idea and one line: `Running in ~/.plan-runs/<repo>/<name>/ since <date>, session <name>`. Write it at the start and remove it at the end; other sessions ask the owning session. At the end, move to their owner documents only the decisions a future agent would undo by mistake, as intent and reason without the date, and remove the line. Copy the plan folder to `records/plans/<name>/` only when it is worth reviewing against the code later; otherwise delete it.

**Pass the approved plan to Sonnet when the user says so.** If you are a Claude model above Sonnet, ask at the start checkpoint. On a yes, approve the plan, complete it and its `Resume`, and run `bkf launch claude --dir <this checkout> --prompt-file <file> --model sonnet --effort high`, with a first message that says to coordinate plan `<name>` with this skill and that the user already approved it. Then stop: that session is the coordinator.

**A plan for Sonnet carries all the guidance you have.** Sonnet judges less well than you, so whatever the plan leaves to its judgment it may decide worse. Before launching it, write every brief complete, Start from included (files with lines, the code to copy, the pitfalls), even where you would leave it out for yourself. In `plan.md`, say for each wave what a pass looks like, the failures you expect and how to fix them, and which decisions Sonnet may take alone; anything else goes to the user as an escalation. Record every decision you took, with its reason, through `bkf plan decide --rule`, so `In force` holds them. The first message points Sonnet to all of this.

**Hand off with a complete plan.** Otherwise, at the start checkpoint, hand the plan to a fresh session of the same model when planning used much of the context. Between waves, hand off when more than half the context is used. Otherwise continue in the same conversation. A fresh coordinator starts with `bkf plan status`, then reads `plan.md` and the files `Resume` lists; it opens `decisions.md` or the reports of closed waves only to answer a specific question.
