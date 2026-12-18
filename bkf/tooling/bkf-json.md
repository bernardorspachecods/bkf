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

Every section must be present. A section the repository does not use is
`{"off": "<reason>"}`, and the readers treat it as an absent section. `security`
cannot be off.

- `worktree`: how a session or a unit's worktree is prepared: `prepare` commands, `copy`
  paths (applied only by `bkf unit worktree`, never to a session), `launch`, `true` by
  default, which `false` turns off for a session, and `inputs`, git pathspecs from the
  repository root (typically lockfiles) that need `prepare` commands: when a tracked file
  they match changes, [bkf check](/bkf/tooling/commands.md#bkf-check) prepares the tree
  again before its steps. Owned by
  [unit_checkout.py](/bkf/tooling/unit_checkout.py) and
  [bkf prepare](/bkf/tooling/commands.md#bkf-prepare).
- `bridge`: the pnpm scripts a launched unit may run outside its sandbox, through
  `.plan-porteiro/ponte`. Owned by
  [bkf unit launch](/bkf/tooling/commands.md#bkf-unit).
- `check`: the repository's tests and checks, with the paths each one reads. Read from
  the working copy, so that an edited step is tested before it is committed. Owned by
  [the commands](/bkf/tooling/commands.md#bkf-check).
- `comments`: the paths `bkf comments` and the comments hook pass over. Owned by
  [the commands](/bkf/tooling/commands.md#bkf-comments).
- `security`: the variables an env file may hold that `bkf security` cannot prove
  worthless by their value, and the findings the repository accepts, each with its
  reason. Owned by [the commands](/bkf/tooling/commands.md#bkf-security).
- `visual`: how the repository captures the screens `bkf visual` compares. Owned by
  [the commands](/bkf/tooling/commands.md#bkf-visual).
- `release`: the environments a release can name, each with the `run` command the CI
  workflow executes for it; version 2 adds an optional `after`, the environment it is
  promoted from; a release of it needs a successful run of that environment at the
  same commit. Owned by [bkf release](/bkf/tooling/commands.md#bkf-release).
- `open`: the targets `bkf open` shows the user, each one way to do it: a server it
  starts or reuses, with the line it prints when ready (and the URL to open, when it
  has one), or a task it runs. Ports belong to the repository: a server's command
  picks its own port per checkout and prints the URL in its ready line, so two
  checkouts never share a fixed port; bkf never picks, frees or kills anything on a
  port. Read from the working copy, like `check`. Owned by [the commands](/bkf/tooling/commands.md#bkf-open).

## Changing it

A new section, or a changed contract of an existing one, carries its own
`"version"` number, and the section's reader checks that number. So one section
can change without touching the others.

## Review

Most readers take the file from `HEAD`, or from a unit's base, not from an
uncommitted working copy. A change counts for them only once it is committed, so
it is reviewed and committed like code.
