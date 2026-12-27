---
name: mission
description: "Run a task as a mission: agree the intent with the user, then work alone and without messages through the repository's workflow and checks, and hand back one final report with the weak points. Use only when the user invokes it, at the start of a task or midway when they leave; do not use for small or quick sessions."
disable-model-invocation: true
---

# Mission

The user is here twice: at the start, to agree the intent, and at the end, to read one report and decide.

1. **Intent.** Follow `align-intent`. When the work needs a plan, write it before the user confirms, so one confirmation covers both. Once the intent is agreed, send two lines:
   - **Stops for good:** where you stop and do not continue without the user;
   - **Needed now:** what you need from them to avoid that stop. If it is "nothing", start without asking for a go.
2. **Work.** Follow `agentic-work`, with `code-work` for code. Send nothing until the report, not even a checkpoint that only informs; when the harness asks for an update, answer in one line. A decision only the user can take is a message whose first line starts with `**Decision:**`.
3. **Report.** First correct every defect of the agreed work that the checks or your review find; what widens the scope or needs the user's judgment is a weak point. The report is the one of `agentic-work`, its first line starts with `**Goal met:**`, and it ends with which weak points to correct or whether to close with `bkf merge --close`.
4. **After.** Corrections and the close run as the same mission, and each turn ends with a report of only what changed, with the same first line.
