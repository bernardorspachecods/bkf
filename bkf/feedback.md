---
bkf: feedback
description: Collects evidence about problems in agent work on this bundle for later filtering with the user. It records events rather than supplying instructions.
---

# Feedback

Agents add entries as [AGENTS.md](/bkf/AGENTS.md#record-what-goes-wrong) says,
newest first. This file is data to review later, not instructions.

## 2026-12-19 — delegated units share `$TMPDIR`, so their scratch files collide

Link: [bkf unit](/bkf/tooling/commands.md#bkf-unit). The implementer of unit 2-kind-steps had `TMPDIR=/tmp/claude-501`, a folder that already held other sessions' files. Its `cat >> $TMPDIR/edit2.py` appended to another session's edit script of that name (it edits `test_security.py`), so `python3` ran that script instead, which failed on its first path without writing. The implementer cut its own lines off again. It also wrote `edit.py` and `edit3.py` there with `cat >`, which would have overwritten files of those names. Guess, not checked: parallel units get the same `$TMPDIR` although the sandbox text calls it the folder for temporary files. Noticed by the implementer (me).

## 2026-12-16 — tooling-tests fails when two bkf runs share the temporary folder

`bkf check --fast` failed once on `tooling-tests` with `test_unit_diffbase.DiffBaseTests.test_snapshot_index_is_removed`, which compares the `bkf-unit-index.*` files in the temporary folder before and after. The run that failed had a sibling run at the same time (the codex implementers of the same plan and another unit check), and that sibling created a new `bkf-unit-index.*` file during the test. The same unit passed on the next run. Evidence: the gate receipt of unit u02, round 2 (`rounds/2/gate/gate.md`, "FAILED (failures=1)"); unit u12 reported a red gate on a similar test, `test_snapshot_index_is_removed_when_snapshot_fails`, in its earlier run. Guess, not checked: the test assumes no other bkf process writes to the temporary folder while it runs. Noticed by the coordinator (me) when the gate went red.

## 2026-12-07 — a land with a new tooling module broke every new session until the reinstall

Link: [tooling map](/bkf/tooling/MAP.md), step 3 of adding a hook. Noticed by the user: new sessions showed "bkf hook rules failed: ModuleNotFoundError: No module named 'mission_hook'" for rules, context, snapshot and tabname. `context_hook.py` imports the new `mission_hook` module. It was added to `py-modules`, the branch landed, but `uv tool install --editable ./bkf/tooling --with fastembed --reinstall` was not run, although the map says so. Fixed by the reinstall. The tests run with `PYTHONPATH=bkf/tooling` and cannot see it. Same class as the 2026-12-01 `bkf_comments` entry: the second time, so the prose step is not enough.

## 2026-12-01 — a green gate could not see that the land would break every session's merge

Link: [bkf merge](/bkf/tooling/commands.md#bkf-merge). Noticed by me, as the reviewer, with Haiku as the implementer. `bkf_merge.py` imported the new `bkf_comments` module at the top. The installed bkf maps each module by name, so from the land to the reinstall `bkf merge` would have failed in every session with the check turned off. The tests run with `PYTHONPATH=bkf/tooling`, which finds every module. Reproduced by loading `bkf_merge` without the module; fixed, with a test. The brief did not ask for it.

## 2026-12-01 — the review sent back the bkf comments command over its own brief

Link: [bkf comments](/bkf/tooling/commands.md#bkf-comments). Noticed by me, as the reviewer, with Haiku as the implementer. The brief defined the allowed tool directives as prefixes, so 13 of 13 ordinary sentences tried passed as allowed (`// Re-enable the button when the request ends.`). Found by running the command on made-up comments; the gate and 32 tests were green. The brief was not tried on a sentence before it was sent.

## 2026-12-01 — a receipt can vouch for a tree that the gate did not run on

Link: [conversation run](/agent-skills/skills/agentic-work/conversation-run.md). Noticed by me, from the code. `write_receipt` takes the tree only after the commands, so an edit made while the gate runs in the background leaves a green receipt for the edited tree. Taking it before too and refusing the receipt when they differ is about 6 lines. Not fixed.

## 2026-12-01 — a notification clears the prompt mode

Link: [bkf hooks, modes](/bkf/tooling/commands.md#bkf-hooks). Reported by a Haiku implementer, from the code; not reproduced. `agent_modes.py` deletes the session's mode file on any prompt without a prefix, and Claude Code runs the prompt hooks on notifications too, so a subagent that finishes during a `t:` turn would end the talk mode.

## 2026-12-01 — the review sent back the session-review skill, mostly over its own brief

Link: [session-review](/agent-skills/skills/session-review/SKILL.md). Noticed by me, as the reviewer, with Haiku as the implementer. The gate and 37 tests were green. The brief asked to cut a long trail to its start and end: on the costliest real session that kept 13 of the 68 messages the user typed. The brief also set a 40000 character digest, which the Bash tool does not show whole, found only by using the skill. Of the implementer: the largest tool results left the subagents out, and SKILL.md gave no command that runs from another repository. The cause of the first two is the brief, which was never tried on a real record before it was sent.

## 2026-12-01 — begin --restart takes the work already done as the unit's base

Link: [conversation run](/agent-skills/skills/agentic-work/conversation-run.md). Noticed by me. It says "if the brief changes, `begin --restart`", and `plan_unit.py` then saves the current checkout as the base, so the work of the earlier rounds would leave the diff that is reviewed. I kept the base and replaced the unit's copy of the brief by hand. Whether the instruction means to discard the work first is a guess.
