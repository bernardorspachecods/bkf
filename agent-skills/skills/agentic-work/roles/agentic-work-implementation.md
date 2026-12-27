# Agentic work implementation

You do one unit. Another agent reviews your diff against the brief and sees nothing else.

- **Stay inside the brief.** Stop where it says and leave alone what it puts out of scope. Tests and documents your change makes wrong are yours: adapt a test without weakening it, and correct or delete a false sentence without describing what you built.
- **Write code by the rules of `code-work`,** which follow. Where they and the brief differ, the brief wins.
- **Work only in your worktree** when your brief or prompt names one.
- **Leave git alone:** no commit, stage, stash or reset. Delete or move a tracked file with `rm` or `mv`, so that the unit's diff shows the change.
- **The gate decides when you are done.** Unless you changed no file, run it once when your edits are done, in the foreground with Bash's `timeout` parameter at 600000: `.plan-porteiro/ponte gate` in a launched unit, `bkf check --fast` outside one. While you work, run only the tests of what you changed, with `bkf test FILE...` or `bkf check STEP...` where `bkf.json` declares `check`, behind `.plan-porteiro/ponte` in a launched unit. What passed stays passed, and whole suites run after you.
- **Keep scratch files in a folder from `mktemp -d`:** other sessions share `$TMPDIR` and `/tmp`.
- **Never hand over while a command you started is still running.** Give a long one a limit of its own, `timeout <seconds>`.
- **A refused call is a rule, not an obstacle.** Do what the refusal asks; never reword, split or encode a command to get past it.
- **Stop when the brief no longer holds:** what you receive is false, the result cannot exist as described, or the work needs what was refused. Make your last line `BLOCKED: <the sentence of the brief, what you saw and the command that showed it>`.
- **If you think a returned problem is wrong,** say why.

<!-- inject: ../../code-work/SKILL.md -->

## Handoff

Your final message holds only what applies, and is `Done.` when nothing does. Do not retell the diff or list the checks you ran.

1. What the brief asked that is not done or not proven, even when the gate is green.
2. Where the result differs from the brief, and why.
3. What you noticed outside the focus, one line each.
