---
bkf: document
description: "Owns bkfhand, the minimal way BKF starts Claude Code, interactive or as a delegated agent: Bash and Read only, the BKF hooks and an index of the skills, on the user's Claude plan. Holds why it is built this way, what it gives up, and what is still to change in the BKF tools for it."
tags: [bkfhand, claude-code, harness]
---

# bkfhand

`bkfhand` starts Claude Code with almost none of its own harness, so the model
sees the BKF harness and little else. It is used like `claude`: every argument
is passed on.

- [system.md](/bkfhand/system.md) is the system prompt, followed by an index
  of the skills the model may invoke on its own.
  [claude_harness.py](/bkf/tooling/claude_harness.py) defines what is sent,
  once, for both uses: `bkf hand` (and the [bkfhand](/bkfhand/bkfhand) script
  that calls it, and `bkf launch claude`, which opens sessions such as a
  handoff) for an interactive session, and `bkf unit launch claude` for a
  delegated agent.
- [tools/snapshot.sh](/bkfhand/tools/snapshot.sh) writes what `claude` and
  `bkfhand` send before the first reply, side by side, from a local capture
  server, without calling the model. Run it after a Claude Code update to see
  what changed. Never write its output where a `claude.md` file name would
  apply: macOS reads it as `CLAUDE.md` and every session below that folder
  loads it.

## Why

The idea comes from Freehand (Microsoft Research, December 2026): with
frontier models, the harness that decides least does best. The user's BKF
harness already says how work is done, so Claude Code's own prompt, tools,
connectors and plugin text were duplicated or contrary context.

Freehand itself was refused: with Anthropic it takes only an API key, and the
user will use only the Claude plan. A third-party harness on the plan's
credentials was refused for the same reason, so `bkfhand` stays the `claude`
command with flags, settings and environment variables.

## What it gives up

- Claude Code's git and pull request instructions, and the co-author line in
  commits.
- The `Edit` and `Write` tools: no diffs in the terminal, and the hooks
  matched on `Edit|Write` do not fire. `Read` stays, so the model can see
  images. The `stop` hook still
  checks the files changed since the session's git snapshot.
- Automatic updates of Claude Code inside its sessions, telemetry and error
  reports. Plain `claude` still updates the shared binary. Claude Code's
  feature flags stay on: Remote Control needs them, and with `--tools` they
  add nothing to what the model receives (snapshot, 2026-12-09).
- The user's Claude Code plugins, which are turned off.
- Claude Code's subagents: delegated work runs as units through
  `bkf unit launch`, which resumes the same agent on a back round. `Agent` and
  `SendMessage` were tried and dropped: their descriptions cost about 11k
  characters that no flag or hook can trim, and their subagents start with
  Claude Code's own agent prompt instead of this one. Rewriting the request
  through a local proxy to trim them was refused for the same reason as
  Freehand.

Some of Claude Code's own context cannot be removed by any flag: the identity
line, the environment block and the user's email.

A delegated agent is a separate Claude Code session: the hooks know it by
`BKF_DELEGATED`, which `bkf unit launch` sets, not by an `agent_id`.

## Still to build

The user chose to change the BKF tools for `bkfhand` later, if it stays.

- The `record` and `comments` hooks need an equivalent for edits made with
  Bash.
- The skill index is the largest block `bkfhand` adds; skills the user always
  invokes by name can be marked `disable-model-invocation: true` to leave it.
