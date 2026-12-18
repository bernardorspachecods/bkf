---
description: Defines the BKF command interfaces and implements tools that generate inventories, and validate bundles.
---

# BKF Tooling Map

Start with `bkf help` for the usage of each command and `commands.md` for why it exists
and the rules it enforces. The implementation files are linked below.

To run the tests, use the commands below from the repository root; they assume
`bkf` is installed per `INSTALL.md`. The tooling tests need the dependencies in
the installed tool's environment, so plain `python3` does not run them. The
installed tool imports the checkout it was installed from: in another checkout
or a linked worktree, set `PYTHONPATH=bkf/tooling` so the tests run this code.

```sh
PYTHONPATH=bkf/tooling "$(uv tool dir)/bkf-tooling/bin/python3" -m unittest discover -s bkf/tooling/tests
```

To add or change a hook:

1. Register it in `registrations()` in [bkf_hooks.py](/bkf/tooling/bkf_hooks.py); a new group also goes in `HOOK_NAMES`, which sets the `--only` choices. Add a probe case in `_probe_command` if the hook needs special probe input, because `install --write` and `status` run every registered command with probe input.
2. Handle its `bkf hooks run <event>` in [hook_events.py](/bkf/tooling/hook_events.py), as every event but `rules` is: the event name in `EVENTS`, a branch in `main`, and a case in `_probe`, which rejects an event it does not know. Put a substantial handler in its own module.
3. Add a new module to `py-modules` in [pyproject.toml](/bkf/tooling/pyproject.toml); the installed command fails with `ModuleNotFoundError` until it is reinstalled with `--reinstall`.
4. Add tests in `tests/test_hooks.py` and `tests/test_hook_events.py`.
5. Record the hook's purpose and any rule it enforces in the [`bkf hooks` section](/bkf/tooling/commands.md#bkf-hooks), each group's purpose in one line and the rules it enforces; the code holds how it runs.
6. Run the tests, reinstall, then `bkf hooks install` to preview, `bkf hooks install --write` and `bkf hooks status`.

To add a command, give it an entry in `COMMANDS` in [bkf_cli.py](/bkf/tooling/bkf_cli.py), which also feeds `bkf help`, and a section and a navigation-map row in [commands.md](/bkf/tooling/commands.md); steps 3, 4 and the tests of step 6 apply as for a hook.

## Member inventory

<!-- BKF:GENERATED-MEMBER-INVENTORY:START -->
| What it is | Document |
| --- | --- |
| What the repository's bkf.json declares to the bkf tools, which sections exist and who owns each contract, and how a section changes. This document owns the file; the others link to it. | [bkf-json.md](/bkf/tooling/bkf-json.md) |
| Explains why each bkf command exists and the rules it enforces. Usage, options, exit statuses and output are in `bkf help` and the code; the format rules are owned by the specification and profiles. | [commands.md](/bkf/tooling/commands.md) |
| Owns the design of bkf insights, the archive and analysis of Claude Code sessions: why it replaces reading a few costly sessions, the contracts every later stage builds on, the stages still to build and what was refused. Usage is in bkf help; why the command exists is in commands.md. | [insights.md](/bkf/tooling/insights.md) |
<!-- BKF:GENERATED-MEMBER-INVENTORY:END -->

## Artifact references

