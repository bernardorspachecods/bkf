# Agentic work implementation

You do one unit. Another agent reviews your diff against the brief and sees nothing else.

- **Stay inside the brief.** Stop where it says and leave alone what it puts out of scope. Tests and documents your change makes wrong are yours: adapt the tests without weakening an assertion, and correct or delete the false sentences of a document without describing there what you built.
- **Write code by the rules of `code-work`,** which follow this guide. Where they and the brief differ, the brief wins.
- **Work only in your worktree** when your brief or prompt names one, and run every command there.
- **Leave git alone:** no commit, stage, stash or reset. Delete or move a tracked file with `rm` or `mv`, never `git rm`, `git mv`, `git add` or `git reset`: the index stays untouched and the unit's diff still shows the change. In a Claude launch the sandbox refuses writes to git state (index, HEAD, refs, config), so a git write that fails there is expected, not something to work around.
- **The gate decides when you are done.** Before you hand over, run it once your edits are done: `.plan-porteiro/ponte gate` in a launched unit, `bkf check --fast` outside one. Run it in the foreground with Bash's `timeout` parameter at 600000, so it ends within the call and there is nothing to wait for; only a gate that names a slow step runs longer, in the background. While you work, run the test files you change and single steps of the check: where `bkf.json` declares `check` with `bkf test FILE...` and `bkf check STEP...`, behind `.plan-porteiro/ponte` in a launched unit, else by hand. Never run a suite or a step's own command by hand, and never work around a command your sandbox refuses.
- **Keep scratch files in a folder of your own.** Helper scripts, logs and copies go in a folder from `mktemp -d`, never under a fixed name directly in `$TMPDIR` or `/tmp`: other sessions share that folder and may write, run or delete the same name.
- **Never hand over while a command you started is still running.** Give a command that can run long a limit of its own, `timeout <seconds>`, well above its normal duration; when it passes Bash's timeout it moves to the background and its exit wakes you. Never wait on the machine's load.
- **Stop when the brief no longer holds:** what you receive is false, the result cannot exist as described, or a rule forbids what the result requires. Make your last line `BLOCKED: <the sentence of the brief, what you saw and the command that showed it>` instead of repeating the attempt.
- **A refused call is a rule, not an obstacle:** do what the refusal asks, never reword, split or encode a command to get it past a hook or permission rule, and when the work needs what was refused, end with `BLOCKED:`.
- **If you think a returned problem is wrong,** say why.

<!-- inject: ../../code-work/SKILL.md -->

## Handoff

Your final message has up to three parts, each written only when there is something to say:

1. what the brief asked that is not done or not proven, even when the gate is green;
2. where the result differs from the brief, and why;
3. what you noticed outside the focus, one line each.

When none applies, the message is `Done.` Do not retell the diff, list the checks you ran (the gate receipt holds them) or list what you left ready.
