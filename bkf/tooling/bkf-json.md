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
  `.plan-porteiro/ponte`, in a repository whose `check` is version 1. With version 2,
  units verify through bkf: the bridge needs no section, and one that lists pnpm
  scripts is refused at launch. Owned by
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

## Check version 2

`check.version` is 1 or 2, and `bkf validate` accepts both. Version 2 has every key of
version 1, requires `budgets` and `tests`, and allows `ci` and `kind` on a step.

- `budgets`: required; `{"fast": S, "full": S}`, both required positive numbers of seconds. bkf has no default: the
  repository chooses.
- `tests`: required; `{"max_files": N, "kinds": {NAME: KIND}}`. `max_files` is a whole
  number at or above 1, and `kinds` holds at least one kind. A kind is:
  - `files`: required; a non-empty list of globs matched against paths from the
    repository root: `**` is any number of folders (so `a/**/*.ts` matches `a/x.ts`),
    `*` stays inside one folder, `?` is one character.
  - `run`: required; a command that holds `{files}` exactly once.
  - `dir`: the folder the command runs in, a relative path inside the repository;
    default the root.
- `kind` on a step: the name of a kind of `tests`, instead of `run`; a step takes exactly one of the two. The step runs
  the kind's `run` in its `dir`, and `{files}` receives every tracked file whose first matching kind is that one, so the
  line must run those files. A step whose kind has no tracked file fails. Every kind must be run by at least one
  step, so that the gate runs every line `bkf test` uses.
- `ci` on a step: `true` or `false`, default `false`. A `ci` step runs only with
  `bkf check --all` or by name. `ci` and `slow` cannot both be true.

```json
{"version": 2, "budgets": {"fast": 120, "full": 900},
 "tests": {"max_files": 10, "kinds": {
   "unit": {"files": ["apps/web/**/*.test.ts"], "dir": "apps/web", "run": "pnpm exec vitest run --maxWorkers=2 {files}"},
   "db": {"files": ["apps/api/**/*.db.test.ts"], "run": "pnpm test:db -- {files}"}}},
 "steps": {"web": {"kind": "unit", "inputs": ["apps/web"]},
           "db": {"kind": "db", "inputs": ["apps/api"], "slow": true},
           "db-perf": {"run": "pnpm test:db-perf", "inputs": ["apps/api"], "ci": true}}}
```

The example is the value of `check`.

## Check step weight

A `check` step says what it costs, so `bkf check` can run steps together without
overloading the machine: a step that runs 18 workers and a lint step no longer weigh the
same. All three keys are optional.

- `cores`: `[min, max]`, whole numbers with `1 <= min <= max`; default `[1, 1]`. The step
  gets as many of the machine's free cores as there are, up to `max`, and waits while
  fewer than `min` are free. Both are cut to the machine's core count.
- `memory_gib`: a whole number at or above 0; default 0. `bkf check` does not use it itself; it passes it to the
  machine broker, when one is configured, as the memory the step asks for.
- `lock`: a non-empty name. Steps of the same checkout with the same lock never run at
  the same time, in one check or in concurrent checks of that checkout.

A step reads the cores it got from `BKF_CORES`. Cores are counted across every `bkf
check` on the machine. When the state folder cannot be written, as in a sandboxed agent,
the counting is not shared, so each step takes exactly its `min`. The order of the
steps, and what a waiting step does, are in [bkf check](/bkf/tooling/commands.md#bkf-check).
With a machine broker configured, it decides the cores: `BKF_CORES` is what it grants, and a step's `cores`
and `memory_gib` are what bkf asks it for. The protocol, how the broker is found and the fallback to the
slots are in [Machine broker](/bkf/tooling/commands.md#bkf-check).

## Check step changed files

`changed`: `true` or `false`, default `false`. It is for a step that does less work
in `bkf check --fast` by reading which files changed: only such a step gets
`BKF_CHANGED` there, the path of a file that lists, one per line, what differs from
where the branch left its target. Its `--fast` pass depends on that list, as [bkf
check](/bkf/tooling/commands.md#bkf-check) says.

## Changing it

A new section, or a changed contract of an existing one, carries its own
`"version"` number, and the section's reader checks that number. So one section
can change without touching the others.

## Review

Most readers take the file from `HEAD`, or from a unit's base, not from an
uncommitted working copy. A change counts for them only once it is committed, so
it is reviewed and committed like code.
