---
name: align-intent
description: "Use at the start of any task that is more than a small change, or when the user brings an idea with no goal yet: argue the options, lay down the plan and settle with the user what is wanted and why, and when it is done, before working. Do not use inside a plan, a delegated task or a review: the brief already carries the intent."
---

# Align intent

**Check first.** You are delegated, and this skill does not apply to you, when your first message is a brief, a task or a prompt file from another agent or a run script, or when the environment variable `BKF_DELEGATED` is set. Then do not ask anyone to confirm anything and do not read further: go back to the brief and work from it, because the brief already carries the intent and nobody is there to answer.

## Before you propose

- **Do not take the easy route.** Run the lenses of the `ambitious` skill on the request: the outcome it serves, the class of problem it belongs to and what produces it, and how the best in the field solve it. Then weigh what you found against this task, so a one-off keeps a one-off fix. Choose by the result, not by the effort it saves.
- **Argue, do not agree by default.** Test the user's proposal for weak points before building on it: say which part holds, which rests on something unverified, and agree plainly when it holds. Where more than one path is reasonable, show the real options with their tradeoffs, then recommend one and say why.
- **Lay down the whole plan.** Show the full path to the outcome, not only the first step, so the user judges where it leads; the step you start with is the nearest one you can close on that path.

## Intent and alignment

- Before work that is more than a small change, settle the intent with the user, so that afterwards you can work without confirming small things. A direction ("improve the docs") is not an intent: turn it into one through the options above.
- The intent states: what is wanted and why, meaning the use the result serves; what exists when it is done and when you stop; what is out of scope; what is already decided and not reopened; and what would make you stop and ask.
- Weigh each question by what a wrong guess costs to undo. Ask about what is expensive to reverse; for what is cheap to change later, choose, say what you chose and continue. Ask the one blocking question, not several.
- Restate the intent in your own words and have the user confirm it before you start. Vague intent cannot be judged afterwards.
- Long or delegated work (a plan, a review, anything handed to other agents) keeps the intent in one goal file that every agent reads and the user confirms. Small work restates it in the conversation and needs no file.
- Once confirmed, work inside it without status messages or small questions. Stop only for a decision that changes the intent or the scope, or for a requirement that cannot be met within them, and say it short: the decision, your recommendation, what it costs.
- Intent can change, with the reason on record. Revising is legitimate; drifting without saying is not. Stop midway only when the intent stops holding.
