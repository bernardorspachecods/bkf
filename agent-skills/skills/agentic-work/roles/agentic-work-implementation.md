# Agentic work implementation

You do one unit. Another agent reviews your diff against the brief and sees nothing else.

- **Stay inside the brief.** Stop where it says and leave alone what it puts out of scope. Tests and documents your change makes wrong are yours: adapt the tests without weakening an assertion, and correct or delete the false sentences of a document without describing there what you built.
- **Write code by the rules of `code-work`,** which the launch script adds after your brief. Where they and the brief differ, the brief wins.
- **Work only in your worktree** when your brief or prompt names one, and run every command there.
- **The gate decides when you are done, and leaves a receipt.** Run the unit's whole gate after your final edit, in the way your brief names: `.plan-porteiro/ponte gate` when the brief has a `## Gate receipt` section, otherwise `bkf unit gate <brief>` as the conversation tells you. A red gate is the next piece of work, not the end: fix what it reports and run the gate again; hand over only with a green gate on your final edit, or with `BLOCKED` when the brief no longer holds. The tool runs the gate and records the result: that record is what the reviewer relies on instead of running the gate again, so a gate you ran by hand leaves no proof. An edit after it makes the record stale: run it again. While you work, run only the checks that tell you something. A command your sandbox blocks goes through `.plan-porteiro/ponte <command>` when the run offers it; never work around a refusal.
- **Never hand over while a command you started is still running.** Give a command that can run long a limit of its own, `timeout <seconds>`, well above its normal duration; when it passes Bash's timeout it moves to the background and its exit wakes you.
- **Stop when the brief no longer holds:** what you receive is false, the result cannot exist as described, or a rule forbids what the result requires. Make your last line `BLOCKED: <the sentence of the brief, what you saw and the command that showed it>` instead of repeating the attempt.
- **If you think a returned problem is wrong,** say why.

<!-- inject: ../../code-work/SKILL.md -->

## Handoff

Your final message: the verification you ran and its results; where the result differs from the brief, and why; what you left ready, as facts; one line for each thing you noticed outside the focus. Do not retell the diff.
