# Install

Run core setup from the repository root. Requirements are `uv` and Python 3.12 or later.

## Core install

1. Install the editable command:

   ```sh
   uv tool install --editable ./bkf/tooling -C editable_mode=compat
   ```

   If `bkf` is not found, run `uv tool update-shell` and reopen the shell. If the checkout moves, reinstall from its new location. After a new dependency or command entry point in `pyproject.toml`, run the same command with `--reinstall`.

2. Check whether the skill-link paths already exist before creating them. An existing real folder must be merged or moved first; do not overwrite it. From the repository root, use absolute targets. Choose the path for your agent:

   Claude Code:

   ```sh
   ln -s "$PWD/agent-skills/skills" ~/.claude/skills
   ```

   Codex:

   ```sh
   ln -s "$PWD/agent-skills/skills" ~/.agents/skills
   ```

3. Check the command:

   ```sh
   bkf help
   ```

## Optional: bkfhand

Link the `bkfhand` launcher from the repository root:

```sh
ln -s "$PWD/bkfhand/bkfhand" ~/.local/bin/bkfhand
```

For plain `claude` to reopen a bkfhand session as bkfhand (zsh, with the hooks below):

```sh
echo "source '$PWD/bkfhand/reopen.zsh'" >> ~/.zshrc
```

## Optional: hooks

4. Preview hook installation:

   ```sh
   bkf hooks install
   ```

5. Apply the installation when the preview is as intended:

   ```sh
   bkf hooks install --write
   ```

   `bkf help hooks` says what each hook group is for. Edit `~/.agent-hooks/rules.md` to hold your own standing instructions; the `rules` hook prints it at every session start and cuts a long file, so keep it short. Start a line with `[interactive] ` when it only makes sense in a chat with you (for example, asking you to confirm something): delegated agents that `bkf unit` or `bkf launch --delegated` starts do not see it.

6. Report hook status:

   ```sh
   bkf hooks status
   ```

   After the first install, Codex asks for a one-time review; run `/hooks` in Codex.
