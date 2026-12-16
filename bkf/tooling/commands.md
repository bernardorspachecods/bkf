---
bkf: document
description: "Explains why each bkf command exists and the rules it enforces. Usage, options, exit statuses and output are in `bkf help` and the code; the format rules are owned by the specification and profiles."
tags: [bkf, tooling, installation, validation, map-inventory]
---

# The bkf command

## Navigation map

| If you need to... | See |
| --- | --- |
| Install the command or list its subcommands | [Install](#install) and [bkf help](#bkf-help) |
| Check a bundle against the format | [bkf validate](#bkf-validate) |
| Refresh a map's member inventory | [bkf inventory](#bkf-inventory) |
| Move a file or folder and fix every link to it | [bkf mv](#bkf-mv) |
| Fix links after files were moved by hand | [bkf relink](#bkf-relink) |
| Find code comments that must be deleted or replaced by code | [bkf comments](#bkf-comments) |
| Show a visible change as a before and after report | [bkf visual](#bkf-visual) |
| Check or write the skill catalog | [bkf skills](#bkf-skills) |
| Configure attached-text search | [search.yaml](#searchyaml) |
| Record an idea or feedback entry | [bkf log](#bkf-log) |
| Print the format update documents a bundle needs | [bkf updates](#bkf-updates) |
| Migrate bundles written before the current format version | [bkf upgrade](#bkf-upgrade) |
| Orient an agent at session start | [bkf orient](#bkf-orient) |
| Install, check, or understand the hooks | [bkf hooks](#bkf-hooks) |
| Search the documents | [bkf search](#bkf-search) |
| Evaluate search rankings against questions and relevance judgments | [bkf search-eval](#bkf-search-eval) |
| Prepare a folder with what its repository declares | [bkf prepare](#bkf-prepare) |
| Run the tests and checks the current work needs, and only those | [bkf check](#bkf-check) |
| Prove that nothing on disk is worth stealing and that dependencies and workflows are safe | [bkf security](#bkf-security) |
| Open an agent session in tmux with a composed prompt | [bkf launch](#bkf-launch) |
| Create, approve, list or report agentic-work plans, log their decisions, set or drop the rules in force, and write their Resume | [bkf plan](#bkf-plan) |
| Queue a session's branch to land on the target, one at a time | [bkf merge](#bkf-merge) |
| Approve and push the signed release tag of an environment | [bkf release](#bkf-release) |
| Begin, gate, check and record the units of an agentic-work run; a wave integrates them | [bkf unit](#bkf-unit) |
| Start Claude Code with the bkfhand harness | [bkf hand](#bkf-hand) |
| Give one session more context before automatic compaction | [bkf context](#bkf-context) |
| Send a message into another agent session's tmux pane, as if the user typed it | [bkf send](#bkf-send) |
| Delete merged branches and their clean worktrees, after a preview | [bkf prune](#bkf-prune) |

## Install

After adding or renaming a module in `py-modules` in
[`pyproject.toml`](/bkf/tooling/pyproject.toml), reinstall each install so the
command can import it.

## bkf help

Use `bkf help` to find a command for the task at hand.

## bkf validate

Conformance rules are owned by the [specification](/bkf/format/format-specification.md#6-conformance)
and the [frontmatter profiles](/bkf/format/frontmatter-profiles.md). It does not check body quality
or style, linked artifact contents, or remote URLs (URL syntax only).
Keep agent instructions short because harnesses load them into every session.

## bkf updates

Use `bkf updates` when validation reports an older bundle version or to see
what an upgrade needs; read the printed update documents before migrating.

## bkf upgrade

`bkf upgrade` edits files in place. Commit or back up the bundles first, and
run `bkf validate` afterwards.

## bkf inventory

Run `bkf inventory` after adding, removing, or re-describing a tracked document,
to refresh its map; use check mode to verify the inventories.

## bkf mv

Use `bkf mv` to move a tracked file or folder inside a bundle without breaking
its links.

## bkf relink

After files are moved outside `bkf mv`, use `bkf relink` to repair their links.
Unresolved links are never rewritten: ask the user which file is meant and rerun
with `--map`, so a guess does not send a link to the wrong file.
## bkf comments

`bkf comments [PATH ...] [--summary | --fix]` reports every comment in a git
repository's code that is not on the allowed list. With no `PATH` it checks the
whole repository of the current folder; a `PATH` (a file or folder inside that
repository) limits the check.

Files are those `git ls-files --cached --others --exclude-standard` lists, minus
symlinks, minus files that no longer exist on disk, minus the `skip` list. By
extension: `py`; `sh`, `bash`, `zsh`; `js`, `mjs`, `cjs`, `jsx`; `ts`, `mts`,
`cts`; `tsx`; `css`; `dart`; `swift`; `sql`. A file without an extension is read by its
shebang (`sh`, `bash`, `zsh`, `python`, `node`). Any other file is ignored.

Comments are found by tree-sitter with each language's grammar, so a `#` or `//`
inside a string, a URL, a template, a regex or JSX text is not a comment. A
comment in a file with parse errors is still reported. SQL comments inside a
`$$ ... $$` (or `$tag$`) body count. A Python docstring (module, class,
function, also one written as adjacent string literals) is a comment.

Allowed, and nothing else:

1. A shebang on line 1.
2. A license notice in the file's first block, before any code: a copyright
   line, an `SPDX-License-Identifier:` line or a `Licensed under the` line. A
   block is a run of comments with no code and no blank line between them. The
   word "Copyright" in a sentence is not a license.
3. A tool's own directive, in the form the tool reads: ignore, disable and
   enable directives, expected type errors, linter and formatter switches,
   coverage and test-environment pragmas, JSX and bundler pragmas, Swift
   tool-version lines, and Dart ignore, format and language-version lines. A sentence that merely begins with a tool's name is a
   comment. The exact forms are in the code.
4. A link: the whole comment is one URL, or `RFC <number>` with an optional
   section.
5. `ext:` followed by text: behavior forced by something outside the repository.
   Each comment line carries its own `ext:`; a multi-line block comment is not
   allowed by it.
6. A module docstring, when the file reads `__doc__` in code.
7. A PEP 723 `# /// script` block, up to its closing `# ///`.

Settings: the optional `comments` object of the repository's [`bkf.json`](/bkf/tooling/bkf-json.md)
(read from the working tree) has one key, `skip`: a list of git glob pathspecs
such as `supabase/migrations/**`. Git applies them as exclusions. Another key, a
wrong type, or a file that is not valid JSON is an error (exit `2`).

Output: one line per comment, `path:line: <first line of the comment, at most 80
characters>`, sorted by path and line; then `N comments in M files`; then, when
there are findings, the fix line. `--summary` prints the count per folder,
largest first, instead of the comments. Exit `0` with no findings, `1` with
findings, `2` for an error (not a repository, bad settings, a `PATH` outside the
repository or missing, a missing parser package), reported on standard error.
A missing parser package says to reinstall bkf; the other commands still run.

**Merge driver.** `bkf comments --merge-driver BASE OURS THEIRS PATH MARKER_SIZE`
is for git, while a repository is being cleaned: it deletes the comments of the
three versions of a file and then merges them with `git merge-file`, so a branch
started before the cleaning does not conflict with it. When the language of `PATH`
is unknown, or one of the three cannot be proven the same program, the three are
merged as they are. It reads no `skip`: during a merge the working tree may hold
the old settings, so the attributes choose the files. Set it up in the
repository's `.git`, shared by its worktrees, and remove it when the last old
branch has landed:

```sh
git config merge.bkf-comments.driver 'bkf comments --merge-driver %O %A %B %P %L'
printf '%s\n' '*.ts merge=bkf-comments' '<skipped glob> merge=text' >> "$(git rev-parse --git-common-dir)/info/attributes"
```

A later line wins, so the skipped globs come last. Files that only the branch
changed keep their comments: run `bkf comments --fix` after the merge.

**Enforcement.** `bkf comments --enforce on|off|status` turns on or off the
check that [`bkf merge verify`](#bkf-merge), the [`comments` hook group](#bkf-hooks) and the `Stop` hook of the [`check` group](#bkf-hooks)
run, or shows it. The switch is the file `comments-enforced` in
`~/.agent-hooks/` of the home folder, read at each call. `on` creates the
folder and the file, `off` removes the file, and each may run twice. Each of the
three prints one line, `enforcement: on` or `enforcement: off`, and exits `0`.
The switch is off until `on` runs; while it is off, `verify` and the hook behave
as if there were no check, also when the parser packages are missing. It needs
no repository and no parser package, except `on`: when the parser packages
cannot be imported, `on` exits `2`, leaves the switch unchanged and says to
reinstall bkf. `--enforce` with a `PATH` or `--summary` is an error (exit `2`).

**Fix.** `bkf comments --fix [PATH ...]` deletes the comments that the same scan
reports, with the same files, `PATH`s and allowed list, and changes nothing
else. `--summary` and `--enforce` with it are an error (exit `2`). Each comment
goes by its place on the line:

- alone on its line or lines: those lines go; no blank line is left in a run of
  two or more, and none at the start of the file;
- after code: the comment and the spaces before it go, and the line ending stays;
- between two pieces of code on one line: one space replaces it, or one line
  break when a block comment spans lines in JavaScript, TypeScript, TSX or Swift
  (there a comment with a line break separates statements); in CSS, when neither
  side has white space (`.a/**/.b`, `1px/**/2px`, `url(/*x*/)`), the file is not
  fixed, because removing the comment changes the meaning;
- a JSX `{/* ... */}` holding only comments goes whole, but only when no text
  beside it would change the rendered text (text with no line break counts);
  otherwise the file is not fixed;
- a Python docstring that is the only statement of its body becomes `pass`; one
  followed by code on its line loses the `;` too.

Before a file is written, the fix proves it: no finding is left; the code has the
same leaves in the same order (for Python, the same AST with docstrings and the
added `pass` removed; for TSX, apart from the removed containers); and its parse
errors are the same, the ERROR and MISSING nodes in the same order with the same
type and text, without comments and white space. A file that already has parse
errors is fixed under that rule, and a comment inside an ERROR node is never
removed. A failed proof, a shell `if` or loop body left empty, or a JSX text that
would change is left untouched and reported. Bytes outside the removed
comments are kept (CRLF, BOM, a missing final line break, the file mode). A
changed file is replaced whole, and a file with nothing to remove is not written;
a second run changes nothing.

Output: `fixed N comments in M files`; then one line per file left as it was,
`path: not fixed: <why>`; then one line per JavaScript, TypeScript or TSX block
that the fix emptied, `path:line: empty block` (the linter may refuse it; the fix
does not fill it). Exit `0` when the fix leaves nothing, `1` when a file was not
fixed, `2` for an error, before any write.

The module `comments_fix` exposes `strip_source(source, language, parsers)`, which
returns the new bytes with the number of comments removed and the empty blocks,
or raises `Unfixable` with the reason; it reads no file.

The module exposes `find_comments(root, paths)`, which returns the findings and
raises `CommentsError` instead of printing or exiting.

## bkf check

`bkf check` runs the tests and checks the current work needs, so an agent does
not choose them. The repository declares its steps in the `check` section of
[`bkf.json`](/bkf/tooling/bkf-json.md); the command decides which of them run,
runs them at the same time and prints only what failed. To those it adds, in
every repository, the [security](#bkf-security) steps: `bkf-secrets`, which runs
every time because it reads files git ignores, and at a commit looks at what is
staged, and `bkf-dependencies`, which is slow. A repository's own step cannot take a name that starts with `bkf-`.

```sh
bkf check [STEP ...] [--fast] [--commit | --all] [--list] [--times]
```

| When | Command |
| --- | --- |
| In the middle of the work | `bkf check --fast`, which leaves the slow steps out |
| When the work is finished | `bkf check` |
| At a commit | `bkf check --commit`, called by the repository's pre-commit hook: only the steps marked `commit` |
| Before a land | nothing: [`bkf merge verify`](#bkf-merge) runs it |
| In CI and before a release | `bkf check --all`: every step, whatever changed or passed |

One test file run by hand while you write it needs no `bkf check`.

**With `--fast`.** Each step receives `BKF_CHANGED`, the path of a file that lists the changed paths, one per line, from the repository root. How a step uses it, if at all, is the repository's choice. A pass with it does not count for the full run; a full pass does count for a later `--fast`.

**What runs.** A step does not run when the content of its inputs is the same as
in the target branch (at the merge base or at its tip), or when it already passed
on that content in the last 24 hours, in any worktree of the repository, with the
same undeclared files. The
content is what is on disk, committed or not, without the files git ignores. On
the target branch itself the comparison is with `origin/<target>`, so commits made
there directly are not taken as good. A changed step, or a changed output of a
`tools` command, voids what passed before.

**What it cannot know.** A step that reads a file it does not declare can be
skipped when that file changes. When a changed file belongs to no step and no
`ignore` entry, every step runs and the file is named; when it belongs to another
step, nothing can tell, and the `--all` run in CI is what catches it, except for a
step CI skips because its `requires` program is not there.

**The section.**

```json
"check": {
  "version": 1,
  "tools": ["flutter --version"],
  "ignore": ["*.md", "docs"],
  "steps": {
    "app": {"run": "cd app && flutter test", "inputs": ["app", "packages"]},
    "backend": {"run": "scripts/backend-tests.sh", "inputs": ["backend"], "slow": true}
  }
}
```

- `steps.<name>.run`: the command, run with `bash -c` from the repository root.
- `steps.<name>.inputs`: the files and folders the step reads, from the repository
  root, tests and scripts included; `*` is allowed, exclusions are not. One that holds no file is an error. `"."` is the whole repository, and
  does not count as declaring a file.
- `slow`, `commit`: `true` to leave the step out of `--fast`, or to run it at a commit.
- `requires`: a program the step needs; without it the step is reported as
  `SKIPPED` and does not count as passed, and `bkf merge verify` refuses.
- `timeout`: seconds before the step fails (default 1800).
- `tools`: commands whose output identifies the tool versions.
- `ignore`: files and folders that no step reads, written the same way.

The steps run at the same time, so two steps must not write the same files. At
most half the machine's cores and never more than 6 steps run at once, counted
across all sessions. A pass does not count when a file the step reads changed while
it ran. A repository with submodules is refused: a change inside one is not seen. A failure forgets an earlier pass on the same content. The memory, the logs of the last day and the times that `--times` shows are in
the `check` folder of the [state folder](/INSTALL.md); deleting it only makes steps run
again.

**Preparation.** When the tree's `worktree` section declares `inputs` and the tree has a record from its last
[bkf prepare](#bkf-prepare), `bkf check` first runs the `worktree.prepare` commands again if an input changed or the
last preparation did not finish. It names the changed files, and before any step it refuses (exit `2`) when they fail,
with the log, until a `bkf prepare` or `bkf check` passes. `--list` only says that it would run them. A tree with no
record is never prepared by `bkf check`, whatever its inputs.

Exit status: `0` when nothing failed, `1` when a step failed or files changed while
it ran, `2` when the section is wrong or the preparation failed.

## bkf security

`bkf security` proves what makes a repository safe to hand to an agent: that
nothing in its folder is worth stealing, so reading a file costs nothing, rather
than forbidding the reading. It also proves that dependencies and workflows
cannot bring in code nobody chose. Every repository gets it, through `bkf check`
and so through `bkf merge verify`, without declaring anything.

```sh
bkf security [secrets] [dependencies] [ci] [--all] [--target BRANCH] [--staged] [--json]
```

- `secrets`: every env file in the folder, those git ignores included and shell
  ones such as `.envrc` and `.env.sh`, holds only values that prove they are
  worthless: empty, booleans and small numbers, plain words under a name that is
  not a credential's, references to the vault or to other variables, loopback
  addresses, a bare origin, a value already committed on the target branch in a
  file other than an env file that is not a template, or a variable the section
  declares. Only a template git tracks counts as one. Key material and logins to
  another machine fail under any declaration, and so does a line that cannot be
  read. Env files and the files git does not track pass whole through gitleaks,
  and so do the commits of the branch and what its merges bring; a private key is
  looked for in any of those files up to 1 MB, build folders included, and the
  output names the larger ones it did not read. A file is read again only when its
  size or modification time changes. Values are never printed, and a name that is
  not a plain variable name is shown as its line number.
- `dependencies`: every manifest with dependencies has its lockfile, each package
  manager waits seven days before it takes a new release, no version floats, no
  command it runs downloads a tool without its version, no locked package is known to be
  malicious, and none has a known vulnerability of severity 7 or more that a newer
  version fixes, or of 9 or more that nothing fixes.
- `ci`: the GitHub workflows, checked by zizmor.

Without `--all` it fails only on what the branch brings and on what is on disk;
what the target branch already had is counted, so turning the check on stops no
repository. When it cannot tell the target branch, everything counts as brought by
the branch, and it says to pass `--target`. CI and releases run `--all`. The vulnerability list is downloaded
once a day into the [state folder](/INSTALL.md), so the names of the packages
never leave the machine; when it cannot be updated, the last one is used for up to
seven days, with a note that `bkf check` also shows. The
programs it runs are pinned by version and checksum in
[security_tools.py](/bkf/tooling/security_tools.py) and installed there on first
use; changing a version there changes it for every repository. They run with bkf's
own settings, not the repository's: the only ways to accept a finding are
`security.accepted` and, for gitleaks, `.gitleaksignore`.

What it cannot see: a credential declared `public` that does not have the shape
of a known credential, files outside the repository folder, vulnerabilities of
the packages in a `deno.lock`, which osv-scanner cannot read, and `npx` without
`-y`, `bunx` and `npm exec`, which run a local tool as often as they download
one. The unpinned-run check searches text in every file except `*.md` and
lockfiles, without deciding whether it runs. It cannot see a command built by
concatenation or whose runner or package is in a variable. A mention that does
not run is still a finding and can be accepted in `security.accepted`.

The section, all of it optional:

```json
"security": {
  "version": 1,
  "local": ["JOBS_SECRET"],
  "public": ["SUPABASE_URL"],
  "accepted": [{"rule": "floating-version", "path": "package.json", "subject": "own-tool", "reason": "..."}]
}
```

- `local`: variables whose value works only against the local services; any value
  passes unless it points at another machine.
- `public`: variables whose value anyone may see; a value with the shape of a
  credential still fails.
- `accepted`: findings that do not apply, each with the rule, path and reason the
  output names; `subject` limits it to one finding of that rule in that file.

Exit status: `0` when nothing fails, `1` when something does, `2` when the section
is wrong or a program it needs cannot be installed.

## bkf visual

`bkf visual` lets an agent show a visible change as before and after images,
including a report that a person can inspect. Capture `antes` from the base and
`depois` when the change is done, then report them, following the code-work procedure.
The repository declares how its screens are captured. A breaking change to
existing declarations raises the declaration version, so an older command
refuses them instead of misreading them.

There is no anti-aliasing exclusion because captures from the same renderer
rarely differ on glyph edges.

## bkf skills

`bkf skills` keeps the skill catalog and injected module text current. After changing a skill or a module it injects, run `bkf skills --write`,
following the skill-authoring procedure.

A user-invoked skill sets both invocation markers. Skills in
`AGENT_INVOKED_SKILLS` are exempt because a hook or another skill tells an agent
to follow them; they keep the Codex marker alone.

## bkf log

`bkf log idea|feedback TEXT [--cwd PATH] [--context TEXT]` inserts one entry
at the top of the selected `ideas.md` or `feedback.md`, below its
introduction. `--cwd` defaults to the
process directory. `--context` is optional and holds the agent's last message;
the full message is quoted as an excerpt up to 5,000 characters. Longer messages
keep the end, starting at a whitespace boundary, with a first quote line such as
`> [message truncated: 123 earlier characters omitted]` reporting the exact
number omitted.

The target is the nearest `ideas.md` or `feedback.md` above the working directory,
in the bundle root or in a folder with a `MAP.md`, searching no higher than the
bundle root or the git root. If none exists above, the only matching file in a folder below it
is used. With no target file or several matches, nothing is written and the
command explains why.

An entry includes the date, a heading, the user's working folder, and the
original text when the heading is shortened or spans multiple lines. Inside a
git repository, the working folder is shown as the repository folder followed
by `/` and the relative path (or just the repository folder at its root);
outside git it is the absolute path, with the home directory shortened to `~`.

```md
## 2026-10-13: Add a quick search

Raised by the user, working in my-repo/bkf/tooling.
```

Exit `0` means the entry was written. Exit `1` reports a write or target
selection failure or invalid command arguments.

## bkf orient

`bkf orient [--cwd PATH] [--debug]` prints a short orientation
block for the selected directory. `--cwd` defaults to the process working
directory. The output starts with `orientation (from PATH)`, followed by the
map chain from the bundle root through
the nearest map at or above the directory. Each map path is followed by its
member inventory rows. Before the maps, one line holds the rule on what the repository's documents
hold, from [document_rule.txt](/bkf/tooling/document_rule.txt): it is here, and not in each repository's
`AGENTS.md` or only in the `repo-maintenance` skill, because most sessions that write documents never open the
skill, and a copy per repository is changed one repository at a time. The size cap never trims it.
Where `bkf.json` has a [`check` section](#bkf-check), the next line says when to run `bkf check`, from
[check_rule.txt](/bkf/tooling/check_rule.txt); a delegated agent (`BKF_DELEGATED`) does not get it, because its unit has a gate of its own. A last line points to `bkf search`, because agents that
are not told it exists do not use it, and with it they find the same documents
at lower cost (measured with `search_agent_bench.py` on two repositories). Output is capped at 6,000 characters; omitted rows are
reported with a `read <map-path>` marker. It does not run validation: the `check`
and `warnings` hooks report findings for the files the session changes (see
[bkf hooks](#bkf-hooks)).

When the directory is in a linked git worktree, the output also holds one
`worktree:` line that names the worktree top level, its branch (or detached
commit), and the main checkout, and tells the agent to work and commit in that
worktree rather than create another. It comes right after the `orientation`
line, and the bundle maps follow. The line is never trimmed by the size cap.
Outside a bundle, a linked worktree prints only its line (no maps and no
search hint).

A session that is not delegated (`BKF_DELEGATED` unset) gets one landing line in
every git repository, main checkout included, from
[landing_rule.txt](/bkf/tooling/landing_rule.txt), after the `worktree:` line
when there is one. It says how the branch lands: commit, then `bkf merge`, which
merges the target into the branch rather than rebasing it. It is there because
agents not told that bkf lands the work use git directly, and a session that
asks to commit and merge then rebases. The size cap never trims it. Subagents do
not get it: their `SubagentStart` output is the rule on documents only.

A folder outside git, and a failing or missing git, print no line and no error.
Outside a bundle, the command prints only the lines that apply, or nothing. An
unexpected failure prints a JSON `systemMessage`
for the user and returns success; `--debug` prints the failure to stderr and
returns 1.

Claude Code can inject the plain stdout from a `SessionStart` command hook as
context. The hook runs on every session source, so orientation survives
`/clear`. Add a hook like this to `.claude/settings.json`:

```json
{
  "hooks": {
    "SessionStart": [
      {
        "hooks": [
          { "type": "command", "command": "bkf orient" }
        ]
      }
    ]
  }
}
```

Codex also adds plain stdout from a `SessionStart` hook as developer context.
Its `additionalContext` field is capped at about 2,500 tokens by default; see
the [Codex hooks documentation](https://learn.chatgpt.com/docs/hooks).

## bkf hooks

`bkf hooks install [--write] [--only modes|orient|check|log|rules|guard|audit|tabname|context|comments|merge|pane] [--context-warn PCT] [--context-compact PCT] [--context-window TOKENS] [--home PATH]` and
`bkf hooks status [--only modes|orient|check|log|rules|guard|audit|tabname|context|comments|merge|pane] [--home PATH]`
manage twelve hook groups. Registration targets Claude Code
(`~/.claude/settings.json`), Codex (`~/.codex/hooks.json`), and Antigravity
(`~/.gemini/config/hooks.json`, under the `"bkf"` named hook). A tool whose folder is missing is skipped.

- **modes** registers `UserPromptSubmit` and `PreToolUse` hooks (and `PreInvocation` and `PreToolUse` on Antigravity) that run a copy
  of `agent_modes.py` placed at `~/.agent-hooks/mode.py`. A prompt starting with
  `w:` tells the agent to implement right away. A prompt starting with `t:` puts
  the agent in talk mode: it is told to discuss only, and the hook denies
  `Edit`, `Write`, `NotebookEdit`, `apply_patch`, and any `Bash` command it
  cannot show to be read-only. `psql` counts as read-only only when every `-c`
  is a single `SELECT`, `SHOW`, `TABLE`, `VALUES`, `EXPLAIN` (without `ANALYZE`) or a
  `\d`-style meta-command, with no `INTO`, `;`-chained statement, file option or
  stdin. The Bash guard recognizes separators and
  redirects outside quotes and checks command substitutions recursively. A
  prompt without a prefix is free and clears the mode. The mode is kept per
  session in `~/.agent-hooks/state/`. In every mode, including no mode, the hook
  also denies a `Bash` command that runs `git stash` other than `git stash list`
  or `git stash show`, because the checkout is shared and a stash moves other
  agents' uncommitted changes. The user can still run it with `!`. The same
  hook denies, in every mode, `git rebase` except `git rebase --abort` and
  `git rebase --quit` (so an agent can leave a rebase in progress), and `git pull`
  with `--rebase` (any value but `false`) or `-r`: the work lands with `bkf merge`
  instead. The user can still run them with `!`.
- **orient** registers a `SessionStart` hook that runs `bkf orient`, described
  above, using the absolute path of the installed `bkf` command (or `bkf hooks run orient` on Antigravity).
  For Claude Code and Codex it also registers `SubagentStart`, because a subagent gets no `SessionStart`
  output: inside a bundle, it receives only the rule on documents.
- **rules** registers a `SessionStart` hook that prints
  `~/.agent-hooks/rules.md` at every session start. Output is capped at 4,000
  characters and cut at a line boundary; a longer file ends with
  `... rules.md truncated`. A line that starts with `[interactive] ` is for a
  chat with the user: it is printed without the prefix, and left out when the
  environment variable `BKF_DELEGATED` is set, which `bkf unit` ([unit_agent.py](/bkf/tooling/unit_agent.py), [unit_launch.py](/bkf/tooling/unit_launch.py)) and `bkf launch --delegated` set for every
  delegated agent. The hook never fails a session and `bkf hooks install --write`
  copies `default_rules.txt` to that path only when it does not exist, and never
  overwrites or edits an existing file. On Antigravity, `SessionStart` outputs
  `injectSteps` `systemMessage` JSON (or `{}` when missing or empty).
- **pane** registers, for Claude Code, `SessionStart`, `UserPromptSubmit`, `PostToolUse`, `Stop`, `Notification` and `SessionEnd` hooks, and for Antigravity `SessionStart`, `PreInvocation`, `PostToolUse` `*` and `Stop` hooks, all running `bkf hooks run pane`. It records, per tmux pane, that an agent session with the BKF hooks runs there, its process id, and whether a dialog is open; `bkf send` reads this record to refuse unsafe targets. Antigravity reports no dialogs. It does nothing outside a tmux pane, and Codex gets no `pane` hook. [pane_state.py](/bkf/tooling/pane_state.py) owns the record.
- **merge** registers, for Claude Code and Codex, a `UserPromptSubmit`, a `Stop`
  and a `PostToolUse` hook (and `PreInvocation`, `Stop`, and `PostToolUse` `*` on Antigravity), all running `bkf hooks run merge`. It renews the
  merge lease of the queue entry that holds the merge turn when that entry's
  recorded window is the window the event comes from (see [bkf merge](#bkf-merge)).
  It renews for every session, interactive or not, and never prints anything. It
  does nothing outside
  a tmux pane, and any error is swallowed.

- **check** registers a `SessionStart` hook that records a git snapshot,
  a `PostToolUse` hook that records files written by editing tool calls
  (`Edit`, `Write`, `NotebookEdit`, `MultiEdit`, `apply_patch`; on Antigravity,
  `edit_file`, `write_file`, `write_to_file`, `replace_file_content`, `multi_replace_file_content`), and a `Stop`
  hook that validates the bundles they identify. The hooks run `bkf hooks run
  snapshot`, `bkf hooks run record`, and `bkf hooks run stop`; each reads the
  hook's JSON from stdin and is not meant to be run by hand. The snapshot keeps
  the repository's `HEAD` and hashes for its dirty paths at session start. At
  `Stop`, the recorder paths are combined with paths that became dirty, changed,
  were cleaned, or were committed since the snapshot. Each path is mapped to the bundle
  root above it, and that bundle is checked with `bkf validate` and `bkf
  inventory --check`. A failing check blocks the stop and gives the agent the
  output, including the `bkf inventory --write` fix for a stale inventory; a
  warning or an incomplete validation does not block. While [`bkf comments
  --enforce`](#bkf-comments) is on, the same stop also runs `bkf comments` on the
  files it names (the recorded and changed paths inside its repository, so a
  file written with Bash is checked too, and a session that changed only code in
  a repository without a bundle is checked); the comments found join the block
  after the bundle problems, with at most 10 per file and 20 in all, their total
  and the fix line. A comments check that cannot run (a bad [`bkf.json`](/bkf/tooling/bkf-json.md), a
  missing parser package) is one more line of the block and does not hide the
  bundle check. With the switch off, the stop checks no comments. When the check does not
  block, the warnings that name a file changed in the session are saved for the
  session; `bkf hooks run warnings`, a `UserPromptSubmit` hook of this group,
  gives them to the agent once as context with the next prompt (via `PreInvocation` on Antigravity), and shows the
  same warnings to the user as a `systemMessage` (without the map guidance). The check ignores
  recorded paths that belong to another worktree than the session's working directory. The hook blocks at most
  once per session so an error the agent cannot fix cannot trap it, and a
  passing or abandoned check clears the record and refreshes the snapshot. The
  recorder remains a fallback when git comparison is unavailable. A snapshot
  requires a git repository; more than 2000 dirty paths skips it. Two sessions
  in the same repository at the same moment are not told apart by the git
  snapshot. Records are kept per session in `~/.agent-hooks/state/` and pruned
  after 14 days.
  When that check does not block, the same `Stop` hook reads the session's transcript for
  background commands still running without a time limit of their own (the rule of the
  `guard` group above), which catches a foreground command that Claude Code moved to the
  background when its Bash `timeout` ran out, or one the user backgrounded. It blocks once
  per such command, naming it, and asks the agent to check it is advancing or to rerun it
  under `timeout <seconds>`; a command whose exit was notified no longer counts (not on
  Antigravity). [background_limit.py](/bkf/tooling/background_limit.py) owns the check.
- **log** registers a `UserPromptSubmit` hook (or `PreInvocation` on Antigravity) and a `Stop` hook. New entries go
  at the top of the file, below its introduction. A prompt
  starting with `i:` is logged as an idea, and one starting with `f:` as
  feedback; neither reaches the model. The `i-:` and `f-:` forms log the
  same way without the agent-message excerpt, for entries unrelated to the
  last answer. Pasted-text wrapper tags (`<pasted_content …>`) are removed
  from the logged text. The excerpt uses the full agent message through 5,000 characters;
  longer messages keep the end at a whitespace boundary and begin with a quoted
  `[message truncated: N earlier characters omitted]` line. The working-folder
  text includes the git repository's folder name and the relative path (or only
  the repository name at its root); outside git it uses an absolute path with
  the home directory shortened to `~`. The excerpt comes from the agent's last
  message saved by the `Stop` hook; Claude Code's transcript is the fallback.
  Nothing is written when no single target file can be found. Every hook
  failure is reported to the user through `systemMessage` and does not block
  the session; a failed `i:` or `f:` entry still stops the prompt so the entry
  is not lost.
- **guard** registers a `PreToolUse` hook for `Read` and `Bash` (or `read_file`, `view_file` and `run_command` on Antigravity). On the first
  whole-file read or single-file `cat` of a Markdown file with a `## Navigation
  map` whose body (after the frontmatter) exceeds 350 lines or 2,000 words, the
  same size test and the same `## Navigation map` table that `bkf validate`
  checks, it denies the read and returns the map's
  section links with line ranges, showing a row's label and heading as one when
  the label only repeats the heading. A second whole-file read of that resolved
  path is allowed in the same session. Partial `Read` calls and other shell
  commands are allowed. Refusals are stored per session in
  `~/.agent-hooks/state/` and pruned after 14 days.
  The same hook also denies a `Bash` call that starts a long-run launcher in the
  foreground: `bkf unit launch` or `codex exec`, whether
  called by path, behind `cd`, an environment assignment, `bash`, `env` or `nohup`. It is
  allowed only when the tool input has `run_in_background: true`; a launcher backgrounded by
  hand is denied even then, because the session cannot show its state: `nohup`, a
  trailing `&`, a subshell or `bash -c` ending in `&`, a `for`/`while` loop, `xargs`
  or `parallel`, and a call that starts more than one launcher: a wave is one
  `bkf unit launch` with every brief, never one call per brief.
  Compound openers (`do`, `then`, `{`, `(`) are looked through, and `bash -c`/`eval`
  strings are judged as if written out. Commands that only mention a name (`grep`, `cat`, `echo`)
  and a launcher asked for its help (`-h`, `--help`) are allowed. A second `bkf unit launch`
  in the same session within 3 seconds of the previous one is also denied when both have the same
  agent, model and effort, because that is a wave split into several calls of one response; the first
  call is not stopped. A call with another agent, model or effort within the window is allowed.
  [launch_guard.py](/bkf/tooling/launch_guard.py) owns the check.
  The same hook asks the user (`permissionDecision: ask`) before a `git` command that
  discards work: `branch -D` (or `-d -f`), `worktree remove --force`, `clean`, `reset --hard`
  and a forced `push`. Approving is the user's request to discard; `branch -d` and
  `worktree remove` without force pass, because git refuses what is not merged or is dirty.
  [git_guard.py](/bkf/tooling/git_guard.py) owns the check.
  The same hook denies a delegated agent's `bkf merge` call that changes the queue: `enter`,
  `wait`, `verify`, `land`, `fail` and `leave`, in any shell form the check reads (a
  `bash -c` string, a command after `cd x &&`, a full path). An agent that `bkf unit launch`
  started has `BKF_DELEGATED=1`; the main agent does not (on Antigravity, a subagent is
  identified by `rootConversationId` differing from `conversationId`, or by `BKF_DELEGATED=1`);
  `bkf merge status` stays allowed. The denial says the main agent merges. [merge_guard.py](/bkf/tooling/merge_guard.py) owns
  the check.
  The same hook denies a `Bash` call with `run_in_background: true`, from any agent, whose command has no time
  limit of its own: no `timeout` (or `gtimeout`) followed by a duration, and no `bkf unit`, whose commands bound
  themselves. Claude Code's Bash `timeout` does not stop such a command and only its exit wakes the agent, so a
  hang left the session idle until the user returned. The denial says to put `timeout <seconds>` before the long
  part (not on Antigravity). The same hook denies, from any agent and with or without `run_in_background` (on
  Antigravity a `run_command`), a command that backgrounds a part by hand with `&` and does not end with `wait` in
  the same call, such as `(gate; echo $? > done) &` followed by a loop that polls `done`: the job is invisible to
  the session, nothing wakes the agent when it ends, and it outlives the call. A `&` inside quotes, a heredoc body, a
  redirection (`2>&1`, `&>`) or a `${...}` expansion is not backgrounding. The denial says to run the long part
  with `run_in_background: true` (on Antigravity, `WaitMsBeforeAsync`) under `timeout <seconds>`.
  [background_limit.py](/bkf/tooling/background_limit.py) owns the rule.
- **audit** registers a `UserPromptSubmit` hook (or `PreInvocation` on Antigravity), `bkf hooks run audit`, with a
  60-second timeout. A prompt starting with `bkf:` (any case) triggers an audit
  of the git repository that contains the working directory; any other prompt
  is left alone. Unlike `log`, the prompt still reaches the agent. The audit
  lists the git changes as staged, modified, deleted, and untracked, grouped by
  the deepest bundle that holds each path, and for every bundle runs the
  validator and `inventory --check`. The agent receives a summary of at most
  3,000 characters: counts, the first 15 untracked paths, and the first five
  errors of each bundle. The full report is written to
  `~/.agent-hooks/reports/bkf-audit-<timestamp>.md`, and the 20 newest reports
  are kept. The audit changes nothing in the repository. Outside a git
  repository it says so and stops.
- **tabname** registers `bkf hooks run tabname` on `SessionStart`,
  `UserPromptSubmit` and `Stop` (for Claude Code and Codex; excluded on Antigravity). Inside tmux it renames the session's tmux
  window (the tab under iTerm2's `tmux -CC`) to the session's name: the last
  `/rename` title, else the generated title, read from the session transcript
  and cut at 80 characters. The session is the source: renaming the tab by hand
  does not rename the session, and the next event renames the tab again. It
  does nothing outside tmux or while the session has no title yet.
  On the first prompt of an interactive session whose name is still the one
  Claude Code derived (`bkf-1a`), it also names the session `<repo><N>` (`bkf1`,
  `bkf2`): the repository's folder name (the main checkout's, from a worktree)
  and the lowest number no other live session holds, so sessions message each
  other by a short name. It sets the name through the hook's `sessionTitle` and
  renames the tmux window at once. A name chosen with `/rename` or `--name`, or
  already of that form, is kept; a number is free again when its session ends.
  [session_number.py](/bkf/tooling/session_number.py) owns the choice.
- **context** registers Claude Code `PostToolUse`, `UserPromptSubmit`,
  `SessionStart` and `PreCompact` hooks (and Antigravity `PreInvocation`). At the configured warning
  percentage it warns once per compaction cycle, in one message that holds the whole rule: write the
  continuation note in `~/.agent-hooks/continue/` once, in a few lines (what is done, what is in progress,
  the next step, pointing to documents instead of copying them), and for a plan coordinator update the plan
  with `bkf plan decide` and `bkf plan resume` and write only to resume with `bkf plan status <name>`. It
  names no skill: a second warning made agents rewrite the note, and sending them to read a skill made them
  reread it each cycle. After compaction, the next session start resumes from that note and moves it to
  the `continue/used/` archive. If the note is missing after a warning, it
  sends a `systemMessage`. A prompt that starts with `/mission` marks the
  session, and every compaction after it also reminds the agent to keep
  following the `mission` skill. [bkf context hold](#bkf-context) moves one session's warning and
  compaction later: the `PreCompact` hook blocks automatic compaction while that session is below its
  new limit; manual `/compact` is never blocked, and compaction clears the hold. `--context-warn PCT`,
  `--context-compact PCT` and `--context-window TOKENS` set the warning and
  compaction percentages and the context window; defaults are 45, 55 and
  1000000 (the 1M window of Opus and Sonnet). Percentages must be 1–99, warn must be below compact, and the window
  must be at least 1000. These values are merged into
  `~/.agent-hooks/context.json`. The group sets `autoCompactEnabled: true`,
  `env.CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` and
  `env.CLAUDE_CODE_AUTO_COMPACT_WINDOW` in `~/.claude/settings.json`, and adds
  `Write(~/.agent-hooks/continue/**)` and `Edit(~/.agent-hooks/continue/**)`
  to `permissions.allow`. On Antigravity, automatic compaction uses the
  `AGY_CLI_AUTO_COMPACT_OVERRIDE` environment variable (`<compact_percent>%`):
  `bkf launch agy` sets it automatically from `~/.agent-hooks/context.json`, and
  manual `agy` sessions read it from the shell environment. Claude Code applies the percentage to the window
  minus the space it reserves for output, so compaction fires somewhat earlier
  than `compact_percent` of `window_tokens` (about 539k rather than 550k with
  the defaults). The window must match the sessions' real context window: the
  hook measures against it and Claude Code compacts against it, so a smaller
  value makes every larger session look full.

- **comments** registers a `PostToolUse` hook for the editing tools (`Edit`,
  `Write`, `NotebookEdit`, `MultiEdit` and `apply_patch`; on Antigravity,
  `edit_file`, `write_file`, `write_to_file`, `replace_file_content`, and
  `multi_replace_file_content`), for Claude Code, Codex, and Antigravity, that runs `bkf hooks run comments`. It does nothing while the check is
  off (see [`bkf comments --enforce`](#bkf-comments)); the hook then prints
  nothing and does not run git or the parser. While it is on, the hook checks
  the files the call edited, each in the git repository that holds it, and
  answers with a `decision` of `block` when one has a comment that is not
  allowed: the edit stands, and the agent is told. The reason names each repository-relative file with its total,
  at most 10 of its comments, and the fix line, and says the repository does not
  land while a comment remains. A file in no
  repository, one that git ignores, a file skipped by [`bkf.json`](/bkf/tooling/bkf-json.md), a
  deleted or symlinked file and a file that is not code are passed over. An
  error never fails the host: the hook reports it as a hook failure.

`install` previews by default and prints one line per script and registration
as `ok`, `missing`, or `differs`; `--write` applies it. Other settings and
hooks in the files are kept, an entry that is already current is left alone,
and an unreadable file stops the command before anything is written. An entry
whose command a group in scope owns, on an event that group no longer registers
for that file, is shown as `remove` and deleted by `--write`: with `--only`, only
that group's entries are considered. A full install also removes the
`bkf hooks run task` entries of earlier versions. Other tools' entries are kept,
and a second run changes nothing. After
`install --write`, each registered command is run with harmless probe input;
any failed probe is printed as `broken` and makes the command return 1. `status`
runs the same probes for existing entries. A probe checks the installed command
itself, so a stale copy that cannot answer is reported as `broken` with a
reason. `--only` limits the registrations that are installed or probed. The
script is copied rather than linked so the hooks survive a moved checkout;
`status` reports `differs` when the installed copy or a command no longer
matches this checkout, and returns 1 unless everything is `ok`. Hook failures
exit 0. Every group also prints a JSON `systemMessage` for
the user. There is no uninstall: remove the entries by hand. Codex asks for a
one-time review of new hooks, so run `/hooks` in Codex after the first install.

## bkf search

Use hybrid search for questions and lexical search for exact lookups of a claim,
phrase, or identifier. Agents should search before writing or moving a rule to
see where it already lives.

The persistent search index lives outside the repository so indexing does not
add files to the bundle. Search follows BKF membership and frontmatter rules;
`MAP.md` sections named Navigation map are omitted because maps are structural
navigation, while their subsections remain searchable.

## bkf search-eval

### search.yaml

An optional `search.yaml` at the bundle root configures plain text attached to
documents for `bkf search`. Sidecars may be gitignored, allowing a clone to
have valid configuration without the sidecar files. Each sidecar sits beside
its document. Validation checks configuration only; whether patterns match
files and whether sidecars exist remains unchecked.

Copy this example to configure attached text with locator markers and chunks:

```yaml
attached_text:
  - documents: "library/papers/*.md"
    text: "{stem}.txt"
    locator:
      pattern: '^=== pdf (?P<pdf>\d+) \| printed (?P<printed>\S+) ===$'
      labels:
        - when:
            printed: '^([1-9]\d*|[ivxlc]+)$'
          label: "p. {printed}"
        - label: "pdf {pdf}"
    chunk:
      words: 220
      stride: 160
```

## bkf prepare

The declared preparation commands must be safe to run again, because `bkf prepare` runs them whenever preparation is needed.

## bkf plan

Use `bkf plan new` to create the plan before work begins. Approve it with `bkf plan approve` when the user approves the start checkpoint. Record each binding decision with its key using `bkf plan decide`; after each wave, update `Resume` with `bkf plan resume` so the next coordinator knows where to continue. Unit state is read from the unit folders, rather than duplicated in `plan.md`.
Approval hands the plan to a new coordinator session rather than keeping the planning context: a coordinator that kept it reached its first wave with a median of 138k tokens of context, against about 40k for a fresh one. `--stay` keeps the planning session open instead.


## bkf unit

When a unit's gate is not green, the launch call takes it back to its agent for another round. Automatic rounds exist to give an implementer a chance to resolve a failed gate before handing the unit back to the coordinator. A back round resumes the agent session that has the unit's context; start a fresh session when that context is the cause of the failure.

Give brief paths as absolute paths, because implementers run the gate from their worktree. The flow itself is in the [agentic-work conversation procedure](/agent-skills/skills/agentic-work/conversation-run.md).

## bkf merge

The merge queue lands the finished branches of one repository on its target
branch, one session at a time, so each session merges the target as it is at
its turn and tests that result. A session lands its branch with the bare
form, which runs the whole flow; the subcommands are its steps. This section owns the queue's rules and exit
statuses. The queue of a repository is
`<store>/.merge/<repo-key>/queue.json`, where the store is the
machine-wide state directory and `<repo-key>` is a slug of the repository identity
with a hash.
Each change runs under the store's lock.

**The way to land.** Run `bkf merge` with no subcommand from the session's
worktree. It runs the flow below in order and stops at the first step that
cannot pass:

1. It refuses a worktree with uncommitted changes, before it touches the queue:
   commit only the session's paths, or everything with `git add -A && git commit`,
   then run it again.
2. When the branch is already contained in the target, it does not join the queue:
   it says so, and with `--close` removes the worktree and branch.
3. It joins the queue, or keeps the entry it already has (a rerun continues from
   there).
4. It waits for the turn, polling until the turn is its own.
5. It runs `git merge <target>` in the worktree as a merge commit, with no
   rebase. A conflict leaves the merge in progress and exits 1: resolve it,
   commit, then run `bkf merge` again.
6. It verifies. When the `bkf.json` `check` section is off (`{"off": "<reason>"}`),
   it prints `checks off: <reason>` and skips the checks. Otherwise a failed check
   gives the turn up with `fail` and exits 1: fix it, commit, then run
   `bkf merge` again.
7. It lands. When the target moved after the merge, it merges the target again
   and verifies again, at most three times; then it exits 1.
8. With `--close`, it removes the worktree and deletes the branch. In the main
   checkout there is nothing to remove, and it says so.

Exit statuses of the bare form: `0` landed; `1` refused or failed, with one
message on standard error that names the next step; `2` the entry left the queue
(the message of `bkf merge wait`, exit 2).

```sh
bkf merge [--target BRANCH] [--close]
```

```sh
bkf merge enter [--worktree PATH] [--target BRANCH]
bkf merge wait [--worktree PATH] [--timeout S] [--target BRANCH]
bkf merge verify [--worktree PATH] [--target BRANCH]
bkf merge land [--worktree PATH] [--target BRANCH]
bkf merge fail --reason TEXT [--worktree PATH] [--target BRANCH]
bkf merge leave [--worktree PATH] [--target BRANCH]
bkf merge status [--repo DIR] [--worktree PATH] [--json]
```

**Target.** `--target`, else the queue's target when the queue exists, else the
branch that `origin/HEAD` names, else `main`, else `master`. A `--target` that
differs from an existing queue's target is refused.

**Identity and queue.** A session is identified by the branch checked out in
its worktree. A branch holds at most one entry in its repository's queue, and
the queue of a command is the one of the repository of its worktree. Every
subcommand takes `--worktree PATH`, the session's worktree; without it the
current folder's worktree is used. A branch checked out in another repository's
worktree is never taken from this queue. `enter` and `wait` record the tmux
window the command runs in on the entry; outside a tmux window, `enter`, and
`wait` when it joins the queue, are refused before they touch anything.

**Worktree.** `enter`, and `wait` when it joins the queue, take the worktree from
`--worktree`, else from the current work tree. The branch is the one checked out
there. A worktree with no branch (a detached head), or the target branch itself,
is refused. An `enter` for a branch already in the queue from another worktree
is refused, and the message names that worktree.

**Entry and turn.** `enter` adds the branch at the back, with its worktree and
window. When nobody holds the turn, the new entry takes it at once. `wait` joins
the queue first when the branch is not in it. The entry at the head whose state
is `turn` is the lock: only it verifies and lands. When it leaves (by landing,
failing, leaving or recovery), the next entry takes the turn in the same locked
change.

**Verify and land.** `verify` and `land` run from the entry's own worktree: from
anywhere else they are refused, and the message names that worktree. `verify`
refuses a dirty work tree, then records the branch's head and the target's head,
and sets phase `testing`. When the worktree's `bkf.json` has a [`check` section](#bkf-check), `verify`
first runs `bkf check` there, outside the store lock: it refuses before it runs anything when the branch does not have the
turn or does not contain the target (exit 3), and afterwards when a step failed or the branch's
head moved. A refusal keeps the turn. `verify` holds the turn while `bkf check` re-runs `worktree.prepare`, so a long
install delays the other sessions in the queue; this is accepted, not solved. With enforcement on (see [bkf comments](#bkf-comments)), `verify`
first scans the entry's worktree for comments, before it takes the store lock. It
refuses when a file has a comment that is not allowed, and when the scan fails
(bad [`bkf.json`](/bkf/tooling/bkf-json.md) settings, a missing parser package); a refusal records
nothing and the entry keeps the turn. The message gives at most 20 comments, the
total, the fix line and the command `bkf comments`. The scan is checked under the
lock: when the branch's head is not the head the scan read, `verify` refuses and
asks for another `verify`. Only a clean scan is recorded. `land` refuses unless the target's head is unchanged
since verify, the branch head is unchanged since verify, and the target is an
ancestor of the branch head. It refuses when the target's checkout has
uncommitted changes. Before it moves the target it writes phase `landing` to disk,
then fast-forwards the target only: `git merge --ff-only <branch>` in the target's
checkout, or a compare-and-swap of the ref when no worktree has the target checked
out. On success the entry is removed, a `landed` event is written, and the next
entry takes the turn. `land` deletes nothing: the worktree and the
branch go only with `bkf merge --close`. The standard output says what is next:

    Landed <branch> on <target>. To land more work, commit and run bkf merge enter again; to clean up, bkf merge --close.

To land more work, the session commits and runs `bkf merge enter` again, then the
same wait, verify and land. Each land needs its own `verify`; in a repository
without a `check` section, the checks it names must pass on that result first. The ancestry rule: while the target has
not moved, a land after new commits is a fast-forward of what was verified. Once
another session has landed, the target has moved and is not an ancestor of the
branch's new commits, so `land` refuses with exit 3 until the branch merges the
target again and is verified again.

**Fail and leave.** `fail --reason TEXT` removes the entry, writes a `failed`
event with the reason, and gives the turn to the next entry. `leave` removes the
entry and writes a `left` event. Neither runs during a land.

**Take-out.** When the entry is gone while a session is in the merge flow (its
`wait` exits 2, or its `verify`, `land` or `fail` exits 5 with "not in the merge
queue"), the output names the cause from the branch's last queue event:

- A `left` event (the owner's take-out, or the session's own `leave`): the
  session stops the merge flow, does not run `land` and does not re-enter the
  queue on its own, and goes on with its work or waits for the owner. Otherwise
  it re-enters only when the owner asks again.
- A `landed` event: the branch already landed, so there is nothing to land and
  the session does not enter again.
- A recovery event (`lock-recovered`, `dropped-dormant`, `failed`; see below),
  or no event: the queue removed the entry, not the owner. The output gives the
  reason and says the session may run `bkf merge enter` again, which joins the
  back of the queue. This includes the `failed` event of the session's own
  `bkf merge fail`.

The re-entry after a land is the session's planned step, not a take-out.

**Recovery.** Every mutating command, and every poll of `wait`, first settles
the queue under the lock; `status` only reports what recovery would do. Each
recovery is printed by the command that ran it as `Removed <branch> from the merge
queue: <reason>.`

- The holder loses the turn when its recorded tmux window is gone, or when its
  lease has run out. The lease is 60 minutes from the last sign of life, and
  `BKF_MERGE_LEASE_MINUTES` sets its length in minutes. Any `bkf merge` call that
  changes the queue by the holder renews it. A single tool call longer than the
  lease ends the turn.
- A waiting entry is dropped when it has not been polled for three minutes.
  `wait` polls every second and refreshes the entry at most every ten seconds, so
  the store does not write on each poll.
- A holder in phase `landing` whose land finished before it was written down (the
  branch is an ancestor of the target) is recorded as `landed`. A holder in phase
  `landing` when the queue is read again whose branch is not an ancestor of the
  target is dropped as `failed`.

Each recovery is an event in the queue: `lock-recovered`, `dropped-dormant`,
`landed` or `failed`. `main-moved` records a land that found the target moved.

**Exit status.**

| Exit | Meaning |
| --- | --- |
| `0` | Done: entered, your turn, verified, landed, failed or left. |
| `1` | Refused, with the reason on standard error: no worktree or branch, a detached head, the target branch, a dirty work tree, a land in progress, a comment that the check does not allow or a failed check (`verify`, with enforcement on). |
| `2` | `wait`: the entry left the queue (a take-out, a land or a recovery). The output says why and whether the session may re-enter on its own; see the take-out rule. |
| `3` | `land`: not verified, the branch changed since verify, the target moved (recorded as `main-moved`), or the branch does not contain the target. The entry keeps the turn. |
| `4` | `land`: the target's checkout has uncommitted changes, or the fast-forward was refused. The entry keeps the turn. |
| `5` | Not your turn, or the branch is not in the queue (`verify`, `land`, `fail`): a take-out or recovery, so the session stops the merge flow as the take-out rule says. |
| `75` | `wait`: the timeout passed (default 540 seconds, `--timeout S`); run it again. |

**Status.** Read-only: it never changes the queue. `--repo DIR` picks a
repository's queue; `--worktree PATH` adds the place of that worktree's branch.
With `--json` it prints one object; the field names of that object are the
contract of the command:

```json
{"schema": 2, "store": "<abs>",
 "queues": [{"repo": "<abs>", "target": "main", "target_head": "<sha>",
   "lock": {"branch": "<name>", "worktree": "<abs>", "window": "<id>|null", "since": "<utc>", "lease_until": "<utc>", "phase": "testing|landing|null", "stale": false} | null,
   "entries": [{"position": 1, "branch": "<name>", "worktree": "<abs>", "window": "<id>|null", "state": "turn|waiting",
     "entered": "<utc>", "turn_since": "<utc>|null", "stale": false}],
   "events": [{"at": "<utc>", "branch": "<name>", "event": "<name>", "reason": "<text>|null"}]}],
 "place": {"in_queue": true, "position": 1, "state": "turn", "queue_ahead": 0}}
```

`stale` is true when recovery would drop the entry, even when no command has run
it. `place` appears only with `--worktree`; its `queue_ahead` counts the entries
before it and is `null` when it is not queued. `events` keeps the last 50. The
file's top-level `lock` is reserved and stays `null`; the lock is the head entry
whose state is `turn`. Queue files are schema 2. A schema 1 file with no entries
is treated as absent; a schema 1 file with entries is refused, and its message
says to delete the file once the sessions in it are finished.

**Settings.** `BKF_MERGE_LEASE_MINUTES` sets the lease (default 60).

## bkf release

A release leaves only through CI because the signed commit is what reaches
production, and secrets never pass through this Mac. An agent cannot approve a
release; run it in your own terminal. The workflow trusted signing key must
match the release key fingerprint; the key lives in the Secure Enclave and
requires Touch ID, so a process on this Mac cannot approve a release on its own.

The repository calls the reusable workflow for a push of a release tag. The
workflow runs the environment command from that tag.

## bkf launch

`bkf launch` opens an interactive agent session in tmux with a composed prompt.
The skills start their sessions through it; it can also be run by hand.

When a session is launched from a tmux pane with a prompt, the launch appends a
reply paragraph so the session can answer its caller with `bkf send`. Without a prompt, or with `--handoff`, nothing is added.
`--handoff` says the new session continues the caller's task, so the caller's pane closes. Only a Claude Code caller in tmux is closed: nothing must close a shell the user typed into, nor a Codex or agy session.

A declared preparation of the session folder runs in the window before the agent starts; text
typed into the window while it runs reaches the agent only when the agent opens, or is lost.
The prompt is expanded by the window shell because typing a line of tens of
kilobytes overflows the terminal. The tests use a separate tmux server and never
touch the user tmux server.

## bkf context

`bkf context hold [+N|off]` moves the automatic compaction of the Claude Code session it runs in,
found by `CLAUDE_CODE_SESSION_ID`, so the user runs it as `! bkf context hold` in that session.
`+N` (default `+5`) sets the session's compaction to `compact_percent + N` and its warning to
`warn_percent + N`; `off` removes the hold, so a session already past the configured point compacts on
its next turn. Claude Code still compacts when a request no longer fits the window. Compaction clears the
hold. Outside a Claude Code session it exits 1.

## bkf send

`bkf send` lets a session tell or ask another agent something. Messages are pasted as a
bracketed paste and never typed with `send-keys`: an escape character could end the paste early
and type the remaining text as commands.

A target waiting on a dialog is refused so the message is not sent into the dialog. agy reports
no dialogs, so a send can land in an agy dialog.

When sender and target share a tmux server, the message includes a reply line. This lets the
target answer a request without reading the message as an order to reply.

## bkf prune

`bkf prune` previews merged local branches and their clean worktrees before deleting them.
It never deletes unmerged or dirty work, the default branch, or remote branches. If a branch
moves after the preview, it is kept.

A squash- or rebase-merged branch counts as merged only when `gh` confirms its tip; without
`gh`, or if `gh` cannot confirm, the branch is kept because its merge status is unknown.

## bkf hand

`bkf hand` starts Claude Code with the BKF harness; [bkfhand](/bkfhand/bkfhand) is the minimal
entry point. See [bkfhand's design](/bkfhand/design.md) for why this harness exists and what it
gives up. Claude Code's feature flags stay on because Remote Control needs them.
