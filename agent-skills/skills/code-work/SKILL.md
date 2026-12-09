---
name: code-work
description: "Use whenever you write or fix code: the principles for building it and verifying it, whoever coordinates the work."
---

# Code work

## Core principles for code

### Building

- Code is what the next agent copies: every example that survives spreads. Small steps, long-term decisions: the smallest version that works end to end, then extend it. No stopgap meant to be replaced later and no exception "just this once".
- Integrate a new requirement as if it had been there from the start: ask what you would build from scratch with it, change the design instead of bolting it on, and deliver that in small steps.
- An operation that changes state ends in the same place however often it runs: derive each step from the state that exists, and ask what happens if it runs twice or the previous run stopped halfway.
- One source of truth: each value, rule or contract lives in one place, and the rest, checks and scripts included, reads it instead of keeping a copy.
- Hold a rule with the strongest means, in this order: a design or shared API that only lets it be done right, then a check, then verification at runtime, and a document only for what none of them can hold.
- Reuse before building: an existing pattern, dependency or library before a new abstraction.
- Avoid these smells (a documented repository standard overrides them):
  - Duplicated logic: extract it into one function.
  - Speculative generality, abstraction or parameters nobody asked for: delete it until a real need shows.
  - Middle man, a function that only passes the call on: call the real target.
  - Shotgun surgery, one change forcing scattered edits: gather what changes together.
- No comments in code, docstrings and doc comments included: names, types and tests say what it does, and a comment goes stale and gets copied. What you would explain becomes a rename, an extraction, a type or a test; a "do not remove" becomes a check; a refused alternative or an accepted limit goes to the area's document. Only what something outside the repository forces stays, as `ext: <what forces it>`. `bkf comments` lists what must go. Never silence a lint rule that catches real bugs: fix the code.

### Verifying

- Code decides what code can decide: every required behavior has a test, type check or script. Reading code is not evidence.
- A check must be able to fail: show it failing once before relying on it. Never weaken an existing one.
- A check's failure message says where, what is wrong and how to fix it. A shortcut is never justified by a comment: fix the cause.
- A new check on existing code: when the fix is mechanical and equivalent, fix all of it at once. Otherwise keep a baseline that only goes down: the check fails on a new case and when the baseline is above the real count.
- A correction that reaches review is a missing check: add the check or the API change that removes the whole class, not only the case.
- A test must also survive a change that only touches internals: assert what the code's users can observe, with the expected value taken from the requirement.
- Explain a number before acting on it. Before measuring, write down the result that would change the decision; after, rule out what else the number could be measuring.
- Verify on your own, in an isolated environment: start the product, sign in and exercise it with the repository's commands, headless. Never the user's browser, nor a window that takes their focus.
- What code cannot decide is reported as unverified, not passed. Report what ran and what came out, failures included.
- Wait for a long command once: start it in the background under `timeout <seconds>`, well above its normal duration, and let its exit notify you. Bash's own timeout does not stop it, and without a limit a hang leaves you waiting for an exit that never comes. When several must run, chain them into that one command instead of starting several in the background, so you are woken once, when there is something to act on.
- A change people see (an app screen, a page) is shown with [bkf visual](../../../bkf/tooling/commands.md#bkf-visual): `capture antes` before the first edit, `capture depois` when done, then `report`.
  - Deliver only the `relatorio.html` path the report prints: never loose images, a PDF, a markdown report or a montage from your own script.
  - A repository whose `bkf.json` has no `visual` section uses the folder mode (`report --antes … --depois …`) on captures made however the repository can.
  - An agent whose sandbox cannot write the state folder passes `--dir` inside its worktree.
- Exempt: prototypes, exploration, documentation, visual experiments, trivial config.
