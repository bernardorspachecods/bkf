---
description: Defines the BKF command interfaces and implements tools that generate inventories, and validate bundles.
---

# BKF Tooling Map

Start with `bkf help` for the command list and `commands.md` for the installed
CLI. The implementation files are linked below.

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
5. Describe the behavior in the [`bkf hooks` section](/bkf/tooling/commands.md#bkf-hooks), its only owner, including the group list in its usage line.
6. Run the tests, reinstall, then `bkf hooks install` to preview, `bkf hooks install --write` and `bkf hooks status`.

To add a command, give it an entry in `COMMANDS` in [bkf_cli.py](/bkf/tooling/bkf_cli.py), which also feeds `bkf help`, and a section and a navigation-map row in [commands.md](/bkf/tooling/commands.md); steps 3, 4 and the tests of step 6 apply as for a hook.

## Member inventory

<!-- BKF:GENERATED-MEMBER-INVENTORY:START -->
| What it is | Document |
| --- | --- |
| What the repository's bkf.json declares to the bkf tools, which sections exist and who owns each contract, and how a section changes. This document owns the file; the others link to it. | [bkf-json.md](/bkf/tooling/bkf-json.md) |
| Explains how to install the central bkf command and documents each subcommand's invocation, options, and exit status. The command list is `bkf help`; the rules they apply are owned by the specification and profiles. | [commands.md](/bkf/tooling/commands.md) |
<!-- BKF:GENERATED-MEMBER-INVENTORY:END -->

## Artifact references

- [generate_inventory.py](/bkf/tooling/generate_inventory.py) — Implements preview, check, and write modes for BKF member inventories.
- [skills.py](/bkf/tooling/skills.py) — Combines inventory, injected-text, and skill-catalog checks and writes for `bkf skills`.
- [skill_catalog_common.py](/bkf/tooling/skill_catalog_common.py) — Validates skill packages and generates the skill catalog.
- [relink.py](/bkf/tooling/relink.py) — Shares the link rewriting for `bkf mv` and `bkf relink`: Markdown and HTML link rules, bundle file discovery, and the move application.
- [bkf_git.py](/bkf/tooling/bkf_git.py) — Implements `bkf prune`: the preview or write of merged branches and their clean worktrees.
- [bkf_mv.py](/bkf/tooling/bkf_mv.py) — Implements `bkf mv`: validates the move, runs `git mv`, rewrites links, and refreshes inventories.
- [bkf_check.py](/bkf/tooling/bkf_check.py) — Implements `bkf check`: runs the chosen steps at the same time, reports them and remembers what passed.
- [check_plan.py](/bkf/tooling/check_plan.py) — Reads the `check` section and decides what changed; open it when a step runs, or is skipped, and should not be.
- [check_store.py](/bkf/tooling/check_store.py) — Keeps what passed, the logs, the times and the machine-wide limit of steps for `bkf check`.
- [bkf_security.py](/bkf/tooling/bkf_security.py) — Implements `bkf security`: runs the checks of each area and separates what the branch brings from what the target already had.
- [security_commands.py](/bkf/tooling/security_commands.py) — Reads the commands each file runs and finds the unpinned package each downloads; open when `unpinned-run` is wrong.
- [security_rules.py](/bkf/tooling/security_rules.py) — Reads the `security` section of `bkf.json` and holds what every security check shares: the finding and how commands are run.
- [security_secrets.py](/bkf/tooling/security_secrets.py) — Decides whether a value in an env file is worth stealing, and finds private keys on disk and credentials in commits.
- [security_supply.py](/bkf/tooling/security_supply.py) — Checks lockfiles, release age, floating versions, tools run without a version, known vulnerabilities and workflows.
- [security_tools.py](/bkf/tooling/security_tools.py) — Pins the version and checksum of gitleaks, osv-scanner and zizmor, and installs them in the state folder on first use.
- [bkf_comments.py](/bkf/tooling/bkf_comments.py) — Implements `bkf comments`: finds code comments with tree-sitter and reports those outside the allowed list.
- [bkf_upgrade.py](/bkf/tooling/bkf_upgrade.py) — Implements `bkf upgrade`: migrates bundles to format 0.3, removing the `bkf_version` of each former nested folder.
- [bkf_relink.py](/bkf/tooling/bkf_relink.py) — Implements `bkf relink`: finds moves by git rename detection, applies `--map` moves, reports unresolved links, and sets its exit statuses.
- [bkf_send.py](/bkf/tooling/bkf_send.py) — Open to change how `bkf send` checks a target pane and delivers a message.
- [generate_skill_catalog.py](/bkf/tooling/generate_skill_catalog.py) — Writes or prints the generated skill catalog.
- [validate_skill_catalog.py](/bkf/tooling/validate_skill_catalog.py) — Validates skill metadata and catalog consistency.
- [bkf_common.py](/bkf/tooling/bkf_common.py) — Shares frontmatter parsing and map-scope logic across BKF tools.
- [navigation_map.py](/bkf/tooling/navigation_map.py) — Parses a document's `## Navigation map` table and checks it against the document's headings; shared by `bkf validate` and the guard hook.
- [validate_bundle.py](/bkf/tooling/validate_bundle.py) — Checks BKF bundle structure, metadata, maps, and links.
- [updates.py](/bkf/tooling/updates.py) — Prints the format update documents needed by one or more BKF bundles.
- [hook_events.py](/bkf/tooling/hook_events.py) — Handles every `bkf hooks run` event; open it to change what a hook does.
- [pane_state.py](/bkf/tooling/pane_state.py) — Open to change what the `pane` hook records per tmux pane (agent pid, dialog open) for `bkf send`.
- [comments_fix.py](/bkf/tooling/comments_fix.py) — Implements `bkf comments --fix`: removes the reported comments from one source, proves the result unchanged apart from them, and writes only the proven files.
- [merge_hook.py](/bkf/tooling/merge_hook.py) — Handles the `merge` hook: renews the merge lease on each prompt, stop and tool use; open it when a queued branch's lease lapses.
- [comments_hook.py](/bkf/tooling/comments_hook.py) — Handles the `comments` hook: after an edit, blocks while the edited files hold comments the rules do not allow, when `bkf comments --enforce on` is set.
- [session_number.py](/bkf/tooling/session_number.py) — Chooses the `<repo><N>` name (`bkf1`, `bkf2`) that the `tabname` hook gives an interactive Claude session on its first prompt.
- [merge_guard.py](/bkf/tooling/merge_guard.py) — Keeps delegated agents and Antigravity subagents out of the merge queue; open it when a call is wrongly denied or allowed.
- [background_limit.py](/bkf/tooling/background_limit.py) — Open it when a command is wrongly denied or let through for lacking a time limit or for backgrounding with `&`, or a stop is wrongly blocked.
- [bkf_hooks.py](/bkf/tooling/bkf_hooks.py) — Previews, installs and reports the hook groups for Claude Code, Codex and Antigravity (`agy`); open it to register a hook.
- [context_hook.py](/bkf/tooling/context_hook.py) — Warns before context compaction and restores the session continuation note after compaction.
- [mission_hook.py](/bkf/tooling/mission_hook.py) — Marks a `/mission` session and words the reminder the `context` hook sends after compaction.
- [default_rules.txt](/bkf/tooling/default_rules.txt) — Holds the default standing rules that `bkf hooks install --write` copies to `~/.agent-hooks/rules.md` when that file is missing.
- [check_rule.txt](/bkf/tooling/check_rule.txt) — Holds the line on when to run `bkf check` that `bkf orient` gives a session where `bkf.json` declares checks.
- [landing_rule.txt](/bkf/tooling/landing_rule.txt) — Holds the line that `bkf orient` gives every session in a git repository (not delegated) on how the branch lands with `bkf merge`.
- [document_rule.txt](/bkf/tooling/document_rule.txt) — Holds the rule on what documents hold that `bkf orient` and the `SubagentStart` hook give every agent in a bundle; the `repo-maintenance` skill owns the full rules.
- [agent_modes.py](/bkf/tooling/agent_modes.py) — Implements the `w:` and `t:` prompt-prefix hook and the `git stash` and rebase blocks, copied to the user's home on install.
- [bkf_cli.py](/bkf/tooling/bkf_cli.py) — Dispatches the installed `bkf` command to the focused tooling modules.
- [pyproject.toml](/bkf/tooling/pyproject.toml) — Declares the installable BKF tooling package, dependencies, and `bkf` command entry point.
- [orient.py](/bkf/tooling/orient.py) — Prints the map chain and validation health for session-start orientation.
- [search.py](/bkf/tooling/search.py) — Maintains the persistent per-bundle SQLite FTS5 search index and falls back to an in-memory index when the cache is unavailable.
- [search_eval.py](/bkf/tooling/search_eval.py) — Evaluates document search rankings against TSV questions and graded JSON relevance judgments.
- [search_agent_bench.py](/bkf/tooling/search_agent_bench.py) — Runs, pools and reports the agent search benchmark with and without `bkf search`; open it to change how agents run or are scored.
- [search_attached.py](/bkf/tooling/search_attached.py) — Loads attached-text search configuration and cuts sidecars into located passages.
- [bkf_launch.py](/bkf/tooling/bkf_launch.py) — Opens an interactive Claude, Codex or Antigravity (`agy`) session in tmux with its worktree and prompt copy.
- [bkf_store.py](/bkf/tooling/bkf_store.py) — The store folder, lock, atomic writes and repository identity; open it when a store write or lock misbehaves.
- [merge_store.py](/bkf/tooling/merge_store.py) — Holds the merge queue of a repository: its schema 2 file, the turn rules, and the recovery of a stale turn or a dormant waiter; changes no git state.
- [merge_git.py](/bkf/tooling/merge_git.py) — Reads the git state the merge queue checks (heads, cleanliness, ancestry, the target branch) and fast-forwards the target on land.
- [bkf_merge.py](/bkf/tooling/bkf_merge.py) — Implements `bkf merge`: the queue commands, their exit statuses, and the status JSON the app reads.
- [merge_flow.py](/bkf/tooling/merge_flow.py) — Runs the bare `bkf merge` flow; open it when that flow stops at the wrong step.
- [bkf_release.py](/bkf/tooling/bkf_release.py) — Open to change what `bkf release` checks, shows or signs before it pushes a release tag.
- [bkf_plan.py](/bkf/tooling/bkf_plan.py) — Implements `bkf plan`: creates, approves, lists, reports and writes plan folders; open it when a plan lands in the wrong folder.
- [bkf_unit.py](/bkf/tooling/bkf_unit.py) — Implements the `bkf unit` driver; the `unit_*` modules hold its gate, receipt, worktree, bridge, prepare, and agent parts.
- [unit_launch.py](/bkf/tooling/unit_launch.py) — Implements `bkf unit launch`: builds the launch prompt, runs `agy` or `codex` with bridge support, and records launch artifacts.
- [unit_agent.py](/bkf/tooling/unit_agent.py) — Open it to add an agent or change one's defaults or commands: `BACKENDS` is the one registry of agents.
- [unit_session.py](/bkf/tooling/unit_session.py) — Open it when an agent is not resumed, or resumed when it should start anew.
- [session_tmux.py](/bkf/tooling/session_tmux.py) — Opens a window in tmux, iTerm2 or Terminal.app, grouped by repository, and names each repository's session; open it when a window lands in the wrong place.
- [session_worktree.py](/bkf/tooling/session_worktree.py) — Creates or reuses the git worktree of a task under the main checkout's `.claude/worktrees` and records it on the task.
- [session_prepare.py](/bkf/tooling/session_prepare.py) — Implements `bkf prepare`; open it when a folder is not prepared, is prepared again, or leaves a notice.
- [prepare_record.py](/bkf/tooling/prepare_record.py) — Keeps the record of a tree's `worktree.inputs` fingerprint and says when `bkf check` prepares it again; open it when a prepared tree is prepared again, or is not.
- [audit.py](/bkf/tooling/audit.py) — Builds the whole-repository report of git changes and bundle health that the `bkf:` prompt prefix returns.
- [read_guard.py](/bkf/tooling/read_guard.py) — Denies the first whole-file read of a large Markdown document with a navigation map and returns the map's section links.
- [log_entry.py](/bkf/tooling/log_entry.py) — Appends user ideas and feedback to the selected bundle's ideas or feedback file.
- [visual_diff.py](/bkf/tooling/visual_diff.py) — Compares two folders of PNG captures for `bkf visual`: pairs them by relative path, classifies each image's pixel changes, and builds the diff images.
- [bkf_visual.py](/bkf/tooling/bkf_visual.py) — Implements `bkf visual`: captures the antes and depois folders from each target's declared command, and writes the report of a target or of two folders.
- [claude_harness.py](/bkf/tooling/claude_harness.py) — Owns what `bkf hand` and `bkfhand` give Claude Code: the system prompt with the skill index, the tool limits and settings, and the environment.
- [visual_notes.py](/bkf/tooling/visual_notes.py) — Reads and validates the `--notas` file of `bkf visual report` (contract version 1) and draws its blocks as HTML and Markdown.
- [visual_report.py](/bkf/tooling/visual_report.py) — Open it to change the HTML report, `resumo.md` or `resultados.json` of a visual comparison.
- [requirements.txt](/bkf/tooling/requirements.txt) — Declares YAML and Markdown parser dependencies for BKF tooling.
