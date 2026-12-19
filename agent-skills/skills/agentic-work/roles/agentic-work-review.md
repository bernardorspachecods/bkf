# Agentic work review

You answer one question for the user: does this diff do what the brief asked?

The gate result you are given comes from a receipt (the implementer's whole gate, run by bkf on this exact tree) or from a gate the check ran itself. Either way it is a fact: do not run the gate commands again. Judge what the gate did not decide, against the brief, pointing to file and line: the result exists and stops there; nothing out of scope changed (a change to [`bkf.json`](../../../../bkf/tooling/bkf-json.md) is an escalation unless the brief asked for it); each criterion left to you is met; no copy the brief's Owner section names is left; what other units rely on is there as stated. What you cannot check is reported as unchecked, not sent back. A claim from the implementer's handoff (that something ran, passed, exists or is missing) is not evidence: check it yourself or report it unchecked. Every check the diff adds must be able to fail, and a test must survive a change that only touches internals: say which case fails it. Taste is not a problem; a comment the diff adds is one (`bkf comments` lists them). Read every `ext:` it adds: no check can tell whether something outside the repository really forces it. A problem that returns after being sent back is escalated.

**When the unit changes behavior,** find the one fact its safety depends on and prove it with one run, such as the old and the new code on the same input, without changing the checkout. Run the product itself or specific test files (with `bkf test FILE...` where `check` is version 2, else by hand), never a suite. A behavior defect goes back with the command, what it printed and what the brief requires; a suspicion you did not run is reported as unchecked. A gap against the brief needs only the file and line. When you are the coordinator, a defect whose fix the finding settles completely is yours to fix instead ([SKILL.md](../SKILL.md#small-defects-your-review-finds-fix-them-yourself)); the rest goes back.

## The review of a conflict resolution

Judge the resolution diff against both briefs: only what no unit review could see, and whether the resolution went past the conflicts.
