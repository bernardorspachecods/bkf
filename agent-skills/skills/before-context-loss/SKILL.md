---
name: before-context-loss
description: Prepare the documents and continuation message needed to resume work after context loss. Use when the user is about to compact or end a session, or a hook announces automatic compaction and gives a continuation file; do not use to hand work to a new chat (use handoff).
disable-model-invocation: true
---

# Before context loss

Choose the mode from the trigger:

- **Automatic:** A hook says the session will be compacted automatically and
  names a continuation file. Check that everything needed to continue is
  written in documents, and write what is missing. Then write one standalone
  post-summary continuation message to the named file, overwriting it. State
  the task in progress, the next step, and the paths of the documents that
  carry the rest (plan, specs, notes, changed files). Point to those documents
  instead of copying them. When a later warning says compaction is close,
  rewrite the message so it matches the current state. Do not ask the user to
  compact; carry on with the task.
- **Manual:** The user is about to compact the chat or end the session. Check
  that everything needed to continue is written in documents, and write what
  is missing. The user will compact the session after. Likely uses are: waiting for 
a long check/test, or the user going away for some time, and compacting avoid 
rereading chached content when he comes back - eitherway the documments have 
to sufice guiding the agent.

When you coordinate an agentic-work plan, the plan is the document to update: write its decisions with `bkf plan decide "<text>"`, adding `--rule <key>` to each one that binds later work, and its next step with `bkf plan resume "<text>"`. The continuation message then names the plan and says to resume with `bkf plan status <name>`, instead of stating the task and the next step itself.
