---
name: before-context-loss
description: Write down what is needed to resume work before the user compacts or ends a session. Use when the user is about to compact or end a session; do not use to hand work to a new chat (use handoff). Automatic compaction needs no skill, because the context hook's warning says what to write.
disable-model-invocation: true
---

# Before context loss

The user is about to compact the chat or end the session, for example while a long check runs or before going away, so that coming back does not reread cached content. Check that everything needed to continue is written down, and write what is missing: the files alone must guide the next agent. This is work in progress, so it goes where the work keeps it (the plan, or a working note), not in the repository's documents.
