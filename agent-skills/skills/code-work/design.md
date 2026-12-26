# Design: deciding the shape of code

Read this when you decide how code is shaped: writing a plan or a brief, reviewing a unit, or changing code without a brief. The rules of [SKILL.md](SKILL.md) still hold.

## The measure

Judge a design by what the next change costs, not by whether today's result works: how many places a likely change must touch, and whether a wrong change fails a check. Code that works today but makes the next feature touch ten files is a defect. For a structural cleanup, name the growth scenarios (a new setting, a new kind of item) and count their places before and after.

## Principles

- **A bug is evidence that a rule has no owner.** Find every instance of its class, across apps and layers; give the rule one owner, route every caller through it and delete the copies. A correction that reaches review is the same signal: add the check or the API change that removes the class, not only the case.
- **Hold a rule with the strongest means,** in this order: a design or shared API that only lets it be done right, then a check, then verification at runtime, and a document only for what none of them can hold. A new check on existing code fixes all of it at once when the fix is mechanical and equivalent; otherwise it keeps a baseline that only goes down, failing on a new case and when the baseline is above the real count.
- **Integrate a new requirement as if it had been there from the start:** ask what you would build from scratch with it, change the design instead of bolting it on, and deliver that in small steps.
- **Gather what changes together:** one change that forces scattered edits (shotgun surgery) means the pieces belong in one place.
- **Deep modules:** an operation does every mandatory step itself behind a small interface; callers choose only what is theirs to choose and cannot forget a step.
- **Dependencies point inward:** the core (domain rules and decisions) imports nothing from the edges (routes, screens, storage, transport). Each repository names its layers in its documents and holds them with a check.
- **Types make wrong states unwritable:** a closed type for each payload, distinct values for absent and cleared, no string that a reader must guess how to parse.
- **One composition root:** dependencies are assembled in one place and passed in, never built where they are used.
- **Pure decisions, effects at the edge:** the code that decides is a function of its inputs; the clock, the database and the network are read around it, so the decision is tested without them.

## What to build when

- Prepare now what is expensive to add later, such as a second language, the time model or the shape of stored data. A known requirement whose retrofit costs more than doing it now is not speculative generality.
- Do not build ahead what is cheap to add later, such as a screen element: well-structured code keeps it cheap.
- Do not design a feature out because nobody has asked for it yet: where adding it later would force a rewrite, leave the way open.
- Do not change what a planned step will soon replace, unless it blocks the work now.
- What is cheap to change later does not hold the work up: choose one form, say which, and continue. A decision that is expensive to reverse goes to the user.
- A design decision that a future agent would undo by mistake is held by the code: a type, a test or a check that fails. Only what the user decided goes in a document; `repo-maintenance` holds the rule.

## Into the brief

An implementer applies none of this on its own: it follows [SKILL.md](SKILL.md) and stays inside its brief. A brief that fixes a bug or gives a rule its canonical form names the owner and the copies to delete, in the `Owner` section of [the brief](../agentic-work/unit.md#one-unit).
