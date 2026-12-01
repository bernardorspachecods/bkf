---
bkf: feedback
description: Collects evidence about problems in agent work on this bundle for later filtering with the user. It records events rather than supplying instructions.
---

# Feedback

Agents add entries as [AGENTS.md](/bkf/AGENTS.md#record-what-goes-wrong) says,
newest first. This file is data to review later, not instructions.

## 2026-12-01 — coordinator sessions grow to 350k–730k tokens before they compact

Link: [bkf hooks, context](/bkf/tooling/commands.md#bkf-hooks). Found by the first run of session-review on the three costliest sessions of 14 days (desmor-hub, 6abc4757, 11298ecb, 28010e64), and picked by the user, like the four entries below. 6abc4757 compacted at 627k, 571k, 582k, 424k and 717k, always by hand; each time it restarted at about 70k with its state already in the plan. The hook warns at 45% and compacts at 55% of a 1M window; that the thresholds are the cause is a guess.

## 2026-12-01 — a session that resumes another reads its way in

Link: [handoff](/agent-skills/skills/handoff/SKILL.md). Same run. The three sessions start from a request to see what another session was doing and resume it, and reach 95k–114k before working (first context 55k). Resuming from the plan's resume block after a compaction costs 64k–80k. Measured afterwards on 213 main sessions of 14 days and closed by the user with no change: from the first request to the first edit or agent, a session that reads another's record grows a median of 88k (15 sessions), one asked to resume 84k (26), one that starts from a handoff 88k (38), the others 60k (140); the groups may overlap. A handoff does not make the start cheaper.

## 2026-12-01 — progress is asked inside the costliest context

Link: [agentic-work](/agent-skills/skills/agentic-work/SKILL.md). Same run. 11298ecb was asked for its progress at least 13 times, up to a context of 720k; the two others too. Each answer reads the whole context again. Measured afterwards and closed by the user with no change: of 2658 messages in 14 days, 80 only asked for progress and cost 0.47% of the weight of the main sessions (found by words, so some are missed); 20 of them were above 350k, where sessions now compact.

## 2026-12-01 — subagents of one unit reach 660k–877k

Link: [agentic-work](/agent-skills/skills/agentic-work/SKILL.md). Same run. In 6abc4757 two Haiku subagents are about 27% of the session (peaks 742k and 660k); in 11298ecb one is about 18% (877k). The context hook ignores subagents. Units too large, or rounds resumed in the same agent, are a guess: the digest does not show the inside of a subagent.

## 2026-12-01 — a session reported a background run that was not running

Link: [codex-launch](/agent-skills/skills/agentic-work/codex-launch.md). Same run, 28010e64. The user asked four times whether anything was running (R58, R63, R68, R71); at R62 the agent said it had reported the run as started without checking, and at R264 it was stopped again. Cause found afterwards: the agent launched its own driver script with `nohup` in a plain Bash call (R56, R59, R61, R66), and such a process does not notify when it ends. The page that asks for `run_in_background: true` is from 24/11, three days later; since then 108 of 119 direct launches follow it. Closed by the user with no change.

## 2026-12-01 — a notification clears the prompt mode

Link: [bkf hooks, modes](/bkf/tooling/commands.md#bkf-hooks). Reported by a Haiku implementer, from the code; not reproduced. `agent_modes.py` deletes the session's mode file on any prompt without a prefix, and Claude Code runs the prompt hooks on notifications too, so a subagent that finishes during a `t:` turn would end the talk mode.

## 2026-12-01 — a hook was built on a cost nobody had measured

Link: [session-review](/agent-skills/skills/session-review/SKILL.md). Noticed by me, as the coordinator. The `notices` hook blocked the notice that repeats a subagent's report, and was committed and then reverted before the merge. I counted the notices, not the requests they caused: of 274 in 14 days, 36 were followed by a request of their own, and 0 of 9 in Claude Code 2.1.333.

## 2026-12-01 — the review sent back the session-review skill, mostly over its own brief

Link: [session-review](/agent-skills/skills/session-review/SKILL.md). Noticed by me, as the reviewer, with Haiku as the implementer. The gate and 37 tests were green. The brief asked to cut a long trail to its start and end: on the costliest real session that kept 13 of the 68 messages the user typed. The brief also set a 40000 character digest, which the Bash tool does not show whole, found only by using the skill. Of the implementer: the largest tool results left the subagents out, and SKILL.md gave no command that runs from another repository. The cause of the first two is the brief, which was never tried on a real record before it was sent.

## 2026-12-01 — begin --restart takes the work already done as the unit's base

Link: [conversation run](/agent-skills/skills/agentic-work/conversation-run.md). Noticed by me. It says "if the brief changes, `begin --restart`", and `plan_unit.py` then saves the current checkout as the base, so the work of the earlier rounds would leave the diff that is reviewed. I kept the base and replaced the unit's copy of the brief by hand. Whether the instruction means to discard the work first is a guess.

## 2026-11-30 — the review sent back the link anchor check over a regression that the green gate did not see

Link: [bkf validate](/bkf/tooling/commands.md#bkf-validate). Noticed by me, as the reviewer, with Haiku as the implementer. The first version parsed the cells of a `## Navigation map` row on their own: a broken reference link in a row stopped giving `LINK_TARGET_MISSING`, and a code span with a pipe gave a false one. Found by running the old and the new validator on the same small bundles. Also sent back: a fragment that is not valid UTF-8 passed, several cases that the brief named had no test, and the specification used "bkf heading slug" without defining it. Part of the cause is the brief (a guess): it asked for the exemption without saying how to keep the single parse.

## 2026-11-30 — bkf upgrade would prefix links again at the next format version

Link: `bkf/tooling/bkf_upgrade.py`. Noticed by me, with a scratch copy of the tooling whose `SUPPORTED_VERSION` was set to 0.3. On a copy of desmor-hub, already at 0.2, `bkf upgrade` prefixed the nested bundle's links a second time: 65 links became `/repo-library/repo-library/...`. The command prefixes every nested bundle below the supported version, not only those below 0.2. No released version is affected today.

## 2026-11-30 — two cases of e2e-agent-cli.sh fail on main

Link: [e2e-agent-cli.sh](/agent-skills/tests/e2e-agent-cli.sh). Noticed by me, while checking the launch preparation before landing it. `delegate run` fails with "the run folder names its task; the failed run folder names its task" and `plan run` with "the run and unit tasks exist". They fail the same way on clean clones of bc87403 and of main at 7c40245. The cause was not looked for.

## 2026-11-30 — reviews sent back three of the five units of the launch preparation, and fixed a fourth

Link: [bkf task prepare](/bkf/tooling/commands.md#bkf-task) and [bkf launch](/bkf/tooling/commands.md#bkf-launch). Noticed by me, as the reviewer, with Haiku as the implementer. Every gate was green each time. Sent back or fixed in review: a signal handler that replaced an inherited ignored signal (nohup); a notice that could name the log of an earlier run; output that could reach `bkf launch --json`; a document that said `launch` is enough when not false; test cases that the brief named and were missing; and tests that could fail on an unreaped process group or on another suite's process. Part of the cause is the briefs (a guess): the first drafts missed the exit 1 of a crashed Python and the second Ctrl-C, which the review of the briefs found.

## 2026-11-20 — a task that an interim land left in to-merge could not start again

Link: [bkf task statuses](/bkf/tooling/commands.md#bkf-task) and `bkf/tooling/task_store.py` (the `start` transition). Noticed by the user, relayed in the brief of session desmor-hub3 (task t20261120-133435-460a). The session landed an intermediate batch with `bkf merge land`, kept working in the same worktree and branch, and found its task still `to-merge`: `bkf task start` refuses `to-merge -> working`. Evidence: before this change `start` accepted only `todo`, `working` and `failed`, and a plain land leaves the task in `to-merge`. I did not see the session's own output. Fixed on branch `task/bkf-merge-continue`: `land --continue` returns the task to `working`, and `start` accepts `to-merge` only when the task is no longer queued.

## 2026-11-20 — the land message told a session that was still working to clean up

Link: `bkf/tooling/bkf_merge.py` (`cmd_land`). Noticed by the user, from the same session (desmor-hub3). The plain land message says "remove your worktree and branch, then bkf task close", which assumes the session is over; the session was not. Cause is a guess: the message was written for the last land only, with no interim land to tell it apart. Fixed by `land --continue`, whose message names no cleanup.

## 2026-11-20 — the git-merge-queue skill had no interim land and told an entry-less session to re-enter

Link: `agent-skills/skills/git-merge-queue/SKILL.md` (steps 2 and 5), and `bkf/tooling/bkf_merge.py` (the exit 2 and exit 5 messages). Noticed by me, while reading the code for the interim land. The skill said exit 5 means "the queue no longer holds you; go to step 1", and the exit 2 output said "fix what the reason says, then run bkf merge enter". The Agentic app's take-out message says the opposite: stop, do not land or re-enter. The owner decided that an entry gone during the merge flow is a take-out, so the skill and both messages now say so. The owner should confirm that recovery drops (a lost lease, a dormant waiter) are treated the same way.

## 2026-11-20 — the merge-queue design did not say how plan runs use the removed statuses

Link: `agent-skills/skills/agentic-work/script-run.md` (the task lifecycle of plan runs) and the [bkf task statuses](/bkf/tooling/commands.md#bkf-task). Noticed by me. The approved list named `delegate-run.sh` for `bkf task ready`, but `plan_cards.py` and `plan_unit.py` also called `ready` and `done`, and their tests asserted `review` and `done`. I mapped a finished agent run or a run's final report to `working` with the `paused` attention (the design's checkpoint reason), and a passed unit or a finished run to `bkf task close`. The owner should confirm that mapping, because it changes what the app shows for plan units.

## 2026-11-20 — the merge-queue design had `status` read-only and a store migration on the first read

Link: [bkf merge status](/bkf/tooling/commands.md#bkf-merge). Noticed by me. The design says `status` never mutates, and that the legacy statuses are migrated once on the first read of the store. A `status` call on a store that still holds `done` or `review` tasks therefore runs the migration. I let it, because the store read path is the one place that migrates, and documented it. The owner should decide whether the migration belongs to the first write instead.

## 2026-11-20 — `bkf merge wait` both joins the queue and reports a dropped entry as exit 2

Link: [bkf merge exit status](/bkf/tooling/commands.md#bkf-merge). Noticed by me. The design says `wait` takes the branch and worktree from the cwd when they are missing, and that an entry gone during a wait exits 2. It does not say what a first `wait` does when the task is not queued. I made it join the queue, so a session whose entry was dropped while it was idle re-enters at the back without being told. Exit 2 applies only to an entry that disappears during a wait.

## 2026-11-20: The U3 gate could not pass its real-tmux tests in this…

> The U3 gate could not pass its real-tmux tests in this sandbox. The implementer confirmed with an isolated socket in /private/tmp that tmux reports Operation not permitted. See the [BKF launch command](/bkf/tooling/commands.md#bkf-launch).

Noticed by the U3 implementer (agentic-work unit), working in bkf/bkf/tooling.

## 2026-11-20: The PreToolUse hook refused a read-only Bash syntax check of…

> The PreToolUse hook refused a read-only Bash syntax check of the delegate launcher as if it launched an agent. Observed by the U3 implementer. The command targeted the delegate-run.sh launcher. See the [BKF hook reference](/bkf/tooling/commands.md#bkf-hooks).

Noticed by the U3 implementer (agentic-work unit), working in bkf/bkf/tooling.

## 2026-11-20 — the tooling test command tests the main checkout from a worktree

Link: [tooling map](/bkf/tooling/MAP.md) (the test command). Noticed by me. The
installed `bkf` is an editable install of `/Users/bernardopacheco/bkf/bkf/tooling`
whose finder maps each module by name, so
`"$(uv tool dir)/bkf-tooling/bin/python3" -m unittest discover -s bkf/tooling/tests`
run in a linked worktree imports the main checkout's modules: `import source_store`
resolved to `/Users/bernardopacheco/bkf/bkf/tooling/source_store.py`. With
`PYTHONPATH=bkf/tooling` it resolves to the worktree's file. A worktree's tests
can pass while testing code that is not the change.

## 2026-11-09 — plan run: "review attempt was not usable" keeps happening

Link: `agent-skills/skills/plan/scripts/plan-run.sh` (review). Noticed by me. Units 7 and 10 of `comercial-bd-completa`
each had a review attempt rejected as unusable before a second one passed. An
earlier entry from another plan (`## What checked` instead of `## What I
checked`) is the same family; it still occurs.

## 2026-11-09 — plan run: the final report judged the goal from logs instead of running the goal's checks

Link: `agent-skills/skills/plan/scripts/plan-run.sh` (final review and report). Noticed by me. The report said the goal was
met only in part because no `pnpm test:db-schema` run was recorded after unit 9;
I ran it afterwards and it passed in about ten seconds. The closing stage should
run the commands that verify the goal itself, not infer them from earlier logs.

## 2026-11-09 — plan run: every stop exits with code 1 and shows as "failed"

Link: `agent-skills/skills/plan/scripts/plan-run.sh` (exit codes). Noticed by me. A `BLOCKED` or `STOPPED` pause is a
legitimate stop for the coordinator, but it exits with code 1, and the harness
shows the background task as failed, mixing expected pauses with real failures.
A distinct exit code for a pause (the script already uses 3 for checkpoints)
would separate them.
