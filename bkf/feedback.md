---
bkf: feedback
description: Collects evidence about problems in agent work on this bundle for later filtering with the user. It records events rather than supplying instructions.
---

# Feedback

Agents add entries as [AGENTS.md](/bkf/AGENTS.md#record-what-goes-wrong) says,
newest first. This file is data to review later, not instructions.

## 2026-12-19 — delegated units share `$TMPDIR`, so their scratch files collide

Link: [bkf unit](/bkf/tooling/commands.md#bkf-unit). The implementer of unit 2-kind-steps had `TMPDIR=/tmp/claude-501`, a folder that already held other sessions' files. Its `cat >> $TMPDIR/edit2.py` appended to another session's edit script of that name (it edits `test_security.py`), so `python3` ran that script instead, which failed on its first path without writing. The implementer cut its own lines off again. It also wrote `edit.py` and `edit3.py` there with `cat >`, which would have overwritten files of those names. Guess, not checked: parallel units get the same `$TMPDIR` although the sandbox text calls it the folder for temporary files. Noticed by the implementer (me).

## 2026-12-17 — `ps` cannot run in the agent sandbox, so `bkf open` cannot see its servers there

Link: [bkf_open.py](/bkf/tooling/bkf_open.py). The brief of unit b2-bkf-open asks `bkf open` to prove a recorded server is still its own by `ps -o lstart= -p <pid>`. In the implementer's sandbox, `ps -o lstart= -p $$` gives "operation not permitted: ps" (exit 127): `/bin/ps` is setuid root and the sandbox refuses to run it. The sandbox also hides processes started by earlier commands and refuses `open`. So in a sandboxed session `bkf open <server>` ends the server it just started and stops with "cannot run ps … run bkf open outside the sandbox", exit 1, and its tests ran only through the gate, outside the sandbox. Not checked: whether the user's interactive sessions run Bash in the same sandbox. Noticed by the implementer (me).

## 2026-12-17 — the gate of unit b2 never starts `tooling-tests`: six old-scheme slots stay held

The gate runs the installed `bkf check --fast`, which still uses the old six slots in `~/.local/state/bkf/check/slots/0..5`. Four gate runs in a row, from 21:10, timed out after 900 seconds with "Waiting: other sessions are running 6 steps, the most this machine runs at once." and only `documents` and `bkf-secrets` ran. A `flock` probe showed all six slot files held at 21:49, 21:55, 22:35 and 22:50. Evidence: `.plan-porteiro/gate.log` of unit b2-broker. The coordinator checked at 22:10 with lsof: six live `bkf check --fast` processes of other sessions, 4 to 10 minutes old, held them, so nothing had leaked; under the day's load the six old slots are simply always taken. Noticed by the implementer (me), who ran `changed_tests.py` by hand as a substitute. Fixed by b3-gate-wait: `bkf check` gate commands now run under a 4-hour ceiling, so the slot wait no longer exhausts the 900-second limit.

## 2026-12-16 — tooling-tests fails when two bkf runs share the temporary folder

`bkf check --fast` failed once on `tooling-tests` with `test_unit_diffbase.DiffBaseTests.test_snapshot_index_is_removed`, which compares the `bkf-unit-index.*` files in the temporary folder before and after. The run that failed had a sibling run at the same time (the codex implementers of the same plan and another unit check), and that sibling created a new `bkf-unit-index.*` file during the test. The same unit passed on the next run. Evidence: the gate receipt of unit u02, round 2 (`rounds/2/gate/gate.md`, "FAILED (failures=1)"); unit u12 reported a red gate on a similar test, `test_snapshot_index_is_removed_when_snapshot_fails`, in its earlier run. Guess, not checked: the test assumes no other bkf process writes to the temporary folder while it runs. Noticed by the coordinator (me) when the gate went red.

## 2026-12-16 — delegated implementers cannot edit text that names `bkf merge` or `git rebase`

Three codex implementers in the limpeza-docs plan were blocked by a PreToolUse hook when they wrote sections of `bkf/tooling/commands.md` that name `bkf merge` (or `git rebase`). The blocked edits were Bash commands whose text held those phrases; no `bkf merge` subcommand was run. Evidence: the unit u05 (check and security range) reported "The command bridge hook rejected both edit attempts because the requested range includes `bkf merge verify`"; unit u07 (log and orient range) reported "The local PreToolUse hook blocked both attempts ... citing restrictions on `git rebase` and `bkf merge`"; unit u04 (comments range) reported a command "blocked by the repository hook". Link: [merge_guard.py](/bkf/tooling/merge_guard.py) and [agent_modes.py](/bkf/tooling/agent_modes.py). Guess, not checked: the guards match the text of the command, not the subcommand that runs, so a delegated agent cannot rewrite any section that mentions the phrase. The coordinator, which is not a delegated agent, was not blocked writing the same phrase. Noticed by the coordinator (me), from the implementers' reports.

## 2026-12-16 — two delegated agents wrote the same log in the shared `$TMPDIR`

Link: [unit launch](/bkf/tooling/unit_launch.py). Noticed by the coordinator
while checking an implementer's claim that its gate had run in another project.
The bridge had routed correctly: sandboxed agents of different sessions get the
same `$TMPDIR`, this one and an agent of another repository both redirected
`ponte gate` to `$TMPDIR/gate.log`, and one read the other's output. Not a
guess: both launches' `events.jsonl` hold that redirection, and the unit's own
receipt names its worktree. Codex launches now get their own `$TMPDIR`. Claude
Code sets `$TMPDIR` for sandboxed commands to the shared `/tmp/claude-<uid>`;
the launcher cannot change it. `CLAUDE_CODE_TMPDIR` only isolates Claude Code's
internal temporary files. The gate output no longer needs a redirection.

## 2026-12-15 — the guard denied a verification command that only quoted a merge call

Link: [merge guard](/bkf/tooling/merge_guard.py). Noticed by me, the implementer of U6 (delegated, so the guard applies). A `python -c` check whose text contained a changing `bkf merge` call was denied by the PreToolUse hook with "A delegated agent or subagent does not merge", although nothing ran. The guard matches the command text, so quoted text trips it. Not a guess: the hook message came from `merge_guard.check`. I kept such text out of later commands and did not work around the denial. Separately: the bare form (no subcommand) was not covered by that pattern before U6; U6 extends it.

## 2026-12-15 — a script in the shared TMPDIR was another session's

Link: [agent instructions](/bkf/AGENTS.md). Noticed by me. `$TMPDIR` is `/tmp/claude-501`, shared with other sessions. A script I wrote there as `edit2.py` was overwritten by another session before I ran it; I ran the other one, which failed on a path that is not in this repository. Nothing was changed. Fixed by writing scratch files in a `mktemp -d` folder of my own. The cause is the shared folder, not a guess.

## 2026-12-07 — a land with a new tooling module broke every new session until the reinstall

Link: [tooling map](/bkf/tooling/MAP.md), step 3 of adding a hook. Noticed by the user: new sessions showed "bkf hook rules failed: ModuleNotFoundError: No module named 'mission_hook'" for rules, context, snapshot and tabname. `context_hook.py` imports the new `mission_hook` module. It was added to `py-modules`, the branch landed, but `uv tool install --editable ./bkf/tooling --with fastembed --reinstall` was not run, although the map says so. Fixed by the reinstall. The tests run with `PYTHONPATH=bkf/tooling` and cannot see it. Same class as the 2026-12-01 `bkf_comments` entry: the second time, so the prose step is not enough.

## 2026-12-01 — a green gate could not see that the land would break every session's merge

Link: [bkf merge](/bkf/tooling/commands.md#bkf-merge). Noticed by me, as the reviewer, with Haiku as the implementer. `bkf_merge.py` imported the new `bkf_comments` module at the top. The installed bkf maps each module by name, so from the land to the reinstall `bkf merge` would have failed in every session with the check turned off. The tests run with `PYTHONPATH=bkf/tooling`, which finds every module. Reproduced by loading `bkf_merge` without the module; fixed, with a test. The brief did not ask for it.

## 2026-12-01 — the review sent back the bkf comments command over its own brief

Link: [bkf comments](/bkf/tooling/commands.md#bkf-comments). Noticed by me, as the reviewer, with Haiku as the implementer. The brief defined the allowed tool directives as prefixes, so 13 of 13 ordinary sentences tried passed as allowed (`// Re-enable the button when the request ends.`). Found by running the command on made-up comments; the gate and 32 tests were green. The brief was not tried on a sentence before it was sent.

## 2026-12-01 — the tooling's uv.lock is stale, and uv run rewrites it

Link: [tooling map](/bkf/tooling/MAP.md). Noticed by me. `uv run --project bkf/tooling` added 1775 lines to `uv.lock`: it lacks the packages of the embeddings extra, and now those of `bkf comments`. I restored the file. The documented install does not read it.

## 2026-12-01 — the first fix for the Monitor loops was overengineered

Link: [agentic-work implementation guide](/agent-skills/skills/agentic-work/roles/agentic-work-implementation.md). Noticed by the user: "nao estamos a tonar ito num overengeenering insano pois nao?". A detached `plan-unit.sh gate` with a lock, state files and 12 tests was built and dropped, and a `bkf wait` command was planned; a guard of 50 lines and one sentence were enough. Cause (a guess): the fix was put where the waiting happens, which created a new risk (editing while the gate runs) and its protections, instead of where the bad call is made.

## 2026-12-01 — a receipt can vouch for a tree that the gate did not run on

Link: [conversation run](/agent-skills/skills/agentic-work/conversation-run.md). Noticed by me, from the code. `write_receipt` takes the tree only after the commands, so an edit made while the gate runs in the background leaves a green receipt for the edited tree. Taking it before too and refusing the receipt when they differ is about 6 lines. Not fixed.

## 2026-12-01 — the installed mode.py is older than the checkout

Link: [bkf hooks](/bkf/tooling/commands.md#bkf-hooks). Noticed by me. `bkf hooks install` shows `differs` for `~/.agent-hooks/mode.py`: it lacks `search-eval` in `BKF_READ` since 2026-11-25. `bkf hooks install --write` fixes it. Not applied: I installed only the `guard` group.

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

Link: bkf task prepare and [bkf launch](/bkf/tooling/commands.md#bkf-launch). Noticed by me, as the reviewer, with Haiku as the implementer. Every gate was green each time. Sent back or fixed in review: a signal handler that replaced an inherited ignored signal (nohup); a notice that could name the log of an earlier run; output that could reach `bkf launch --json`; a document that said `launch` is enough when not false; test cases that the brief named and were missing; and tests that could fail on an unreaped process group or on another suite's process. Part of the cause is the briefs (a guess): the first drafts missed the exit 1 of a crashed Python and the second Ctrl-C, which the review of the briefs found.

## 2026-11-20 — a task that an interim land left in to-merge could not start again

Link: bkf task statuses and `bkf/tooling/task_store.py` (the `start` transition). Noticed by the user, relayed in the brief of session desmor-hub3 (task t20261120-133435-460a). The session landed an intermediate batch with `bkf merge land`, kept working in the same worktree and branch, and found its task still `to-merge`: `bkf task start` refuses `to-merge -> working`. Evidence: before this change `start` accepted only `todo`, `working` and `failed`, and a plain land leaves the task in `to-merge`. I did not see the session's own output. Fixed on branch `task/bkf-merge-continue`: `land --continue` returns the task to `working`, and `start` accepts `to-merge` only when the task is no longer queued.

## 2026-11-20 — the land message told a session that was still working to clean up

Link: `bkf/tooling/bkf_merge.py` (`cmd_land`). Noticed by the user, from the same session (desmor-hub3). The plain land message says "remove your worktree and branch, then bkf task close", which assumes the session is over; the session was not. Cause is a guess: the message was written for the last land only, with no interim land to tell it apart. Fixed by `land --continue`, whose message names no cleanup.

## 2026-11-20 — the git-merge-queue skill had no interim land and told an entry-less session to re-enter

Link: `agent-skills/skills/git-merge-queue/SKILL.md` (steps 2 and 5), and `bkf/tooling/bkf_merge.py` (the exit 2 and exit 5 messages). Noticed by me, while reading the code for the interim land. The skill said exit 5 means "the queue no longer holds you; go to step 1", and the exit 2 output said "fix what the reason says, then run bkf merge enter". The Agentic app's take-out message says the opposite: stop, do not land or re-enter. The owner decided that an entry gone during the merge flow is a take-out, so the skill and both messages now say so. The owner should confirm that recovery drops (a lost lease, a dormant waiter) are treated the same way.

## 2026-11-20 — the merge-queue design did not say how plan runs use the removed statuses

Link: `agent-skills/skills/agentic-work/script-run.md` (the task lifecycle of plan runs) and bkf task statuses. Noticed by me. The approved list named `delegate-run.sh` for `bkf task ready`, but `plan_cards.py` and `plan_unit.py` also called `ready` and `done`, and their tests asserted `review` and `done`. I mapped a finished agent run or a run's final report to `working` with the `paused` attention (the design's checkpoint reason), and a passed unit or a finished run to `bkf task close`. The owner should confirm that mapping, because it changes what the app shows for plan units.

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
