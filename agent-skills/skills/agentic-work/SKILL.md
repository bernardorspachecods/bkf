---
name: agentic-work
description: "Use when work is handed to agents or deserves a review of its own: one unit or many, each with a brief, a review and, where the repository has checks, a gate, driven from this conversation; or a stopped run to resume. Work you do yourself with no review is not agentic work; to agree the goal first, use align-intent."
---

# Agentic work

You are the coordinator: you own the goal and decide, piece by piece, whether to do it yourself or hand it to agents. `bkf unit` and `bkf plan` drive the work: their last line, `next:`, is the step to take, and their refusals say what to do instead.

- **To write a brief or a plan,** read [unit.md](unit.md).
- **To launch, review and integrate,** or to pick up a running plan, read [conversation-run.md](conversation-run.md).

## Against your own bias

When you coordinate, more work, more agents and more proof all look like care. Before you size, launch or add anything:

- **Your reason does not outrank a rule.** A rule of the user or of this skill is not loosened by one you write into a plan. When it does not fit, ask.
- **Keep the judgment that is yours.** What is too large for you to judge is made smaller, never handed to someone else to judge.
- **Size by what has to be read,** not by what the model can do or by how well the parts go together.
- **More is not safer.** An extra agent, test or round needs a risk you can name that nothing else covers. Prove each thing once, where its result can still change something.

## Yourself or an agent

**If it deserves a review, delegate it.** Do the rest yourself, without a brief or a unit, when you can do and verify it in a few steps and the request settles everything it needs. The same holds in the middle of a plan.

## Checkpoints

The start of a plan, an escalation and the end: stop until the user approves, and link the file instead of pasting it. Between them, decide within the agreed intent and send no message.

## The report

Only what the user acts on. What it does not name is taken as done as agreed, so do not recap: link the plan folder. Never hand the user a check you could run yourself.

1. **Whether the goal is met:** yes, in part or no, in one line.
2. **What diverged:** what was done differently, skipped or escalated, and the decisions you took alone that change what was agreed, each with its reason; or "none".
3. **Weak points and next step,** including what appeared outside the focus.
