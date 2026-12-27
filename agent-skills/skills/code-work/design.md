# Design: deciding the shape of code

The rules of [SKILL.md](SKILL.md) still hold.

**Judge a design by what the next change costs,** not by whether today's result works: how many places a likely change touches, and whether a wrong one fails a check. For a structural cleanup, name the growth scenarios (a new setting, a new kind of item) and count their places before and after.

- **A bug is evidence that a rule has no owner.** Give the rule one, route every caller through it and delete the copies. A correction that reaches review is the same signal.
- **Hold a rule with the strongest means:** a design that only lets it be done right, then a check, then verification at runtime, and a document only for what none of them can hold. A new check fixes the existing code at once when the fix is mechanical; otherwise it keeps a baseline that only goes down.
- **Integrate a requirement as if it had been there from the start,** instead of bolting it on, and deliver that in small steps.
- **Gather what changes together.**
- **Deep modules:** an operation does every mandatory step itself, so that callers cannot forget one.
- **Dependencies point inward:** domain rules import nothing from routes, screens, storage or transport, and a check holds it.
- **Types make wrong states unwritable:** a closed type for each payload, distinct values for absent and cleared.
- **One place assembles the dependencies** and passes them in.
- **Pure decisions, effects at the edge:** the clock, the database and the network are read around the code that decides.

## What to build when

- **Now, what is expensive to add later,** such as a second language, the time model or the shape of stored data.
- **Later, what is cheap to add later,** such as a screen element. Choose one form, say which, and continue.
- **Never block a feature** only because nobody has asked for it yet, when adding it later would force a rewrite.
- **Do not change what a planned step will soon replace,** unless it blocks the work now.
- **What is expensive to reverse goes to the user.** What a future agent would undo by mistake is held by a type, a test or a check.

An implementer applies none of this on its own: put it in [the brief](../agentic-work/unit.md#the-brief), with the owner of the rule and the copies to delete in its `Owner` section.
