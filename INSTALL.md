# Install

Run core setup from the repository root. Requirements are `uv` and Python 3.12 or later.

## Core install

1. Install the editable command:

   ```sh
   uv tool install --editable ./bkf/tooling -C editable_mode=compat
   ```

   Expected result: `bkf` is installed from this checkout, with its executable under `~/.local/bin`. If `bkf` is not found, run `uv tool update-shell` and reopen the shell. If the checkout moves, reinstall from its new location. The compat mode writes a `.pth` file that points at `bkf/tooling`, so a new module there needs no reinstall. A new dependency in `pyproject.toml` or a new command entry point still needs the same command with `--reinstall`. To move an install made without `-C editable_mode=compat` to this mode, run the same command with `--reinstall`.

BKF keeps its local state (the merge queues, the preparation notices and their lock) in `$XDG_STATE_HOME/bkf`, else `~/.local/state/bkf`. Set `BKF_STATE_DIR` to use another folder. Earlier versions used a `tasks` folder under that path; BKF does not move or delete it.

2. Check whether the skill-link paths already exist before creating them. An existing real folder must be merged or moved first; do not overwrite it. From the repository root, use absolute targets. Choose the path for your agent:

   Claude Code:

   ```sh
   ln -s "$PWD/agent-skills/skills" ~/.claude/skills
   ```

   Codex:

   ```sh
   ln -s "$PWD/agent-skills/skills" ~/.agents/skills
   ```

   Expected result: the skill path points to `agent-skills/skills`.

3. Check the repository from its root:

   ```sh
   bkf validate .
   ```

   Expected result: the check succeeds.

## Optional: bkfhand

Link the [bkfhand](/bkfhand/design.md) launcher from the repository root:

```sh
ln -s "$PWD/bkfhand/bkfhand" ~/.local/bin/bkfhand
```

Expected result: `bkfhand --version` prints the Claude Code version.

## Optional: hooks

4. Preview hook installation:

   ```sh
   bkf hooks install
   ```

   Expected result: a preview reports each hook script and registration as `ok`, `missing`, or `differs`; it makes no changes.

5. Apply the installation when the preview is as intended:

   ```sh
   bkf hooks install --write
   ```

   Expected result: hooks are registered in `~/.claude/settings.json` and `~/.codex/hooks.json` where those tools are present, and hook files are placed under `~/.agent-hooks/`. A `bkf hooks run task` entry that an earlier version left is removed by a full `bkf hooks install --write` (no `--only`) (the preview shows it as `remove`). Installation creates `~/.agent-hooks/rules.md` from BKF's default rules only when the file is missing, and never overwrites it; after that the file is yours to edit. The `--only modes|orient|check|log|rules|guard|audit|tabname|context|comments|merge|pane|place` option limits installation to selected groups, and `--home PATH` targets another home directory.

   What each hook group does is in the [`bkf hooks` reference](bkf/tooling/commands.md#bkf-hooks). Edit `~/.agent-hooks/rules.md` to hold your own standing instructions; the `rules` hook prints it at every session start and cuts a long file, so keep it short. Start a line with `[interactive] ` when it only makes sense in a chat with you (for example, asking you to confirm something): delegated agents that `bkf unit` or `bkf launch --delegated` starts do not see it.

6. Report hook status:

   ```sh
   bkf hooks status
   ```

   Expected result: status and probe results are reported for installed hooks. `status` returns 1 when a hook script or registration is not `ok`. The `rules` file entry reports `missing` only when you have deleted `~/.agent-hooks/rules.md`; that does not change the exit status. After the first install, Codex asks for a one-time review; run `/hooks` in Codex.
