# Launching an agy, codex or claude implementer

Read this page only when an `agy`, `codex` or `claude` agent implements.

Launch the agents with `bkf unit launch`, one background Bash call per wave with every brief of the wave: the agents run in parallel and the call ends when all have, so you are woken once per wave and not once per agent.

- **Do not wait with a Monitor or by polling.** The background call notifies you when the wave ends. An agent that writes nothing for `BKF_AGENT_STALL_TIMEOUT` seconds (default 1200) while no bridge request runs is ended with exit 124 and noted `stalled`; a Monitor on a gate or an agent adds nothing and expires unseen.
- **Defaults:** `agy` uses `gemini-4-hydrogen-medium` with effort `medium`; `codex` uses `gpt-6-luna` with effort `high` (never a Sol model, `gpt-6.2-sol`, unless the user says); `claude` uses `claude-haiku-5-5` with effort `medium`.
- **Where it works.** Launch after `bkf unit begin` (sequential) or `bkf unit worktree` (wave).
- **Back rounds.** Relaunch every unit sent back in one `bkf unit launch` call.
- **The bridge.** `launch` reads `bkf.json` from the unit's `base` ([bkf-json.md](../../../bkf/tooling/bkf-json.md)), so update its bridge list before `begin` or `worktree`, and note any additions in the report.
- The agent gets only the brief and its guide: forbid git commands that change state in the brief.

**Cell.** When the base `bkf.json` declares `cell`, a `codex` or `claude` launch (`claude` only there) runs in a cell: the agent has no bridge and every command of the repository works, the code goes in as a snapshot and comes back as a checked diff applied to the worktree, and the launcher writes the receipt from a fresh cell. The launch folder also holds `cell.patch` (the diff), `refused.txt` (when the patch was refused, nothing applied) and `cell/` (the template and prepare logs). A ready cell is the repository's warm template, one per repository and agent kit, rebuilt when the `cell` section or a `key` file changes, with the tree pushed and `worktree.prepare` run (never `worktree.copy`), so a dependency the agent adds is installed by `worktree.prepare` for the receipt's fresh cell. A prepare failure is an error of the launch, not a red gate.
