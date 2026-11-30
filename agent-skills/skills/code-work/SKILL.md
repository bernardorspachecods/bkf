---
name: code-work
description: "Use whenever you write or fix code: the principles for building it and verifying it, whoever coordinates the work."
---

# Code work

## Core principles for code

### Building

- Small steps, long-term decisions: the smallest version that works end to end, then extend it. No stopgap meant to be replaced later.
- Reuse before building: an existing pattern, dependency or library before a new abstraction.
- Avoid these smells (a documented repository standard overrides them):
  - Duplicated logic: extract it into one function.
  - Speculative generality, abstraction or parameters nobody asked for: delete it until a real need shows.
  - Middle man, a function that only passes the call on: call the real target.
  - Shotgun surgery, one change forcing scattered edits: gather what changes together.
- Comment only the why: a reason, a refused alternative or an accepted limit that the code cannot show and that someone changing it would break. Never what the code does, for the same reason documents do not: names, types and tests say it, and a copy goes stale. When a comment explains what, rename or simplify instead.

### Verifying

- Code decides what code can decide: every required behavior has a test, type check or script. Reading code is not evidence.
- A check must be able to fail: show it failing once before relying on it. Never weaken an existing one.
- What code cannot decide is reported as unverified, not passed. Report what ran and what came out, failures included.
- Exempt: prototypes, exploration, documentation, visual experiments, trivial config.
