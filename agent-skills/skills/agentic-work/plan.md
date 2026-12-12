# Plan: more than one unit

Read this when the work is more than one unit. Everything in [SKILL.md](SKILL.md) and [unit.md](unit.md) still holds; this page adds the goal, the split and the contracts between units.

## How the run is set

The implementer and the reviewer are the [defaults](unit.md#one-unit) unless the user named others; do not ask about the way. The one question is who runs the approved plan: [this session or a Sonnet one](#4-who-runs-the-approved-plan).

The run's checkpoints are the start (the goal and the split), the end and an escalation.

## 1. The goal and the units

Write the goal once, as `align-intent` defines the intent, and have the user confirm it and the split.

**Split along the seams of the work** (data, interface, behaviour), not the order of effort.

**Keep units small.** A unit is one change a reviewer can judge in one read. When its Result needs an "and", split it in two. Make mechanical changes (moves, renames, the same edit or search across many files) units of their own, apart from non-mechanical work, written as batches of about 15 files, each a unit whose Result names its files, launched together. About four non-mechanical files is the ceiling. A unit expected to need more than about 55 requests of an implementer (where a Haiku passes 200k tokens of context) is split before it is launched. Do not split a smaller unit for size: each unit also costs the coordinator about as much as a median Haiku unit, so splitting small work costs more than it saves. Parallel units save time, not tokens, unless the wave is reviewed once.

**When the split depends on something you do not know yet,** run a unit that only reads and reports first, with the [reading implementer](unit.md#one-unit).

**Gates** follow the rules in [unit.md](unit.md#gates). Run each gate line once before the first unit, and include the repository's quick check, if it has one.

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

## 4. Who runs the approved plan

Planning needs the stronger model; running a settled plan usually does not. At the start checkpoint, ask the user, in the same message that asks for approval, whether the plan passes to a Sonnet session with effort `high`, and recommend one:

- **Pass it** when the briefs settle every decision the units need.
- **Keep it here** when later briefs depend on what earlier units find, or a wrong call inside a unit would be costly and no gate would catch it.

Approval of the plan alone is not a yes to passing it: without an answer, run it here. When you are not Claude, or already run on Sonnet or a smaller model, do not ask.

**To pass it,** once the user approved the plan and said yes:

1. Complete the plan for a reader without this conversation: every brief written, and every decision, rejected approach and limit agreed here that still binds recorded with `bkf plan decide --rule`.
2. Run `bkf plan approve <name>`, then write `Resume` with `bkf plan resume`: the first wave, the files to read, and anything the user asked about how to run or report.
3. Write this first message to a file in the scratchpad:

   ```text
   Coordinate the agentic-work plan <name> to its end. Read the agentic-work skill, then run `bkf plan status <name>`. The user already approved the goal, the split and the briefs: start at Resume without confirming them again.
   Decide inside the plan and correct a brief's details yourself. Stop and ask the user, here, when the goal, the split, a contract between units or a rule in `In force` would have to change, or when a unit comes back twice for the same problem.
   ```

4. Run `bkf launch claude --dir <this session's checkout> --prompt-file <file> --title "<plan name>" --model sonnet --effort high`.
5. Tell the user that the plan passed and stop. The new session is now the coordinator, with the reviews, the integration and the final report; do not edit the checkout or the plan while it runs. If the user brings a problem of the plan back here, correct the plan and its briefs, and record the change with `bkf plan decide`, while the other session is stopped.

## 5. Hand off when the context fills

When the plan stays with this model but planning used much of the context, hand it at the start checkpoint to a fresh session of the same model and effort. Between waves, any coordinator hands off the same way when more than half the context is used. Otherwise continue in the same conversation. The launch is the one in [section 4](#4-who-runs-the-approved-plan), with your own model and effort.

A fresh coordinator starts with `bkf plan status`, then reads `plan.md` and the files `Resume` lists; it opens `decisions.md` or the reports of closed waves only to answer a specific question.