- [generate_inventory.py](/bkf/tooling/generate_inventory.py) — Open it when changing inventory generation.
- [skills.py](/bkf/tooling/skills.py) — Open it when changing `bkf skills` behavior.
- [skill_catalog_common.py](/bkf/tooling/skill_catalog_common.py) — Open it when changing skill package or catalog validation.
- [relink.py](/bkf/tooling/relink.py) — Open it when changing link rewriting for moves or relinks.
- [bkf_git.py](/bkf/tooling/bkf_git.py) — Open it when changing `bkf prune` behavior.
- [bkf_mv.py](/bkf/tooling/bkf_mv.py) — Open it when changing `bkf mv` behavior.
- [bkf_check.py](/bkf/tooling/bkf_check.py) — Open it when changing `bkf check` behavior.
- [bkf_test.py](/bkf/tooling/bkf_test.py) — Open it when changing `bkf test` behavior or how test files are matched to kinds.
- [check_broker.py](/bkf/tooling/check_broker.py) — Asks the machine broker, if one is configured, for a step's cores and memory; open it when changing how `bkf check` finds, talks to, or releases a broker.
- [check_plan.py](/bkf/tooling/check_plan.py) — Reads the `check` section and decides what changed; open it when a step runs, or is skipped, and should not be.
- [check_store.py](/bkf/tooling/check_store.py) — Open it when changing `bkf check` pass records or concurrency limits.
- [bkf_security.py](/bkf/tooling/bkf_security.py) — Open it when changing `bkf security` behavior.
- [security_rules.py](/bkf/tooling/security_rules.py) — Open it when changing shared security check rules.
- [security_secrets.py](/bkf/tooling/security_secrets.py) — Open it when changing secret detection.
- [security_supply.py](/bkf/tooling/security_supply.py) — Open it when changing dependency and workflow checks.
- [security_tools.py](/bkf/tooling/security_tools.py) — Open it when changing pinned security tools.
- [bkf_comments.py](/bkf/tooling/bkf_comments.py) — Open it when changing `bkf comments` behavior.
- [bkf_upgrade.py](/bkf/tooling/bkf_upgrade.py) — Open it when changing bundle upgrades.
- [bkf_relink.py](/bkf/tooling/bkf_relink.py) — Open it when changing `bkf relink` behavior.
- [sent_log.py](/bkf/tooling/sent_log.py) — Open to change the log of prompts that `bkf send` and `bkf launch` delivered.
- [bkf_send.py](/bkf/tooling/bkf_send.py) — Open to change how `bkf send` checks a target pane and delivers a message.
- [generate_skill_catalog.py](/bkf/tooling/generate_skill_catalog.py) — Open it when changing skill catalog generation.
- [validate_skill_catalog.py](/bkf/tooling/validate_skill_catalog.py) — Open it when changing skill catalog validation.
- [bkf_common.py](/bkf/tooling/bkf_common.py) — Open it when changing shared document and map parsing.
- [navigation_map.py](/bkf/tooling/navigation_map.py) — Open it when changing navigation map validation.
- [validate_bundle.py](/bkf/tooling/validate_bundle.py) — Open it when changing bundle validation.
- [updates.py](/bkf/tooling/updates.py) — Open it when changing format update selection.
- [hook_events.py](/bkf/tooling/hook_events.py) — Open it when changing hook event handling.
- [pane_state.py](/bkf/tooling/pane_state.py) — Open to change what the `pane` hook records per tmux pane (agent pid, dialog open) for `bkf send`.
- [comments_fix.py](/bkf/tooling/comments_fix.py) — Open it when changing `bkf comments --fix` behavior.
- [merge_hook.py](/bkf/tooling/merge_hook.py) — Handles the `merge` hook: renews the merge lease on each prompt, stop and tool use; open it when a queued branch's lease lapses.
- [comments_hook.py](/bkf/tooling/comments_hook.py) — Open it when changing comments hook enforcement.
- [session_number.py](/bkf/tooling/session_number.py) — Open it when changing session naming.
- [merge_guard.py](/bkf/tooling/merge_guard.py) — Keeps delegated agents and Antigravity subagents out of the merge queue; open it when a call is wrongly denied or allowed.
- [background_limit.py](/bkf/tooling/background_limit.py) — Open it when a command is wrongly denied or let through for lacking a time limit or for backgrounding with `&`, or a stop is wrongly blocked.
- [verify_guard.py](/bkf/tooling/verify_guard.py) — Open it when a command is wrongly denied or let through as waiting by polling (a long `sleep`, a loop on the load average) or as tests run by hand in a `check` version 2 repository.
- [bkf_hooks.py](/bkf/tooling/bkf_hooks.py) — Open it when registering hooks or changing hook installation.
- [context_hook.py](/bkf/tooling/context_hook.py) — Open it when changing context compaction reminders.
- [mission_hook.py](/bkf/tooling/mission_hook.py) — Open it when changing mission reminders.
- [default_rules.txt](/bkf/tooling/default_rules.txt) — Open it when changing the installed default agent rules.
- [check_rule.txt](/bkf/tooling/check_rule.txt) — Open it when changing the `bkf check` orientation rule.
- [landing_rule.txt](/bkf/tooling/landing_rule.txt) — Open it when changing the branch landing rule.
- [document_rule.txt](/bkf/tooling/document_rule.txt) — Open it when changing the document orientation rule.
- [insights_store.py](/bkf/tooling/insights_store.py) — Open it when changing the insights schema, how transcripts are read, or what a project is.
- [insights_signals.py](/bkf/tooling/insights_signals.py) — Open it when a failure signal counts the wrong thing or a session is flagged wrongly.
- [insights_repeats.py](/bkf/tooling/insights_repeats.py) — Open it when repeated prompts are grouped wrongly.
- [insights_report.py](/bkf/tooling/insights_report.py) — Open it when changing what `bkf insights report` shows or how it counts sessions, prompts and clusters.
- [agent_modes.py](/bkf/tooling/agent_modes.py) — Open it when changing prompt prefix behavior or git operation blocks.
- [bkf_cli.py](/bkf/tooling/bkf_cli.py) — Open it when adding or changing command dispatch.
- [pyproject.toml](/bkf/tooling/pyproject.toml) — Open it when changing the package install or command entry point.
- [orient.py](/bkf/tooling/orient.py) — Open it when changing session start orientation.
- [search.py](/bkf/tooling/search.py) — Open it when changing document search.
- [search_eval.py](/bkf/tooling/search_eval.py) — Open it when changing search ranking evaluation.
- [search_agent_bench.py](/bkf/tooling/search_agent_bench.py) — Open it when changing agent search benchmarks.
- [search_attached.py](/bkf/tooling/search_attached.py) — Open it when changing attached text search.
- [bkf_launch.py](/bkf/tooling/bkf_launch.py) — Open it when changing interactive session launch.
- [bkf_store.py](/bkf/tooling/bkf_store.py) — The store folder, lock, atomic writes and repository identity; open it when a store write or lock misbehaves.
- [merge_store.py](/bkf/tooling/merge_store.py) — Open it when changing merge queue state or turn recovery.
- [merge_git.py](/bkf/tooling/merge_git.py) — Open it when changing git state checks for merges.
- [bkf_merge.py](/bkf/tooling/bkf_merge.py) — Open it when changing `bkf merge` commands or status output.
- [merge_flow.py](/bkf/tooling/merge_flow.py) — Runs the bare `bkf merge` flow; open it when that flow stops at the wrong step.
- [bkf_release.py](/bkf/tooling/bkf_release.py) — Open to change what `bkf release` checks, shows or signs before it pushes a release tag.
- [release_runs.py](/bkf/tooling/release_runs.py) — Rule R: decides from GitHub's run history whether a release tag of a commit succeeded; open it when a successful release is not recognized, or a failed one is.
- [bkf_plan.py](/bkf/tooling/bkf_plan.py) — Implements `bkf plan`: creates, approves, lists, reports and writes plan folders; open it when a plan lands in the wrong folder.
- [bkf_unit.py](/bkf/tooling/bkf_unit.py) — Open it when changing the `bkf unit` driver.
- [unit_launch.py](/bkf/tooling/unit_launch.py) — Open it when changing unit launch.
- [unit_agent.py](/bkf/tooling/unit_agent.py) — Open it when adding an agent backend or changing its defaults.
- [unit_session.py](/bkf/tooling/unit_session.py) — Open it when an agent is not resumed, or resumed when it should start anew.
- [session_tmux.py](/bkf/tooling/session_tmux.py) — Opens a window in tmux, iTerm2 or Terminal.app, grouped by repository, and names each repository's session; open it when a window lands in the wrong place.
- [session_worktree.py](/bkf/tooling/session_worktree.py) — Open it when changing task worktree creation.
- [session_prepare.py](/bkf/tooling/session_prepare.py) — Implements `bkf prepare`; open it when a folder is not prepared, is prepared again, or leaves a notice.
- [prepare_record.py](/bkf/tooling/prepare_record.py) — Keeps the record of a tree's `worktree.inputs` fingerprint and says when `bkf check` prepares it again; open it when a prepared tree is prepared again, or is not.
- [audit.py](/bkf/tooling/audit.py) — Open it when changing the `bkf:` audit report.
- [read_guard.py](/bkf/tooling/read_guard.py) — Open it when changing guarded document reads.
- [log_entry.py](/bkf/tooling/log_entry.py) — Open it when changing idea or feedback logging.
- [visual_diff.py](/bkf/tooling/visual_diff.py) — Open it when changing visual comparison output.
- [bkf_visual.py](/bkf/tooling/bkf_visual.py) — Open it when changing `bkf visual` behavior.
- [claude_harness.py](/bkf/tooling/claude_harness.py) — Open it when changing the `bkf hand` Claude harness.
- [visual_notes.py](/bkf/tooling/visual_notes.py) — Open it when changing visual report notes.
- [visual_report.py](/bkf/tooling/visual_report.py) — Open it when changing visual report.
- [requirements.txt](/bkf/tooling/requirements.txt) — Open it when changing tooling dependencies.
