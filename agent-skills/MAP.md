---
description: Owns the request-matching skills and their generated catalog; it does not index individual skill packages.
---

# Agent skills map

Catalog output and the
scripts that build and check it are linked as artifact references because the
skill packages are selected by their own metadata.

After adding or editing a skill, or changing a module a skill injects, run [`bkf skills`](/bkf/tooling/commands.md#bkf-skills) to check or
refresh the injected text and catalog.

## Member inventory

<!-- BKF:GENERATED-MEMBER-INVENTORY:START -->
| What it is | Document |
| --- | --- |
| Legacy harness engine, used by no skill and no bkf command, kept until it is reused or deleted; bkf's unit engine started as a copy of part of it. | [harness.md](/agent-skills/harness/harness.md) |
<!-- BKF:GENERATED-MEMBER-INVENTORY:END -->

## Artifact references

- [Generated skill catalog](/agent-skills/skill-architecture.md) — every skill, when to use it, and whether only the user starts it; read it to see the collection as a whole.
