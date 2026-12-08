# Launching an agy or codex implementer

Read this page only when an `agy` or `codex` agent implements.

`bkf unit launch <agy|codex> <brief>... [--dir DIR] [--unit NAME] [--model MODEL] [--effort EFFORT]`, one Bash call with `run_in_background: true`. A wave is one call with every brief of the wave: the agents run in parallel and the call ends when all of them have, so you are woken once per wave and not once per agent, each time with your whole context. It prints `<unit>: exit <code>, launch <folder>` per unit and exits 1 when any agent failed. `--unit` goes only with one brief. It appends the implementation guide; do not add it yourself.

- **Do not wait with a Monitor or by polling.** The background Bash call notifies you when the wave ends; a Monitor on a gate or an agent adds nothing and expires unseen.
- **Defaults:** `agy` uses `gemini-4-hydrogen-medium` with effort `medium`; `codex` uses `gpt-6-luna` with effort `high` (never a Sol model, `gpt-6.2-sol`, unless the user says).
- **Where it works.** Run `bkf unit launch` after `bkf unit begin` (sequential) or `bkf unit worktree` (wave) without changing directories. `--dir` defaults to `<plan>/units` when `<brief>` is in `<plan>/briefs/`, and `--unit` defaults to the brief's file name without extension.
- **Back rounds.** Relaunch with `bkf unit launch`, every unit sent back in one call. When the latest round's verdict is `back` and `problems.md` exists, `launch` appends prior `problems.md` to the prompt automatically.
- **The receipt and bridge.** When the brief has a `## Gate` or the base [`bkf.json`](../../../bkf/tooling/bkf-json.md) declares `bridge`, `launch` starts `.plan-porteiro/ponte` automatically and adds the instructions to run `.plan-porteiro/ponte gate` (writing the receipt in the unit folder) and `.plan-porteiro/ponte pnpm <script> [args...]` (for `bridge.pnpmScripts` outside the sandbox). `launch` reads `bkf.json` from the unit's `base`, so update that list before `begin` or `worktree` and note any additions in the report.
- The agent gets only the brief and its guide: forbid git commands that change state in the brief.

Each run is recorded in an auto-numbered folder `<unit>/launches/<N>/`: `brief.md`, `events.jsonl`, `stderr.log`, `last-message.md`, `diffstat.txt`, `exit` (the agent's exit status, written when it ends), and `porteiro.log` when the bridge runs. No `exit` yet means the agent is still working. A launch whose agent writes nothing for `BKF_AGENT_STALL_TIMEOUT` seconds (default 1200) while no bridge request is running is ended with exit 124 and noted `stalled` in the unit's `status.log`.
