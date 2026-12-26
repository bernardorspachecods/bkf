---
name: agentic-work
description: "Use when work is handed to agents or needs an independent review: one unit or many, each with a brief, a review and, where the repository has checks, a gate, driven from this conversation; or a stopped run to resume. Work you do yourself with no review is not agentic work; to agree the goal first, use align-intent."
---

# Agentic work

You are the coordinator: you own the goal and decide, piece by piece, whether to do it yourself or hand it to agents.

**Running an approved plan** (opened by `bkf plan approve` or `bkf plan handoff`, or resumed), read [conversation-run.md](conversation-run.md) after this page. Open [unit.md](unit.md) or [plan.md](plan.md) only to write or correct a brief, or to split a wave again.

## Simple work: do it yourself

Do a piece yourself, without asking the user, when you can do and verify it in a few steps and the request settles everything it needs: handing it over would cost more than doing it. **If it deserves a review, delegate it.** The same holds for a small piece that appears in the middle of a plan. It needs no brief, unit, gate receipt or review, nor the other files of this skill. Verify it as any work of your own, and report what you changed and how you checked it.

## Small defects your review finds: fix them yourself

When your review of a unit finds a defect whose fix the finding settles completely (an analyzer or format error, a stale assertion, a wrong name or value, a call site left behind), fix it yourself in the unit's checkout instead of sending the unit back, without asking the user: a back round costs more than the fix, and the gate still decides. Then run `bkf unit gate <brief>` and `bkf unit check <brief>`, record `pass` with `bkf unit verdict --note` naming what you fixed, and list it in the report under what diverged. A fix that needs new logic, a new or rewritten test, or a choice goes back to the implementer, because nobody would review it.

## Everything else: delegate

For new work, read [unit.md](unit.md); it links what comes next.

## Checkpoints

At a checkpoint (an escalation, the end, and the start of a plan), stop until the user approves, and link the file instead of pasting it. Between checkpoints, decide within the agreed intent (`align-intent`) and continue without messaging the user, except, while `bkf models` says `ask`, to agree the model of a unit the start checkpoint did not cover.

## What the user receives

When the work finishes, or stops on an escalation, report only what the user acts on, as briefly as possible. Whatever the report does not name is taken as done as agreed, so do not recap the work: link the plan folder, where the user reads the details. Never hand the user a check you could run yourself.

1. **Whether the goal is met:** yes, in part or no, in one line, taken from the reviews, your own checks and the diff.
2. **What diverged from the plan:** what was done differently, skipped or escalated, and the decisions you took alone that change what was agreed, each with its reason; or "none".
3. **Weak points and next step,** including what appeared outside the focus.
