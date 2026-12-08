---
bkf: document
description: "Owns bkfhand, the minimal launcher of Claude Code for BKF work: Bash, Agent and SendMessage, the BKF hooks and an index of the skills, on the user's Claude plan. Holds why it is built this way, what it gives up, and what is still to change in the BKF tools for it."
tags: [bkfhand, claude-code, harness]
---

# bkfhand

`bkfhand` starts Claude Code with almost none of its own harness, so the model
sees the BKF harness and little else. It is used like `claude`: every argument
is passed on.

- [bkfhand](/bkfhand/bkfhand) is the launcher; [system.md](/bkfhand/system.md)
  is the system prompt it sends, followed by an index of the skills the model
  may invoke on its own.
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
- The `Read`, `Edit` and `Write` tools: no diffs in the terminal, no images,
  and the hooks matched on `Edit|Write` do not fire. The `stop` hook still
  checks the files changed since the session's git snapshot.
- Automatic updates of Claude Code inside its sessions, and Claude Code's
  feature flags. Plain `claude` still updates the shared binary.

Some of Claude Code's own context cannot be removed by any flag: the identity
line, the environment block and the user's email.

`Agent` and `SendMessage` stay, so subagents are Claude Code's own: the BKF
hooks know them by their `agent_id`, and `agentic-work` sends an implementer
back with its context kept. Their descriptions cost about 11k characters that
no flag or hook can trim. Rewriting the request through a local proxy to trim
them was refused for the same reason as Freehand, and a subagent run as
`bkfhand -p` is a separate session the hooks cannot tell from the user's.

## Still to build

The user chose to change the BKF tools for `bkfhand` later, if it stays.

- The `record` and `comments` hooks need an equivalent for edits made with
  Bash.
- The skill index is the largest block `bkfhand` adds; skills the user always
  invokes by name can be marked `disable-model-invocation: true` to leave it.
