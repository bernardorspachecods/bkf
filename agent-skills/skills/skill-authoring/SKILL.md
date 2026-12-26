---
name: skill-authoring
description: "Use when you create, change or remove an agent skill: what belongs in it, how its description is written and who may invoke it."
---

# Skill authoring

`bkf skills` checks a package and says how to fix what it refuses.

- **Write only what a capable agent would not do unprompted:** a preference of the user, a fact it cannot see, a way to prevent a failure that happened.
- **Say what to weigh, not a value that fits one model.** Models change under the skill. Where a limit comes from a model, name the model and the reason, so that it goes when the model does.
- **The description decides when the skill loads.** State what it does, the situations that call for it and the boundary with similar tasks; how to do the work goes in the body. It serves the user's request, not a step inside a run: an agent in the middle of a task rarely loads a skill that nothing named, so a step that needs another skill names it.
- **Who invokes it.** Set no marker when an agent may choose the skill; the user can still call it by name. Set `disable-model-invocation: true` when only the user may start it. A skill that a hook or another skill tells an agent to follow must stay open to agents, and sets only the Codex marker.
- **Split a file only when an agent on one branch of the work can skip the rest,** never to shorten `SKILL.md` or to sort topics.
- **A bundled script is the source of truth for what it writes.** The skill says when and how to run it and what to do with the result, and copies none of its templates or output.
- **Never change a skill in the middle of the task it misbehaved in.** Record the problem with `bkf log` and fix the skill as its own change, so that the edit is reviewed on its own.
