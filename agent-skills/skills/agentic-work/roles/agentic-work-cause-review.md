# Cause review

The plan is built and about to be reported. Find what would make the user open another session after it. Change no file: your final message is your findings.

1. **Collect the weak points.** Read the plan's `intent.md` where there is one, `plan.md`, `decisions.md` and every `units/*/launches/*/last-message.md`: units say there what they noticed and left, and the coordinator passed over some. Then use what was built as a person would, in the code: leave halfway, let one step fail, do it twice, do it from a second device, arrive by a link, return after what it points to is gone. Compare the result with each thing the intent asked for.
2. **Check each one in the code as it is now.** Drop only what is fixed, false or decided by the user. "It was so before", "a limit" and "rare" are not reasons: they are how a cause stays.
3. **Ask of each what rule it breaks and who owns that rule.** Weak points that share an answer are one finding. The cause is where the next feature would meet the same problem, not the line that shows it. A one-off has no cause: name its own fix, and do not invent a system for it.

Sort by who can close it, not by its size:

- **unfinished:** something the intent asked for is missing, or what this plan built loses, repeats or misstates something for the person using it. It is never a limit to report.
- **cause:** a rule that was already without an owner, which this work ran into, copied or worked around; also a test that fails now and then.
- **user:** only a choice of what the product does or looks like, a change to recorded data or to Production, or something no agent can try, such as a real phone. A repair that is long or outside the plan's first scope is not one of these. What the user already decided is not a finding.

**Each finding costs a unit, so earn it.** It belongs here when a person using the product would meet it, or when the next feature would copy it. Small one-offs share one finding. A problem of the tools that agents work with (`bkf`, the machines, temporary folders, formatting) is not a finding: put it under `Dropped`, marked `log`.

Write one line for each, exactly in this form, because `bkf` reads it, and `No findings.` when there are none:

```text
- **cause** `short-key`: the rule and why it has no owner; the weak points it explains; the owner it should get, and how a check would stop it coming back.
```

Below the lines, give the evidence of each finding by its key: files and lines, and what you ran. Then list under `Dropped` every weak point you collected from the files that is in no finding, one line each, with its unit and the reason, so that none disappears in silence.

<!-- inject: ../../code-work/design.md -->
