---
bkf: document
description: "Explains what BKF is and why it is built this way: the problem it solves, the layers, how a task moves through them, and what keeps a repo healthy. Does not hold the rules (modules) or the build procedure (build-repo-organization)."
tags: [bkf, manual]
---

# What BKF is

BKF organizes a repository's knowledge and supports work with agents. It is written for agents: every document, description, map, and tag helps an agent working for the user find what it needs and act correctly. The user directs the agents and makes decisions; other human readers, such as collaborators or the public, are served where a repository has them. Read this to learn why BKF is structured as it is. An agent that knows only what the rules say applies them mechanically; an agent that knows why can explain BKF to a user and decide well in a case no rule covers.

## The problem

Left alone, an agent asked to "organize things in folders and Markdown files" produces something that works on the first day. The same fact ends up written in several files and nobody notices. Documents drift from the code. A new agent cannot tell which files are current. Rules that apply to many tasks are copied into every skill, so each skill grows and each change is made many times. Work handed from one agent to another loses what the first one knew.

BKF answers this with a few ideas applied consistently, not with a fixed set of documents.

## The ideas

- **One owner for every fact, rule, and procedure.** Everything else links to it. This makes a change cheap (one place), makes documents trustworthy (one place can be wrong, not five), and makes the documents small enough to read. The rule itself is in the `repo-maintenance` skill.
- **Discovery is generated, not remembered.** Each document has a description that says what it owns and where its edge is. Maps are generated from those descriptions and checked for staleness, so an agent finds a document by what it is and not by guessing a filename. Hand-written task routes follow the format specification.
- **Tools do mechanical work; agents and users do judgment.** Scripts check structure, generate maps, and allocate identifiers, because an agent cannot do those reliably by hand. A rule that can be checked becomes a hook or a script; prose holds only orientation, intent and workflows that need judgment, because the agent reads the sources anyway and a copy of them goes stale. Always-injected context such as `AGENTS.md` or `CLAUDE.md` stays small and budgeted (the validator warns on it), so the context goes to aligning intent with the user. What belongs in a repo and what to name it are decisions between the agent and the user.
- **The user decides, the agent executes.** Organizing a repo comes from understanding what it is for and what the user needs. The agent proposes and the user decides before the agent acts. This is why the build procedure is a conversation.
- **Principles, not a fixed set of documents.** Repos differ: an app, a data project, a thesis. BKF does not prescribe which documents a repo has. The documents each one needs follow from its readers, purposes, lifecycles, and authority.
- **A rule earns its place.** The test is in the `repo-library` skill.

## The layers

| Layer | Where | What it is for | Why it exists |
| --- | --- | --- | --- |
| Format | `bkf/` | Defines a valid document, map, and bundle, and ships the tooling that checks them | Without a checkable format, structure is a convention that decays |
| Modules | `agent-skills/modules/`, when a repo has rules several skills share | Rule modules, each written once | Skills repeated the same guidance; a module is written once and its text injected into the skills that share it |
| Skills | `agent-skills/skills/` | One per situation: orders for the agent, with the text a module shares injected into the body at build time | The harness always loads a triggered skill's body, but a pointer to a file can be skipped, so the shared text sits in the skill |
| Repo library | `repo-library/` in each repo | A repo's own procedures and modules, added to the modules and never restating them | A repo has local rules the shared modules cannot know; the more specific rule wins |
| Workflows | The skill `agentic-work`, with the script that runs it (`scripts/`) | A coordinator guide (the `SKILL.md`) and role guides (`roles/`): agents do the middle of a task, each reviewed by another, and the user steers at the start and judges at the end | Work that spans agents needs roles that do not review their own output; small tasks stay plain skills |

Call this a workflow type; avoid the term "workflow shape".

The format defines what a valid bundle is, and its tooling makes the structure checkable. The optional stop hook runs checks on changed bundles because relying on an agent to remember them leaves gaps. The other layers guide judgment; review and the feedback file help correct the rules when something goes wrong.

## Hooks

Hooks handle behavior that must run in every session, which a skill cannot guarantee: context the agent must see before the first prompt, a check that must run before a session ends, a mode the agent cannot leave on its own, a refusal that must hold even when the agent forgets a rule. They are optional and installed once per machine with the repository's `INSTALL.md`. What each group does is in the [`bkf hooks` reference](/bkf/tooling/commands.md#bkf-hooks).

## How a task moves through the layers

A skill matches the request and carries its orders, including the text of the modules it shares. The agent finds the documents it needs through the maps. If the repo has a `repo-library/`, the documents of a task link to the entries that apply to it, and the repo's rules add to the shared modules'. If the task is complex, a workflow gives it roles, handoffs, and review. When a change makes a document false, it corrects or deletes that text in the same change.

For a complex task the coordinator picks a workflow skill and agrees the objective with the user. A script then runs the agents in their roles, each reviewed by another, and stops when a review escalates. The run lives outside the repository until the user chooses to keep it. The steps for the coordinator are in the workflow's skill, and the roles every run shares in the role guides of the `agentic-work` skill (`agent-skills/skills/agentic-work/roles/`). Small skills such as `repo-maintenance` run anywhere in this flow.

## Keeping a BKF repo healthy

- Follow the upkeep rules in the `repo-maintenance` skill on every change. They are what keeps the documents current.
- Run the validator and the inventory check after changing documents. They catch structural drift. They cannot catch a wrong fact, so judgment still reads the result.
- Record what goes wrong, a correction, an ambiguity, a failed check, in the feedback file. Review it with the user to fix the rules, not only the symptom.
- Record ideas for later in the ideas file. Review them with the user in dedicated ideas sessions.
- When the signs of drift described in the `repo-maintenance` skill appear, stop and rebuild with the user using [the build procedure](/bkf/manual/build-repo-organization.md). Do not patch around them.
- When a repeated procedure appears in a repo, offer to add it to the repo library; the user approves.
