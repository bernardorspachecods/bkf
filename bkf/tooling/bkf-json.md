---
bkf: document
description: "What the repository's bkf.json declares to the bkf tools, which sections exist and who owns each contract, and how a section changes. This document owns the file; the others link to it."
tags: [bkf, tooling, configuration, declaration]
---

# bkf.json

`bkf.json` is a repository's declarations to the bkf tools: one file at the
repository root, written by the repository and read by the bkf tools.
A change in bkf changes the base: the readers and the rules they apply.
Each repository changes only its declaration, its own `bkf.json`.

## Sections

Each section is one tool's contract; the document named here owns it.

- `worktree`: how a session or a unit's worktree is prepared. Owned by
  [unit_checkout.py](/bkf/tooling/unit_checkout.py) and
  [bkf prepare](/bkf/tooling/commands.md#bkf-prepare).
- `cell`: opts the repository into isolated microVM cells. `version` (must
  be 1), `agents` (the sbx agent kits, `codex` and/or `claude`, one template
  each; the first also serves gates; default both), `setup` (shell commands
  that warm the template, default none), `key` (repository paths whose content,
  with the section itself, keys the template; default none), `cpus` (default 8)
  and `memory` (`<n>m` or `<n>g`, default `8g`). Owned by
  [unit_cell.py](/bkf/tooling/unit_cell.py).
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
