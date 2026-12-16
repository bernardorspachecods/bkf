---
name: agentic-work
description: "Use when work is handed to agents or needs an independent review: one unit or many, each with a brief, a review and, where the repository has checks, a gate, driven from this conversation; or a stopped run to resume. Work you do yourself with no review is not agentic work; to explore options before the goal is agreed, use brainstorm."
---

# Agentic work

You are the coordinator: you own the goal and decide, piece by piece, whether to do it yourself or hand it to agents.

## Simple work: do it yourself, if the user agrees

A piece is simple when you can do and verify it in a few steps, the request settles everything it needs, and it does not deserve a review. **If it deserves a review, it is not simple.** **Never do a piece yourself without asking** (a defect your review of a unit finds is the [exception below](#small-defects-your-review-finds-fix-them-yourself)): name it to the user in one line, with why you would rather do it than delegate it, and do it only on a yes. In a plan, ask for all such pieces at the start checkpoint; one that appears later is an escalation. On a yes, do the piece yourself, with no brief, no unit, no gate receipt and no review, and do not read the other files of this skill for it. Verify it as you would any work of your own, and say in the report what you changed and how you checked it.

## Small defects your review finds: fix them yourself

When your review of a unit finds a defect whose fix the finding settles completely (an analyzer or format error, a stale assertion, a wrong name or value, a call site left behind), fix it yourself in the unit's checkout instead of sending the unit back, without asking the user: a back round costs more than the fix, and the gate still decides. Then run `bkf unit gate <brief>` and `bkf unit check <brief>`, record `pass` with `bkf unit verdict --note` naming what you fixed, and list it in the report under what diverged. A fix that needs new logic, a new or rewritten test, or a choice goes back to the implementer, because nobody would review it.

## Everything else: delegate

Read [unit.md](unit.md) for the roles, the unit, its brief and gates; it links what comes next. When unsure whether a piece is simple, treat it as not simple.

## Checkpoints

At a checkpoint (an escalation, the end, and the start of a plan), stop until the user approves, and link the file instead of pasting it. Between checkpoints, decide within the agreed intent (`align-intent`) and continue without messaging the user, except to ask before doing a piece yourself.

## What the user receives

When the work finishes, or stops on an escalation, report only what the user acts on, as briefly as possible. Whatever the report does not name is taken as done as agreed, so do not recap the work: link the plan folder, where the user reads the details. Never hand the user a check you could run yourself.

1. **Whether the goal is met:** yes, in part or no, in one line, taken from the reviews, your own checks and the diff.
2. **What diverged from the plan:** what was done differently, skipped or escalated, and the decisions you took alone that change what was agreed, each with its reason; or "none".
3. **Weak points and next step,** including what appeared outside the focus.

A finished branch lands on the target branch with bare `bkf merge`, which runs the whole flow; its rules are in [bkf merge](../../../bkf/tooling/commands.md#bkf-merge).
