---
bkf: document
description: "What the repository's bkf.json declares to the bkf tools, which sections exist and who owns each contract, how a section changes, and how the older name is still read. This document owns the file; the others link to it."
tags: [bkf, tooling, configuration, declaration]
---

# bkf.json

`bkf.json` is a repository's declarations to the bkf tools: one file at the
repository root, written by the repository and read by the bkf tools and the
harness. A change in bkf changes the base: the readers and the rules they apply.
Each repository changes only its declaration, its own `bkf.json`.

## Sections

Each section is one tool's contract; the document named here owns it.

- `worktree`: how a session or a unit's worktree is prepared. Owned by
  [the harness](/agent-skills/harness/harness.md).
- `cell`: how an isolated microVM cell is configured (`version`, `agents`,
  `setup`, `key`, `cpus`, `memory`). Owned by
  [the harness](/agent-skills/harness/harness.md).
- `bridge`: the pnpm scripts a Codex unit may run outside its sandbox, through
  `.plan-porteiro/ponte`. Owned by
  [the Codex launcher](/agent-skills/skills/agentic-work/codex-launch.md).
- `comments`: the paths `bkf comments` and the comments hook pass over. Owned by
  [the commands](/bkf/tooling/commands.md#bkf-comments).
- `visual`: how the repository captures the screens `bkf visual` compares. Owned by
  [the commands](/bkf/tooling/commands.md#bkf-visual).

## Changing it

A new section, or a changed contract of an existing one, carries its own
`"version"` number, and the section's reader checks that number. So one section
can change without touching the others.

## Review

Most readers take the file from `HEAD`, or from a unit's base, not from an
uncommitted working copy. A change counts for them only once it is committed, so
it is reviewed and committed like code.

## Transition

A repository that has not migrated still has `.plan-run.json`, and the readers
read it when `bkf.json` is absent. When both exist, only `bkf.json` counts and
`.plan-run.json` is ignored.
