---
name: before-context-loss
description: Prepare the documents needed to resume work before the user compacts or ends a session. Use when the user is about to compact or end a session; do not use to hand work to a new chat (use handoff). Automatic compaction needs no skill, because the context hook's warning says what to write.
disable-model-invocation: true
---

# Before context loss

The user is about to compact the chat or end the session, for example while a long check runs or before going away, so that coming back does not reread cached content. Check that everything needed to continue is written in documents, and write what is missing: the documents alone must guide the next agent.

When you coordinate an agentic-work plan, the plan is the document to update: write its decisions with `bkf plan decide "<text>"`, adding `--rule <key>` to each one that binds later work, and its next step with `bkf plan resume "<text>"`.
