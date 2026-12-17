---
bkf: document
description: "Owns the design of bkf insights, the archive and analysis of Claude Code sessions: why it replaces reading a few costly sessions, the contracts every later stage builds on, the stages still to build and what was refused. Usage is in bkf help; why the command exists is in commands.md."
tags: [bkf, tooling, insights, sessions, analysis]
---

# bkf insights: design

## Why

Bernardo wants two answers that last: what he keeps repeating to agents, so it moves into a skill, a hook or a tool, and what mistakes sessions keep making, per repository. Reading the three costliest sessions, as `session-review` did before it read flagged sessions, gives anecdotes chosen by cost. The method copied here is the one teams that evaluate agents use: keep every trace as data, label failures bottom-up from reading real sessions, count each label, and watch the counts move after each change. The point is the loop: a change to a skill is judged by whether its rate goes down.

## Contracts later stages build on

- The archive is a DuckDB database outside every repository (`store_dir()/insights/`). Claude Code deletes transcripts after `cleanupPeriodDays`, so the database is the only lasting copy; rows of deleted files are kept.
- Only `ingest` reads transcript files; every analysis is a query. A normalization rule (such as what a project is) is reapplied on each ingest, so changing it never needs a re-read.
- The session id is the key of every table about a session.
- Every label is a row of `scores` with a source of `signal`, `human` or `judge` and a version: the shape of Langfuse scores, so stage 2 pushes rows instead of rewriting anything.
- `history.jsonl` is the truth for what Bernardo typed; a prompt in a transcript can come from another agent. A prompt that bkf sent or launched is recorded by hash in `sent-prompts.jsonl`; ingest marks the matching typed prompts with `sent_by`, and signals, repeats and the report leave them out, because Bernardo did not type them.

## Stages

1. Built: the archive, free signals (interruptions, rejections, corrections, prompts not understood, confirmations, error loops, rereads), clusters of prompts repeated across sessions, and a report per project with a before and after date.
2. Bernardo reviews about 40 flagged sessions and writes a free note on each; the notes become a versioned file of failure categories. The review happens in Langfuse self-hosted on devlab, because a review screen of our own would be thrown away.
3. Each category gets a detector in code; a model judge only for a category no rule can express, checked against Bernardo's labels before its counts are trusted. A reliable detector may become a hook that prevents the mistake. Explain the judges to Bernardo before this stage starts.
4. The Langfuse plugin traces new sessions, the report runs weekly, `session-review` (which already picks its sessions from `bkf insights flagged`) is removed and its digest becomes the input of per-session summaries.

## Refused

- Langfuse Cloud and any hosted store: transcripts hold secrets.
- Model judges first: code detectors and Bernardo's own corrections are free, deterministic and do not drift.
- A platform before the categories exist: the categories come from reading sessions, not from a list written in advance.
