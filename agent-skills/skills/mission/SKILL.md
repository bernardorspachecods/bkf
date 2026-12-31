---
name: mission
description: "Run a task as a mission: agree the intent with the user, then work alone and without messages through the repository's workflow and checks, and hand back one final report with what only the user can decide. Use only when the user invokes it, at the start of a task or midway when they leave; do not use for small or quick sessions."
disable-model-invocation: true
---

# Mission

The user is here twice: at the start, to agree the intent, and at the end, to read one report and decide.

1. **Intent.** Follow `align-intent`. When the work needs a plan, write it before the user confirms, so one confirmation covers both. Once the intent is agreed, send two lines:
   - **Stops for good:** where you stop and do not continue without the user;
   - **Needed now:** what you need from them to avoid that stop. If it is "nothing", start without asking for a go.
2. **Work.** Follow `agentic-work`, with `code-work` for code. Send nothing until the report, not even a checkpoint that only informs; when the harness asks for an update, answer in one line. A decision only the user can take is a message whose first line starts with `**Decision:**`.
3. **Report.** First close every weak point that is not the user's to decide, at its cause, as `agentic-work` says under "Weak points are work", also when the mission had no plan and when it widens the scope. The report is the one of `agentic-work`, its first line starts with `**Goal met:**`, and it ends with what the user has to decide or whether to close with `bkf merge --close`.
4. **After.** Corrections and the close run as the same mission, and each turn ends with a report of only what changed, with the same first line.
