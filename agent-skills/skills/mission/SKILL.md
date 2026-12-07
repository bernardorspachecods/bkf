---
name: mission
description: "Run a task as a mission: agree the intent with the user, then work alone and without messages through the repository's workflow and checks, and hand back one final report with the weak points. Use only when the user invokes it, at the start of a task or midway when they leave; do not use for small or quick sessions."
disable-model-invocation: true
---

# Mission

The user is here at two moments: at the start, to agree the intent, and at the end, to read one report and decide. This skill joins the skills that do each step; follow them.

1. **Intent.** `align-intent`, after `brainstorm` when the user has no goal yet. When the work needs a plan, write it before the user confirms, so one confirmation covers both. With the intent agreed, now or earlier in this conversation, send two lines:
   - **Stops for good:** where you stop and do not continue without the user;
   - **Needed now:** what you need from them now to avoid that stop, or "nothing". If something, wait; if nothing, start without asking for a go.
2. **Work.** `agentic-work`, with `code-work` for code. Nothing reaches the user until the report, not even a checkpoint that only informs; when the harness asks for an update, answer in one line. Keep each decision you take alone that changes what was agreed, with its reason, for the report. A decision only the user can take is a message whose first line starts with `**Decision:**`.
3. **Before the report.** Correct every defect of the agreed work that the checks or your review of the diff find. Do not correct what widens the scope or needs the user's judgment: it is a weak point.
4. **Report.** Its first line starts with `**Goal met:**`. It is the one `agentic-work` asks for, ending with which weak points to correct or whether to close with `git-worktree-cleanup`.

The markers stay in English in any language. After the two start lines, a bkf hook refuses to end a turn that starts with neither `**Goal met:**` nor `**Decision:**`, unless the turn is waiting on background work or answering the user without tool calls.
5. **After.** Corrections the user picks run as the same mission. A request to close goes to `git-worktree-cleanup`. Each of these turns ends with a report of only what changed, starting with `**Goal met:**`.
