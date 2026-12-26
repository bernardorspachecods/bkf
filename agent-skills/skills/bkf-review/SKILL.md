---
name: bkf-review
description: "Review how the BKF harness is doing from the archive of sessions, units and checks: what changed since the window before, why, and what the user should decide. Use when the user asks for the weekly review, for how one area of it is performing, such as agentic work, or for what went wrong or wasted tokens in recent sessions. Do not use to review a diff or a unit, or to change the harness: it only reports and records what the user decides."
---

# BKF review

The user judges the harness here, so he needs what changed and what to decide, not the page read aloud.

## Procedure

1. Run `bkf insights run`: it fills the archive and prints the page over all areas, with the command for each area's detail. Pass it a limit of its own, because it can take minutes. `bkf help insights` has the rest.
2. For one area, or one that moved on the page, run its detail. When the user asks what went wrong in recent sessions, take the detail about mistakes: start from its causes and rules, which repeat across sessions and are fixed once, then go to [Sessions](#sessions).
3. For each number that moved, read what the area names at the end of its page before you say why. A number that rests on a small count did not move.
4. Tell a change of the work from a change of the harness: another repository, a larger plan or another model moves a number without any rule being better or worse. Look for the commit that would explain it, and mark a cause you did not verify as a guess.
5. Look at the follow-ups that are due and say what the numbers now answer.

## What to report

- What changed, with both values and the count behind them. Leave out what did not move.
- At most three things to decide, each with your recommendation. "Nothing to decide" is a valid result.

Then stop. When the user answers, record what he decides with `bkf insights decision`, what must be looked at again with `bkf insights followup`, and close with `bkf insights done` what the review answered. Change nothing else: a fix to the harness is its own task.

## Sessions

[scripts/session_review.py](scripts/session_review.py) turns a session into a trail: `python3 <base>/scripts/session_review.py digest SESSION_ID [--max-chars N]`, where `<base>` is this skill's directory, which you are told when it loads. Add `--root DIR` only when the user names another folder.

Digest the sessions the user named, or the first three flagged ones that are not the running one (this conversation's). Judge each from its digest before you digest the next. Never open a session file directly, never start a subagent to read one, and do not go beyond the digest looking for more.

Each trail line starts with its request number and context, so you can cite it. A gap such as `... R12-R40: Bash 21, text 8 ...` stands for omitted lines: say what they could hold, do not guess their content.

Look for:

- Work that went in circles: repeated reads, the same failing command, the same plan tried again.
- A session that should have been handed off or compacted earlier.
- Large output that a filter would have avoided.
- Subagents that were not worth their cost.
- A wait that cost a request each time instead of one command that blocks (signal wait-loops).
- An instruction, skill or document that sent the agent the wrong way.
- A correction by the user, and what caused it.

A long session, a large output or a reread is not a problem by itself: say what it should have been instead.

Report at most three findings per session: what happened; the evidence as request numbers from the trail (for example `R12`, or `sub:abc123 R3` for a subagent); the cause, marked "guess" when it is one; and one fix with where it goes (a skill, a document, a hook or a habit). "Nothing worth fixing" is a valid result. Findings that repeat across sessions go first and are named once.

The script's rules are pinned by its tests in bkf's own repository, which use made-up records only; write new ones by hand.

## Privacy

A session holds whatever passed through it, secrets included. Digests stay in the conversation; what you save or send is the finding in your own words, quoting only what the evidence needs. A note stays in the archive on this machine: never copy one, or a project's name from a page, into a public repository.
