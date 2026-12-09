# Launching an agent

Read this page when a delegated agent implements or reads.

Launch the agents with `bkf unit launch`, one background Bash call per wave with every brief of the wave: the agents run in parallel and the call ends when all have, so you are woken once per wave and not once per agent.

- **Do not wait with a Monitor or by polling.** The background call notifies you when the wave ends. An agent that writes nothing for `BKF_AGENT_STALL_TIMEOUT` seconds (default 1200) while no bridge request runs is ended with exit 124 and noted `stalled`; a Monitor on a gate or an agent adds nothing and expires unseen.
- **Defaults:** `claude` uses Haiku with effort `medium`, started with the BKF system prompt and only Bash and Read; `agy` uses `gemini-4-hydrogen-medium` with effort `medium`; `codex` uses `gpt-6-luna` with effort `high` (never a Sol model, `gpt-6.2-sol`, unless the user says).
- **Where it works.** Launch after `bkf unit begin` (sequential) or `bkf unit worktree` (wave).
- **Back rounds.** Relaunch every unit sent back in one `bkf unit launch` call. Each resumes its previous agent, which keeps its context and receives only the review problems; add `--fresh` when that context is the cause of the problem.
- **The bridge.** `launch` reads `bkf.json` from the unit's `base` ([bkf-json.md](../../../bkf/tooling/bkf-json.md)), so update its bridge list before `begin` or `worktree`, and note any additions in the report.
- The agent gets only the brief and its guide: forbid git commands that change state in the brief.
