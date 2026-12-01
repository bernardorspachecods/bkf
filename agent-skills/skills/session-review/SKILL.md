---
name: session-review
description: "Find the costliest recent Claude Code sessions and name up to 3 problems in each, with evidence and a fix. Use only when the user asks what wasted tokens or went wrong in their recent sessions. Do not use to export a session's data (use session-export) or to audit what one task read (use retrieval-chat-audit)."
disable-model-invocation: true
---

# Session review

The script [scripts/session_review.py](scripts/session_review.py) is in this skill's folder: `<base>` below is that base directory, which you are told when the skill loads. It reads the Claude Code records under `~/.claude/projects` and only prints, so run it from any repository. Add `--root DIR` only when the user names another folder.

- `python3 <base>/scripts/session_review.py rank [--days N] [--top N] [--project TEXT]` prints a table of sessions, costliest first (defaults: 14 days, 10 rows), after a line with the totals.
- `python3 <base>/scripts/session_review.py digest SESSION_ID [--max-chars N]` prints one session in at most N characters (default 28000; above 30000 the Bash tool shows only a preview): its numbers and signals with evidence, its subagents, its largest tool results, and its trail. Each trail line starts with its request number and the context there, so you can cite it. A line `... R12-R40: Bash 21, text 8 ...` stands for lines the digest left out: say what they could hold, do not guess their content.

## Procedure

1. If the user named sessions, digest those. Otherwise run `rank` and take the 3 costliest sessions that are not the running one (this conversation's, usually the most recently modified).
2. For each one, run `digest` and judge it from that digest before you digest the next. Never open a session file directly, never start a subagent to read one, and do not go beyond the digest looking for more.

## What to judge

- Work that went in circles: repeated reads, the same failing command, the same plan tried again.
- A session that should have been handed off or compacted earlier.
- Large output that a filter would have avoided.
- Subagents that were not worth their cost.
- A wait that cost a request each time instead of one command that blocks (signal wait-loops).
- An instruction, skill or document that sent the agent the wrong way.
- A correction by the user, and what caused it.

A long session, a large output or a reread is not a problem by itself. For each one, say what it should have been instead.

## What to report

Per session, at most 3 findings. For each: what happened; the evidence as request numbers from the trail (for example `R12`, or `sub:abc123 R3` for a subagent); the cause, marked "guess" when it is one; and one fix with where it goes (a skill, a document, a hook or a habit). "Nothing worth fixing" is a valid result. Findings that repeat across sessions go first and are named once.

Then stop. Change nothing. Write to `feedback.md` or `ideas.md`, whichever the user names, only the findings the user picks.

## Changing the script

Its rules are pinned by [tests/test_session_review.py](tests/test_session_review.py), which uses made-up records only. Run `python3 -m unittest discover -s <base>/tests` after each change, and never copy a real session into a test.

## Privacy

A session holds whatever passed through it, secrets included. Digests stay in the conversation: never save them in a repository, never send them elsewhere, and quote only what the evidence needs.
