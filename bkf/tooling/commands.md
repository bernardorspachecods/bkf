---
bkf: document
description: "Explains how to install the central bkf command and documents each subcommand's invocation, options, and exit status. The command list is `bkf help`; the rules they apply are owned by the specification and profiles."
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

The package is maintained in this directory. Install it in editable mode so
the `bkf` command uses this checkout and its declared dependencies; bundle
repositories need no copies of the scripts. From the BKF source repository:

```sh
uv tool install --editable ./bkf/tooling
```

The executable is installed under `~/.local/bin`. If `bkf` is not found, run
`uv tool update-shell` and reopen the shell, or call `~/.local/bin/bkf`. In a
checkout without the installed command, use `bkf/tooling/.venv/bin/bkf`. If the
checkout moves, reinstall from the new path.

The editable install records the `py-modules` list in `pyproject.toml` when it
is created. After adding or renaming a module there, a command fails with
`ModuleNotFoundError` until each install is refreshed: rerun the command above
with `--reinstall`, and for a checkout's `.venv` run
`uv pip install --python bkf/tooling/.venv/bin/python -e bkf/tooling`.

Skills are installed through the symlink `~/.claude/skills`. Create it on a new
machine.

## bkf help

`bkf help` lists the commands grouped by the task an agent has in hand, each with
its summary and a `use:` line that says when to run it. `bkf help <command>`
shows that command's options. `bkf help <words...>` lists the commands whose name,
summary or `use:` line contains every word, case-insensitively; with no match it
prints the full list to stderr and exits `2`. Every form exits `0` otherwise; an
unknown command, or `help` itself as the target, exits `2`.

When the current git repository's root `bkf.json` turns a section off, the command
that reads it shows `off here (<section>): <reason>` under its `use:` line. A `bkf.json` that
cannot be read adds nothing and does not fail help. `COMMANDS` in
[bkf_cli.py](/bkf/tooling/bkf_cli.py) owns the list, groups and `use:` lines;
`OFF_SECTIONS` there maps each command to its section.

## bkf validate

`bkf validate <bundle-root>` checks the bundle against its declared BKF version
and prints findings with severity, code, path, and explanation. The rules are
in the [specification](/bkf/format/format-specification.md#6-conformance) and the
[frontmatter profiles](/bkf/format/frontmatter-profiles.md). It does not check
body quality or style, linked artifact contents, or remote URLs (URL syntax
only). A fragment that names no anchor of its Markdown target is the error
`LINK_ANCHOR_MISSING`, on the linking file; the
[specification §5.1](/bkf/format/format-specification.md#51-links-between-documents)
says which anchors count.

- The repository's [`bkf.json`](/bkf/tooling/bkf-json.md) at the bundle root must
  declare every section: a missing file is the error `BKF_JSON_SECTION_MISSING`
  listing all sections, and each missing section is one such error saying to
  declare it or turn it off with `{"off": "<reason>"}`. A section that its
  reader rejects, or a file that is not a JSON object, is the error
  `BKF_JSON_SECTION_INVALID`.
- Exit `0`: conformant with the supported version. `1`: non-conformant. `2`: the
  bundle path was invalid, or the declared version is unsupported and
  best-effort checks could not establish conformance.
- An older declared version gets best-effort validation, and its finding MUST
  tell the agent to run `bkf updates <bundle-root>` on that bundle. An
  unrecognized version gets best-effort validation, and the finding says
  whether to update the validator or move the bundle to a supported version.
- A `MAP.md` below the bundle root that declares `bkf_version` is
  `NESTED_BUNDLE_REMOVED`, an error: a repository has one bundle. The finding
  says to run `bkf upgrade <bundle-root>`, which removes the line, and lists the
  root-only files of that folder (`readme.md`, notes files, `ext-schema.yaml`,
  `tag-vocabulary.yaml`, `search.yaml`) that must be merged into the root by hand.
- A tracked description containing `open when` or `use when` is a warning, as
  is a document over 350 body lines or 2,000 words without a `## Navigation
  map` table (`NAVIGATION_MAP_REVIEW`). A document with that table gets
  `NAVIGATION_MAP_STALE` for a link to a heading that does not exist, a level 2
  section no row reaches, or a table without rows, whatever its size
  ([specification §4](/bkf/format/format-specification.md#4-bkf-documents-and-profiles)).
  The `feedback` and `ideas` logs are exempt from the navigation map warnings.
  When any navigation map warning is printed, one paragraph on writing the map
  ends the findings.
- A `MAP.md` below the bundle root gets `MAP_TOO_SMALL` when it covers 4 or fewer items: its tracked documents and
  child maps in scope, plus its artifact references and `## Task routes` rows.
  The finding asks the agent to delete the map when its parent can list the
  contents, or to ask the user when that is not obvious. It is a warning, and
  the stop hook gives it to the agent for changed `MAP.md` files.
- A bundle with a `tag-vocabulary.yaml` gets `TAG_VOCABULARY_INVALID` for an
  unusable file and `TAG_UNKNOWN` for each tag that is not a canonical tag
  ([frontmatter profiles](/bkf/format/frontmatter-profiles.md#tag-vocabulary)).
- A bundle with a `search.yaml` gets `SEARCH_CONFIG_INVALID` for an unusable
  file (see [`search.yaml`](#searchyaml)).
- A [notes file](/bkf/format/format-specification.md#34-notes-files) with a `bkf`
  field is `NOTES_TRACKED`, and a link to one from a document or a map is
  `NOTES_LINKED`; both are errors. The validator reads only a notes file's
  frontmatter, and frontmatter it cannot parse is not a finding.
- `REPO_LIBRARY_ENTRY_UNLINKED` warns when no enclosing-bundle document outside
  `repo-library/` links to a Markdown entry.
- `AGENT_INSTRUCTIONS_LONG` warns when an `AGENTS.md` or `CLAUDE.md` anywhere in
  the bundle has a body over 250 words (frontmatter not counted), because agent
  harnesses load these files into every session. The finding says to move rules
  a hook or script can check into that hook or script, and detail into the
  document that owns it, leaving a pointer.

## bkf updates

`bkf updates [PATH]...` finds every folder whose `MAP.md` declares `bkf_version`
under each path, including the path itself. With no paths, it uses `.`. It reports every found bundle in
one run. For each bundle, it prints the bundle path, its declared version, the
version supported by the installed `bkf`, and one status:

- `current`: say the bundle is up to date.
- `behind`: print the applicable update documents, oldest target version
  first. Read and print their contents from the installed checkout's
  `bkf/updates/`, placing each under a header that names its target version.
  If no update document exists for the supported version, report a repository
  defect as an error.
- `ahead`: say the installed `bkf` is older than the bundle and the checkout
  should be updated. Do not print update documents.

Applicable update documents have target versions greater than the bundle's
declared version and no greater than the installed `bkf` version. The update
file rules are in the
[format specification](/bkf/format/format-specification.md#31-map-files-and-inventories).

Exit `0` means every bundle is `current`. Exit `1` means at least one bundle
is `behind` or `ahead`, or a behind bundle has no update document for the
supported version, or no BKF bundles were found under the searched paths.
Exit `2` means the command was invoked with invalid usage.

## bkf upgrade

`bkf upgrade [--check] [PATH]...` migrates bundles written before the current
format version to it. With no paths it uses `.`; each path must be a directory.
It finds the bundles at or inside each path, as `bkf updates` does, and skips
`node_modules` and linked git worktrees. It runs on any directory tree and does
not need git.

Format 0.3 has one bundle per repository, so a folder inside the bundle whose
`MAP.md` still declares `bkf_version` is a former nested bundle. `upgrade` removes
that line from the folder's `MAP.md`. First, if the folder declares a version older
than 0.2, it applies the 0.2 rewrite: it adds the folder's path from the bundle
root to every root-absolute Markdown link and image in its `.md` files, excluding
files inside deeper former nested folders, which are migrated with their own
prefix. A destination that already starts with that prefix is left alone when the
path after it does not exist under the folder itself, because it was already
written from the bundle root. Links inside code spans and fenced code, external
links, `#` links, relative paths, and HTML files are not changed. Then `upgrade`
sets `bkf_version` in the bundle's `MAP.md` to `"0.3"`, replacing only that value,
and regenerates the map inventories. Each changed file is printed as `updated:`
with its link count.

A bundle already at 0.3 with no former nested folder is left alone, so a second
run changes nothing and prints `already current`. `--check` changes nothing: it prints
`would upgrade:` and `would update:` lines, with link counts, and exits `1` when
anything would change. Exit `0` means the bundles are current, `1` (with
`--check`) means something would change, and `2` means a path is not a
directory, or a bundle's `MAP.md` has no readable `bkf_version`, or the
inventories could not be refreshed. A `2` from an invalid version changes
nothing, because every bundle is planned before any file is written.

It edits files in place. Commit or back up the bundles first, and run
`bkf validate` afterwards.

## bkf inventory

`bkf inventory <bundle-root>` previews a unified diff for every stale map
inventory. `--write` updates the maps; `--check` fails when any is stale. The
root must contain its `MAP.md`; every nested map is processed in the same run.

It validates every map and in-scope tracked member before writing anything, and
follows the table, ordering, marker, and line-ending rules of the
[specification](/bkf/format/format-specification.md#31-map-files-and-inventories).
For child-map rows, it reads the map's `description`. A missing, empty, or
non-string description stops generation with an error naming the map; the
validator reports the same condition as an error. The required map fields are
owned by the [map specification](/bkf/format/format-specification.md#31-map-files-and-inventories).

`--skills <skills-dir>` also expands the inject directives of the `SKILL.md` files in that directory. From the repository root, `bkf inventory agent-skills/modules --skills agent-skills/skills --write` refreshes them; use the same invocation with `--check` to verify.

With `--skills`, a line `<!-- inject: path -->` in a skill (the path is relative to the
skill file and names a Markdown file) is followed by a generated block, between
`<!-- BKF:GENERATED-INJECTED -->` and `<!-- BKF:GENERATED-INJECTED-END -->`, holding the
file's text without its frontmatter, with headings one level lower and relative links
rebased to the skill. A bundle-root link (`/...`) in the file stops generation with an error,
because it would not resolve from the skill. The block is replaced when the source changes, and
`--check` reports the skill stale.

## bkf mv

`bkf mv [--check] [--root DIR] <source> <target>` moves a tracked file or
folder with `git mv`, then rewrites the links that point to it and regenerates
the map inventories of every bundle. `--check` lists the moves and the link
updates without changing anything. `--root` names the bundle root; by
default it is the bundle root found by climbing from the current directory to the
git root. Every link resolves from that one root, and a file has one address, so
a move may cross a folder boundary or move a whole folder.

It rewrites root-absolute Markdown links and images to the moved files,
keeping their fragments, and relative `href` and `src` values in HTML, both the
links to a moved file and the moved file's own. Each changed file is printed as
`updated:`.

It refuses, exit `1` with nothing changed, when the source is not tracked by
git, the target exists or is outside the root, the target's parent is not a
directory, or the source is a `MAP.md`. Exit `0` means the move and the updates
are done.

## bkf relink

`bkf relink [--check] [--root DIR] [--since REF] [--map OLD=NEW ...]` fixes the
links after files were moved outside `bkf mv`, for example in Finder. Moves are
found by git rename detection between `REF` (default `HEAD`) and the working
tree. Detection stages the working tree into a temporary copy of the index, so
the real index is never touched.

Each detected move is rewritten as `mv` rewrites links, in one pass over the
whole bundle, and the inventories are regenerated. `--map OLD=NEW` adds an explicit move, with paths
relative to the root, for a case detection cannot settle; `OLD` must no longer
exist and `NEW` must be a file. `--check` prints `would relink:` and
`would update:` lines without changing anything.

A Markdown link that is still missing after the moves is printed as
`unresolved: <path>`, with the root-relative path the link writes, followed by
`candidates:` when root files share its basename. Unresolved links are never
rewritten. The agent asks the user which file is meant and reruns with `--map`.

Exit `0` means every link resolves, `1` means some links are unresolved, and
`2` means the run could not start or the input was invalid, such as a missing
git repository or a bad `--map` path. Nothing is changed on exit `2`.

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

`bkf visual` writes one report of a visible change, in any repository: the
captures before the change (`antes`) and after it (`depois`), compared image by
image. The repository declares only how it captures; the command does the rest.

```sh
bkf visual capture antes|depois [--target NAME]... [--dir DIR]
bkf visual report [--target NAME]... [--titulo T] [--notas FILE] [--dir DIR]
bkf visual report --depois DIR [--antes DIR] [--escala 1|2] [--titulo T] [--notas FILE] [--out DIR | --dir DIR]
```

The declaration is the `visual` section of the repository's
[`bkf.json`](/bkf/tooling/bkf-json.md), read from the top of the working tree:

```json
"visual": { "version": 1, "targets": { "<name>": { "capture": "<shell command>", "scale": 1 } } }
```

- `version` is `1`. The command refuses any other version. A change that breaks
  existing declarations raises `version`, so an older command refuses the new
  declarations instead of misreading them.
- `targets` is a non-empty object. Each name is `[a-z0-9][a-z0-9-]*`; the name
  becomes a folder, so no other name is accepted.
- `capture` is a non-empty shell command, run with `bash -c` from the top of the
  working tree.
- `scale` is `1`, `2` or `3` and defaults to `1`: the number of image pixels per
  screen point the capture was taken at (2 for a retina screen, 3 for a phone
  capture). The report's real-size viewer divides each image by it.

Any other key, a wrong type, a missing file or no `visual` section is an error
(exit `2`) that names the file and the key.

The capture command must write its PNG files into the folder in
`BKF_VISUAL_DIR`, and it must exit non-zero when it fails. `BKF_VISUAL_SIDE` is
`antes` or `depois`. Sub-folders inside `BKF_VISUAL_DIR` are allowed; every PNG
under it is one image, identified by its relative path.

Captures go under a base folder: `--dir DIR`, otherwise `<state>/visual/<key>/`,
one per worktree: `<state>` is the state folder of the other commands
(`BKF_STATE_DIR`, default `~/.local/state/bkf`), and `<key>` names the git
checkout the command runs in, so parallel units in their own worktrees never
overwrite each other. An agent whose sandbox cannot write the state folder passes
`--dir` inside its worktree. The folders are `<base>/antes/<target>/` and
`<base>/depois/<target>/`, each holding the images and a `.scale` file. A
capture empties its folder first. The reports go to `<base>/report/<target>/`,
or to the `--out` folder (or `<base>/report/<name>/`) in the folder mode.

`capture` runs each selected target in turn, `--target` limiting them. A target
whose command fails or leaves no PNG is reported and the others still run; the
command exits `1`.

`report` writes, for each selected target with a `depois` folder, the HTML report
and the summary. The title is `<repository> · <target>` unless `--titulo` is
given; `--titulo` and `--notas` need exactly one selected target. A selected
target without a `depois` folder is reported and the others still run; the
command exits `1`.

The folder mode, chosen by `--depois`, compares two folders without any
declaration. `--antes` is optional: without it, the report only lists the images
of `--depois`. `--target` is refused in this mode, and `--escala` is refused in
the target mode. Without `--out`, the report goes to `<base>/report/<name>`, where
`<name>` is the title's slug with `--titulo`, otherwise the slugs of the last two
folder segments, joined with `__`.

`--notas FILE` is a JSON object with `version` `1`; a change that breaks existing
files raises it, and any other version is an error. Optional keys: `antes` and
`depois`, which replace the folder paths in the report's header, `warnings`
(text, shown as alerts under the title), `blocks` (shown after the totals), and
`images`, which maps a relative path, as in the capture folder, to an object with
a `title` (the name the image shows under) and `blocks` (shown after its figures).
Each block has a `type`: `text`, `pre`, `list` (with `tone` `added` or `removed`),
`diff` (lines with a `+` or `-` sign and an optional `where`) or `warning`; its
optional `title` heads it. Any unknown key, wrong type or enumeration value is an
error (exit `2`) that names the file and the key. A note for a path that is in
neither folder is an error too.

An image appears in the report when its status is neither `igual` nor `residual`,
or when its note has a block; a `title` alone only renames it. The report files:
`relatorio.html` is what a person opens: a summary of the totals and each shown
image, beside its before and after, with a real-size viewer. `resumo.md` is the
same content as text, for an agent to read: its title, warnings and top blocks,
then one section per shown image, then a `Sem diferenças` section that counts the
hidden images and lists only the residual ones.
`resultados.json` is for code that calls the command: one entry per image, in the
report's order, with its `path`, `status`, `label`, the pixel counts and sizes, and
`files` with the copies written under `img/` (each `null` when not written). Its
`version` goes up when a change breaks a reader of the file.

Each pair of images is classed by its changed pixels: a pixel counts as changed
when a colour channel (alpha included) moves by more than 25 of 255. An image is
`alterado` when at least 0.01% of its pixels changed, or when 8 or more changed
pixels fall in one 16 × 16 window; otherwise it is `residual`, and the report
lists it, with its count, among the images without differences. An image present
on one side only, or with a different size, is listed as such and is not compared
pixel by pixel. There is no anti-aliasing exclusion: captures from the same
renderer rarely differ on glyph edges.

Exit status: `0` when every target was captured or reported; `1` when a capture or
a report failed, or a selected target had no `depois` folder; `2` for a usage or declaration error,
including a bad title, note or scale, or a folder-mode run outside a git
repository without `--out` or `--dir`, reported on standard error as
`bkf visual: <message>`.

## bkf skills

`bkf skills [REPOSITORY-ROOT] [--check|--write]` checks or regenerates the
agent-skills inventories, injected module text, and skill catalog. The root
defaults to the current directory and must contain `agent-skills/skills`; the modules
check runs only when `agent-skills/modules` exists.

`--check` is the default and never writes. It checks the modules map
inventories and the injected text in skills, then validates skill metadata and links,
runtime metadata, and whether `agent-skills/skill-architecture.md` is current.
It prints both check results and exits non-zero if either check fails.
A `SKILL.md` or `openai.yaml` value without quotes that YAML would reject (it
contains `: `, ends with `:` or starts with `@`, a backtick, `%`, `&`, `*` or
`!`) is a `FRONTMATTER_INVALID` error: quote the value.
A user-invoked skill sets both `disable-model-invocation: true` in `SKILL.md`
(Claude Code) and `policy.allow_implicit_invocation: false` in `agents/openai.yaml`
(Codex). Setting one without the other is an `INVOCATION_MARKERS_MISMATCH` error.
The skills in `AGENT_INVOKED_SKILLS` (`bkf/tooling/skill_catalog_common.py`) are
exempt: a hook or another skill tells an agent to follow them, so they keep the
Codex marker alone. An exempt skill that does not have that pair is an
`INVOCATION_EXEMPTION_STALE` error.

`--write` refreshes the modules map inventory and the injected text, then writes the
generated skill catalog. Use it after changing a skill or a module a skill injects.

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

`bkf search [QUERY...] [--query TEXT]... [--cwd PATH] [--limit N] [--path PATH] [--heading TEXT]
[--tag TAG]... [--passages all|sections|text] [--mode lexical|vector|hybrid]
[--fusion passage|document] [--per-document N] [--max-chars N]
[--heading-weight W] [--depth N] [--rrf-k K]
[--json] [--full] [--debug]` searches passages in
the bundle containing the selected directory. `--cwd` defaults to the current directory; `--limit` defaults to 5.
Repeat `--query TEXT` to search several sub-queries in one call. Positional
words, when present, form the first sub-query; otherwise the first `--query`
starts the list. Each sub-query uses the selected mode and filters, then
document rankings are fused with Reciprocal Rank Fusion. The results show each
document's best distinct passages up to `--per-document` across the sub-queries, and JSON passages
include the `query` that found them. An agent can break a vague question into a
few specific sub-queries. Sub-queries with no searchable words are ignored; if
all are empty, search exits `2`. With one searchable sub-query, output is
unchanged.
`--per-document` defaults to `2`; raise it to read around a hit, including
additional non-overlapping text passages. `--max-chars` defaults to `4000` and
sets the text output cap (minimum `200`) at whole-document boundaries; JSON remains uncapped.
`--heading-weight` defaults to `20` (minimum `0`) and tunes lexical heading matches.
`--depth` defaults to `150` (minimum `1`) and sets how many passages each mode contributes
before hybrid fusion. `--rrf-k` defaults to `60` (must be greater than `0`); a lower value favours the top
of each ranked list more strongly.
Lexical mode finds exact words and phrases; vector mode ranks by meaning, and
hybrid mode combines lexical and vector rankings with Reciprocal Rank Fusion.
Use `--fusion document` with hybrid mode to fuse document rankings; the default
`passage` method fuses passages before grouping documents.
Use hybrid for questions and lexical for exact lookups of a claim, phrase, or
identifier. Without `--mode`, search uses `embeddings.mode` from the bundle's
`search.yaml`, defaulting to lexical when that setting is absent.
Without `--fusion`, search uses `embeddings.fusion` from that configuration,
defaulting to `passage`; `--fusion` overrides it.
Vector and hybrid ranking embed each section window with a 300-character prefix
of `document title. description Section: heading trail`; bodies over 220 words
use 220-word windows stepping 160 words (dropping trailing windows under 25
words), and each section is scored by its best window.
Search uses a persistent SQLite index outside the repository: `$BKF_SEARCH_CACHE`
when set, otherwise `${XDG_CACHE_HOME:-~/.cache}/bkf/search/`, with one file
per resolved bundle root. Each call re-indexes only documents whose Markdown,
attached text sidecar, or `search.yaml` changed. If the cache cannot be used,
search falls back to an in-memory index for that call; `--debug` prints one
cache diagnostic to stderr.

The index includes tracked BKF documents and every `AGENTS.md`. It excludes
`MAP.md`, feedback and ideas profiles, untracked files, the bundle-root
`readme.md` and notes files, and files inside hidden folders. Membership and
document metadata follow the
[membership rules](/bkf/format/format-specification.md#12-discovery-membership-and-composition) and
[frontmatter profiles](/bkf/format/frontmatter-profiles.md).
Sections whose own heading is `Navigation map` are not indexed, regardless of
heading level or capitalization; their subsections remain indexed.

Documents declared in a bundle's `search.yaml` are also indexed from their
attached text, with each passage shown under its locator label.

Tags are indexed for every document section, so a query word that is a tag
ranks that document's sections. Text passages are not tag-indexed, though
`--tag` still filters them by their document's tags. Queries that match no tag
rank as they would without tags. When a bundle has a
[`tag-vocabulary.yaml`](/bkf/format/frontmatter-profiles.md#tag-vocabulary) and the
query contains a canonical tag or any of its synonyms (case-insensitive; a
multi-word synonym matches a contiguous run of words, stopwords included), the
canonical tag and all its synonyms are added to the query as phrases. Each bundle
searched contributes its own vocabulary. A vocabulary that is invalid makes the
search fail with exit `1`.

Filters narrow the sections searched and combine with AND:

- `--path PATH` keeps documents under that directory, or that file. It is
  resolved against `--cwd` (or the current directory when `--cwd` is absent). A
  path outside the bundle exits `2`.
- `--heading TEXT` keeps sections whose own heading, the last element of the
  heading trail, equals the text, case-insensitive.
- `--tag TAG` keeps documents carrying that tag, case-insensitive. A synonym
  resolves to its canonical tag through the vocabulary of the document's bundle.
  Repeat the option to require several tags.

Results are documents ordered by their best matching passage. `--limit` counts
documents (default 5); each document shows up to `--per-document` (default 2)
of its highest ranked passages. A document's text passages never overlap: overlapping passages
are skipped in favor of the next non-overlapping match when available.
Section passages show their heading trail and text passages show their locator
label (or `(text)`). Previews are whitespace-collapsed and up to 200 characters.
When the query matches the passage body, the preview contains the matching text,
with `…` where cut and no highlight markers. When only the heading, description
or tags matched, the preview starts at the passage body. `--full` shows each
passage in full. Text output is capped at 4,000 characters and stops before a
whole document block or passage line. `--passages` filters matching passage kinds
before documents are ranked. `--json` prints an uncapped JSON array with
document paths, titles, scores and passage metadata; with `--full`, each passage's
`preview` field contains its full whitespace-collapsed text. No matches prints
`no sections match` in text mode and `[]` in JSON mode; both exit `0`.

Agents should search before writing or moving a rule to see where it already
lives. Exit `0` means results or no matches; `2` means the query has no
searchable words or `--path` is outside the bundle; `1` reports a search failure. `--debug` adds a traceback to
failures.

## bkf search-eval

`bkf search-eval QUESTIONS QRELS [--cwd PATH] [--mode MODE]... [--k N]
[--recall-grade G] [--path PATH] [--passages all|sections|text]
[--heading-weight W]... [--fusion F]... [--depth N] [--rrf-k K]
[--json]` evaluates document rankings with nDCG@5
and recall@k. `QUESTIONS` is a TSV with `id` and `question` columns; `QRELS`
is a JSON object mapping question ids to `/`-rooted document paths and
non-negative grades. A grade may also be `{ "grade": N, "locators": [...] }`;
locators are accepted but ignored. Questions without qrels are skipped with a
stderr warning, while qrels ids without a question are an input error.

`--depth` defaults to `150` passages per mode before hybrid fusion, and
`--rrf-k` defaults to `60`; lowering `--rrf-k` gives more weight to each list's
top ranks.

By default the command evaluates lexical mode, adding vector and hybrid when
the bundle's `search.yaml` has an `embeddings` section. Explicit vector or
hybrid modes run even without that section. `--heading-weight` defaults to `20` and may be repeated
to compare lexical or hybrid ranking weights; vector is run only once because
the weight does not affect it. `--fusion` defaults to `passage` and may be
repeated to compare hybrid fusion methods. Lexical and vector run once regardless
of fusion. Hybrid method names include the fusion when multiple methods are
requested and the weight suffix when multiple weights are requested. Metrics are means across questions with qrels;
nDCG uses gain `2^grade - 1`, and recall counts documents at or above
`--recall-grade` (default `2`). Questions with no relevant documents are
excluded from recall. `--k` defaults to `8`. Text output includes aggregate
metrics and each question's nDCG; `--json` prints those same metrics as JSON.
Malformed input exits `2`; search failures exit `1`.

### search.yaml

An optional `search.yaml` at the bundle root configures attached plain-text
files for `bkf search`. The file is read from disk each time search runs. A
sidecar may be gitignored, so a clone can have valid configuration without the
sidecar files. Validation checks the configuration only; it does not check
whether document patterns match files or whether sidecars exist.

The top level is a mapping. It accepts `attached_text`, a list defaulting to
`[]`, and `embeddings`, an optional mapping. Unknown keys are errors. YAML
duplicate keys and invalid YAML are errors.

`embeddings` accepts `model`, a non-empty model name defaulting to
`BAAI/bge-small-en-v1.5`, and `mode`, one of `lexical` (the default), `vector`,
or `hybrid`. It also accepts `fusion`, one of `passage` (the default) or
`document`. The model is selected from the bundle root's configuration.
`mode` sets the default for `--mode` and `fusion` sets the default for
`--fusion` when those search options are available.

Each `attached_text` item is a mapping with these keys:

- `documents`: required non-empty string pattern for bundle-relative document
  paths. Patterns use `*` and `?` within one path segment and `**` across
  segments. Validation does not require a pattern to match a document.
- `text`: required non-empty relative sidecar path. It cannot be absolute or
  contain `..`. `{stem}` may stand for the matched document's filename stem;
  it is the only supported placeholder. The sidecar is looked for beside the
  document, with `{stem}` replaced by that filename stem.
- `locator`: optional mapping that recognizes marker lines in the sidecar. It
  has a required `pattern` regex string and a required non-empty `labels` list.
  The regex must compile and contain at least one named group; `label` is a
  reserved group name. Each label rule has a required `label` string, which may
  use only named groups from the pattern, and an optional `when` mapping from
  named groups to regex strings. Each condition regex must compile and name a
  group from the pattern. Markers match whole lines. Rules with `when` are
  tried in order; only the last rule may omit `when`, and it must omit it as
  the fallback. The first matching `documents` entry is used.
- `chunk`: optional mapping with `words` and `stride`, defaulting to `220` and
  `160`. Both must be positive integers, and `stride` must not exceed `words`.
  The sidecar is cut into passages of `words` words, starting every `stride`
  words, and a passage never crosses a marker line, so each passage has one
  locator. Text before the first marker has none.

For example, this configuration recognizes markers such as
`=== pdf 7 | printed iv ===`. It labels a positive decimal printed page or a
lowercase Roman page using `p. {printed}`; other printed values use `pdf {pdf}`:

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

```sh
bkf prepare [--dir DIR]
```

**Command.** Prepares a folder with what its repository declares in [`bkf.json`](/bkf/tooling/bkf-json.md)
at `HEAD`: the `worktree.prepare` commands, run through [unit_prepare.py](/bkf/tooling/unit_prepare.py) (`launch-declared`,
then `prepare --launch`) in that folder. A declaration applies unless `worktree.launch` is `false`; `launch` defaults to
`true`, so `prepare` commands run without the key. A declaration whose `worktree.copy` is non-empty also applies with no `prepare`
commands. The run never applies `worktree.copy` (only `bkf unit worktree` does): when `copy` is non-empty, it prints one line on
standard output that says so and names the declared entries this folder did not get. The folder is `--dir DIR`
when given, else the current folder. It is keyed by the folder, not by a task: its
own state lives in `<store>/prepare/<repository key>/<folder name>/`, which holds
`notice.md` and the `attempt-N` folders. With `worktree.inputs` the run also keeps a record of the
inputs' fingerprint, one per top-level folder, in `<store>/prepare-inputs/<repository key>/<sha256 of the folder>.json`,
with the logs of a check's re-run in the folder beside it. The record is marked not finished before the commands and
finished when they pass; a run without inputs deletes it. The declaration is read from the git top
level of the folder, so a subdirectory of a repository uses the repository's file,
and the commands run in the folder itself. A folder outside git has no declaration
and nothing runs. The folder must exist. Nothing declared exits `0` with
`nothing to prepare`. Each run first removes the earlier `attempt-N` folders of that
folder; attempt N's output goes to `attempt-N`, and its gate log is
`attempt-N/prepare/gate.md`. A run that passes deletes `notice.md` and exits `0`. A failed attempt
is run again, up to three attempts in all: the command waits 5 seconds before attempt 2
and 15 before attempt 3, and says `attempt N of 3 in S seconds` on standard output before
each wait. An attempt is not run again when a command of it timed out, when it left no
`gate.json` (for example when `launch-declared` failed), or after Ctrl-C. A run that
fails writes that notice and exits `1`: a short English note for the agent, with
what failed (each failed command with its exit code, or `timed out after N seconds`,
or the error text when no command ran), the number of attempts, the gate log of the
last attempt that has a `gate.md` when there is one, and what to do next. The command
in that notice is always `bkf prepare --dir DIR`, with the folder shell-quoted. Ctrl-C,
Ctrl-C twice and a Ctrl-C during the wait end the run with the notice saying the user
skipped the preparation, and exit `130` with no traceback.

**Options.** `BKF_PREPARE_TIMEOUT` sets the timeout per command in seconds (default 300);
a value that is not a finite number above zero is refused and the notice is left as it is.
A refusal prints one `bkf prepare: ` line and exits `1`. The declared commands must be safe
to run again, since every run runs them in the folder.

## bkf plan

`bkf plan` creates, approves, lists and reports the plan folders of agentic-work
runs, and writes their decisions and Resume, so the coordinator never builds those
paths or edits those sections by hand. A plan is one folder per
repository and name. A pending plan lives in `~/.plan-runs-pending/<repo>/<name>/`
and a running one in `~/.plan-runs/<repo>/<name>/`. The environment variables
`BKF_PLAN_PENDING_DIR` and `BKF_PLAN_RUNS_DIR` replace those two roots; the
`<repo>/<name>` levels stay below them.

`<repo>` is the folder name of the repository's main checkout: the parent of
`git rev-parse --git-common-dir`, run in the current directory. A linked worktree
therefore gets the same `<repo>` as the main checkout. Outside a git repository
every subcommand refuses.

```sh
bkf plan new <name>
bkf plan approve <name> --model M [--effort E] [--stay]
bkf plan list
bkf plan status [<name>] [--json]
bkf plan decide <text> [--plan <name>] [--rule <key> | --drop <key>]
bkf plan resume <text> [--plan <name>]
```

**new.** `<name>` matches `[a-z0-9][a-z0-9-]*`. It refuses when the name already
exists for this repository under either root. It creates `briefs/`, `units/` and a
`plan.md` template with the headings Goal, Done when, In force, Waves, Gate lines
and Resume, and prints the folder's absolute path. It does not create `decisions.md`.

**approve.** It moves the folder from the pending root to the running root, creating
`<runs>/<repo>/` when needed, and prints the new path. It refuses when the pending
folder is missing, when the target exists, or when a unit folder has a
`worktree-checkout` file, because moving the folder would break git's worktree
registration. A plan already running and no longer pending is not moved again.

Then it hands the plan to a new coordinator: `bkf launch claude --dir <this
checkout> --title "plan <name>" --model M [--effort E] --handoff`, whose first
message says to coordinate the plan with the agentic-work skill, that the user
already approved it, and to start with `bkf plan status <name>` and launch the
next wave. The planning session then closes as [bkf launch](#bkf-launch)
describes. `--stay` leaves out `--handoff`: the planning session stays open, and
the output says the new session owns the plan. Approval always hands off, because
a coordinator that kept the planning context reached its first wave with a
median of 138k tokens of context, against about 40k for a fresh one.
When the launch fails, the plan stays approved and the command exits 1; running
it again only opens the coordinator.

**list.** One line per plan of this repository under both roots, sorted by name:
`<name>  <pending|running>  <N> unit(s)  <absolute path>`. With no plans it prints
nothing.

**status.** Reports one plan. With no name it takes the only plan of this repository;
it refuses with `no plan for <repo>` when there is none and with
`several plans for <repo>: <a>, <b>` when there are several. A name is looked up under
the running root first, then the pending root. A folder without `plan.md` or `briefs/`
is reported as it is.

Each unit folder in `units/` is read from its files only; `status` never runs git or
the gate:

- `begun`: the `base` file exists.
- `worktree`: the `worktree-checkout` file exists.
- `receipt`: `receipt/receipt.json` gives `pass` when its integer `red` is 0 and
  `fail` when it is above 0; `null` when the file is missing or unreadable. `pass`
  says the gate passed on the tree it ran on, not that the tree is still current.
- `round`: the highest numbered folder in `rounds/`, `0` when there is none.
- `verdict`: the stripped text of `rounds/<round>/verdict`, `null` when missing.
- `integrated`: the `pre-integration` file exists.
- `conflicts`: `conflicts.txt` exists and is not empty.

Plain output starts with `plan <name> (<state>) <path>`, then one line per unit,
`  <unit>: not begun` or the parts `round N` or `no round`, `verdict <v>` or
`review not recorded`, `receipt pass|fail` or `no receipt`, `worktree live`, and
`integrated` or `integrated with conflicts`, joined by `, `. A `## Resume` section of
`plan.md` follows as a blank line, `Resume:` and its text. A folder without `plan.md`
prints `no plan.md` in its place. `--json` prints one object with `name`, `state`,
`path`, `units` (each with the fields above), `resume`, which is `null` when there
is no Resume section, and `plan_stale`.

The coordinator must update `plan.md` after a change that moved the run on, so status
checks it against the unit folders. The counted changes are each unit's `pre-integration`
file and, for a unit without a `worktree-checkout` file, the `verdict` of its latest
round; a wave unit with a live worktree is still in its wave, so its verdict does not
count. The newest counted file's time is compared with `plan.md`'s. When `plan.md` is
older, the plain output ends with `warning: plan.md is older than the last unit change
(<unit>); update it with bkf plan resume`, where `<unit>` is the unit folder holding that
newest file, and `plan_stale` is `true`. Otherwise, including with no `plan.md` or no
counted file, `plan_stale` is `false` and nothing is added.

**decide.** Appends one line to `decisions.md` in the plan folder, the dated log of
every decision. The line is `- <YYYY-MM-DD>: <text>` with today's local date; with
`--rule <key>` it is `- <YYYY-MM-DD> [<key>]: <text>`, and with `--drop <key>` it is
`- <YYYY-MM-DD> [<key>] dropped: <text>`. When `decisions.md` does not exist it is
created with the heading `# Decisions: <name>` and a blank line first. The text is
stripped; it refuses when the stripped text is empty or still holds a newline.

`--rule` and `--drop` are mutually exclusive, and a usage error exits `2`. `<key>`
matches `[a-z0-9][a-z0-9-]*`; any other key refuses with `invalid key <key>: use
lowercase letters, digits and hyphens`.

`--rule <key>` sets the entry `- **<key>**: <text>` in the `## In force` section of
`plan.md`: the line of that key is replaced in place, or the entry is appended as the
section's last entry. `--drop <key>` removes the line of that key; when there is none
it refuses with `no rule <key> in force` and writes nothing. When `plan.md` has no
`## In force` section, one is created before `## Waves`, or before `## Resume` when
there is no `## Waves`, or at the end of the file when there is neither.

When `plan.md` still has a `## Decisions` section, `decide` moves it first: each line
of its body that is not blank and not a template placeholder is appended to
`decisions.md` in its order, and the whole section, heading and body, is removed from
`plan.md`. Every other byte of `plan.md` is kept. A later `decide` finds no such section
and moves nothing.

`decide` prints the absolute path of `decisions.md`, then, when it changed `plan.md`
(a rule set or dropped, or a migration), the absolute path of `plan.md`. After a
migration it ends with one more line giving the number of decisions moved (0 for a
placeholder-only section) and that `plan.md` now keeps only In force, to be set again
with `--rule <key>`.

**resume.** Replaces the whole body of the `## Resume` section with the text, which may
span several lines; it is stripped first and refuses when empty. The body ends at the
next `## ` heading or at the end of the file. When there is no `## Resume` section, one
is appended at the end of the file.

`resume` and the `## In force` writes of `decide` write their section in the same layout:
its heading, one blank line, its body, and one blank line before the next heading; a
last section ends with one newline. Lines that are only the template's italic
placeholder (stripped, they start and end with `_`) are dropped from the written
section. Every byte of `plan.md` outside that section is kept, and the file keeps its
permission bits; `decisions.md` keeps its permission bits too. `--plan <name>` picks the
plan as `status <name>` does, and without it the only plan of this repository is used.
`resume` prints the absolute path of `plan.md`. A plan without `plan.md` refuses.

**Exit statuses.** `0` on success; `1` when a subcommand refuses, with one line on
standard error starting `bkf plan: `; `2` for a usage error.

## bkf unit

`bkf unit` is the agentic-work unit driver ([bkf_unit.py](/bkf/tooling/bkf_unit.py) and [unit_launch.py](/bkf/tooling/unit_launch.py)),
with subcommands `begin`, `check`, `gate`,
`worktree`, `discard`, `verdict`, `launch` and `wave`. Each subcommand does what its one
line of `bkf unit --help` says. Exit codes: `0` pass, `1` back, `2` escalate, `3` error.
`--dir` defaults to `<plan>/units` for a brief in `<plan>/briefs/`. `verdict` records the
coordinator's decision on the latest round. `check` writes the round's diff, then uses a green gate receipt or runs the brief's gate, and stops: no reviewer process is started. Each subcommand's last output line is `next:`, the step to take. `bkf unit launch <agy|codex|claude> <brief>... [--dir DIR] [--unit NAME] [--model MODEL] [--effort EFFORT] [--fresh]`
launches a delegated `agy`, `codex` or `claude` implementer (Claude defaults to `haiku` at `medium` effort, the others to their own defaults; Claude runs with the bkfhand harness arguments and a sandboxed Bash) after `begin` or `worktree`; given several
briefs, it runs their agents in parallel, each in its own worktree, ends when all have, prints
`<unit>: exit <code>, launch <folder>` per unit and exits 1 when any agent failed (3 on an error). It records runs
under `<unit>/launches/<N>/`. When the agent's `events.jsonl` shows it was compacted during the launch (a Claude
`compact_boundary` event, an `agy` `checkpoint` step; Codex reports none), the launch output, the unit's line in a
wave and `status.log` add `compacted <N> time(s)`, with the largest context before compaction when Claude gives it,
and say the unit was probably too big, so the coordinator sizes the next units smaller. A `back` round resumes the agent session of the unit's previous launch and sends only a short continuation with the
problems, the gate receipt and the command bridge notes. It starts a new session with the brief instead when no earlier launch recorded a session for the same backend and checkout, when the resume fails before starting, or with `--fresh` (start a new agent session even on a back round). After the launch, when the brief has a gate, the agent exited 0 without a `BLOCKED:` line in its last message, and the gate receipt is not green (`red`, `stale` or `not run`), it runs **automatic rounds** before handing back: each is a launch of its own under `launches/<N>/`; the earlier ones resume the session with a short continuation that names the gate state, the last one starts a fresh session with the brief and an `## Earlier attempts` section. It stops at the first green receipt. `BKF_UNIT_AUTO_ROUNDS` sets how many (default 3, so two resumes and one fresh session; `0` turns them off); `status.log` marks them `auto (<state>)` or `auto fresh (<state>)`, and adds `gate still <state> after <K> automatic round(s)` when they run out. It appends prior `problems.md` on `back` retries, ends an agent that writes nothing for `BKF_AGENT_STALL_TIMEOUT` seconds (default 1200, while no bridge request runs) with exit 124 noted `stalled`, gives each gate command `PLAN_GATE_TIMEOUT` seconds (default 900), launches `codex` on the
account's service tier unless `PLAN_CODEX_TIER` names one (such as `fast`), reads the role guides from `PLAN_GUIDES`
when it is set instead of the skill's `roles/` folder, and sets up
`.plan-porteiro/ponte` for gates and the `bkf.json` bridge. Give brief paths as absolute paths, because
implementers run `gate` from their worktree. The flow itself is in the skill's
`conversation-run.md`. `bkf unit wave <brief>... [--dir DIR] [--name NAME]` integrates a passed wave of units into the current checkout in one call, writes the wave's brief and unit folder, and exits 0 when every unit integrated cleanly, 1 at the first unit with conflicts, or 3 when refused (a unit has no worktree from this checkout or its latest verdict is not `pass`) or on error. After a conflict stop, resolve the markers and rerun the `next:` command: the rerun reuses the same wave unit and integrates the rest without rewriting the brief.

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

`bkf release <environment>` approves a release in your own terminal. It takes
the commit of `main` that `origin/main` has, creates the annotated tag
`release/<environment>/<UTC time>` on it with `git tag -s`, verifies it with
`git verify-tag` and pushes only that tag to origin. The CI workflow runs the
environment's `run` command from that tag. A release leaves only through CI
because the code that reaches production is the signed commit, and secrets never
pass through this Mac.

```sh
bkf release <environment>
```

Before it asks anything, it refuses, with the fix on standard error, unless:

- the branch is `main`, with no changes to commit;
- `HEAD` equals `origin/main` after `git fetch origin main`;
- `bkf.json` at `HEAD` declares `release.version` `1` and
  `release.environments.<environment>.run` (the [`release` section](/bkf/tooling/bkf-json.md));
- git signs with an SSH key: `gpg.format` is `ssh` and `user.signingkey` is set.

It then shows the commit, the last `release/<environment>/*` tag, and the
commits and file changes since it, and asks for `y`. Anything else cancels. Without a
terminal on standard input it refuses, because an agent cannot approve a release.
It never runs the `run` command, reads secrets or contacts a service other than
the git origin.

A repository calls the reusable workflow `.github/workflows/release.yml` of this
repository from a workflow that runs on a push of a tag `release/**`. It pins the
workflow by commit SHA, grants the calling job `permissions: id-token: write` and
`contents: write`, and passes the `identity-id` and `project-id` inputs. The `run`
command gets the whole history and a `GITHUB_TOKEN` that may push tags, so it
can tag what it published; the checkout keeps no credential, so a push passes
the token itself. The
environment named in the tag is the Infisical environment the secrets come from.
The workflow accepts only a tag signed by a key in its signer list; the key there
lives in the Secure Enclave and signs only with Touch ID, so no process on the Mac
approves a release without a finger.

Exit status: `0` when the tag is pushed, `1` when the answer was not `y` (nothing
was created), `2` when it refuses or a git step fails.

## bkf launch

`bkf launch` opens an interactive Claude, Codex, or agy session in tmux: in `--dir`, or in
a new git worktree of it, with a first message. The skills start their sessions through
it; it can also be run by hand.

```sh
bkf launch <claude|codex|agy> --dir D [--prompt-file F|-] [--mode free|implement|talk] [--role implementer|reviewer] [--other TEXT] [--title T] [--model M] [--effort E] [--name N] [--permission-mode P] [--remote-control] [--window W] [--worktree none|new] [--delegated] [--size COLSxROWS] [--no-attach] [--json] [--handoff]
bkf launch --session-name --dir D
```

**Request.** Checked before anything is written. The agent must be `claude`,
`codex`, or `agy` and on `PATH`. `--name` and `--permission-mode` are claude
only. `--remote-control` is supported for `claude` and `agy`, takes no value,
and adds that flag to the agent's command. `--dir` is a folder, and `--prompt-file` exists when it is a path.
`--role` needs `--other`. `--mode`, `--role` and `--other` are rejected with
`--session-name`, which takes only `--dir`. Usage errors exit 2.

**Prompt.** Without `--mode`, `--role` or `--other`, the prompt is the
`--prompt-file` text as it is: a path is used as an absolute path, and standard
input is saved to a new temporary file that is kept. Without `--prompt-file` the
session starts with no first message.

When the caller is in tmux (`TMUX` and `TMUX_PANE` set to a pane `bkf send`
accepts) and there is a prompt, the prompt ends with one more paragraph, written
to a new temporary file (the `--prompt-file` is never changed; the title is
computed without the paragraph): `Reply to the session that opened this one
with: bkf send --to %N - (the text on standard input)`, where `%N` is the
caller's pane. It applies to the composed prompt too. The session can then answer
the caller with `bkf send`. Without a prompt, or with `--handoff`, nothing is added.

With any of the three, the prompt is composed and always written to a new
temporary file, which the session reads. The composed text is the format of the
Agentic app's `TaskPrompt`:

- the text is the prompt file (or standard input) text, trimmed; when `--title`
  is given and the text's first line, trimmed, equals it, that line is dropped;
- the sections, joined by one blank line and ending in one newline, are:
  `<prefix>Task: <title>` when `--title` is given; the text when it is not empty
  (without `--title` the prefix goes before its first line); and the role line;
- the prefix is empty for `--mode free` (the default), `w: ` for `implement`, and
  `t: ` for `talk`;
- the role line is `Review: no separate review was requested.` without `--other`;
  `Reviewer: <other>, independent of this session.` for the implementer (the
  default `--role`); and `You are the reviewer. Implementer: <other>: send the
  implementation to it and review its result.` for the reviewer;
- without `--title` and without text the launch is a usage error,
  `nothing to compose: give --title or a prompt`.

**Worktree.** `--worktree none` (the default) runs the session in `--dir`. `new`
runs it in a new git worktree of `--dir`'s repository, named by the first of
`--title`, `--window`, `--name`, the first non-empty line of the prompt cut to 80
characters, or `session`. `new` outside a git repository is refused.

**Preparation.** A session folder (the worktree, or `--dir`) that declares a
preparation in its repository's [`bkf.json`](/bkf/tooling/bkf-json.md) at `HEAD` (see
[bkf prepare](#bkf-prepare)) gets the window's command
`trap : INT; <python> bkf_cli.py prepare --dir DIR;` before the agent, so the
window runs the preparation first. A file that is invalid counts as declared, so
that the window shows the error. The launch writes the folder's `notice.md` as
pending before the window opens, so a window killed during the preparation leaves
one. The launch does not wait for the preparation. `BKF_PREPARE_TIMEOUT`, when the
launch's environment has it, is passed to the window. When the agent starts, the
window's shell adds the notice to the first message if the file exists: after the
prompt and a blank line, or alone without a prompt. The shell reads the file, so
the notice text is never evaluated. Text typed into the window while the
preparation runs reaches the agent only when it opens, or is lost.

**Command.** Claude: `bkf hand [--name N] [--permission-mode P] [--remote-control] [--model M] [--effort E] "$(cat '<prompt>')"`.
Codex: `codex [-m M] [-c 'model_reasoning_effort="E"'] "$(cat '<prompt>')"`.
agy: `agy [--remote-control] [--model M] [--effort E] -i="$(cat '<prompt>')"`.
Each value is shell-quoted. The prompt is expanded by the window's shell, because a
typed line of tens of KB overflows the terminal.

**Window.** `session_tmux.open_window`, named by `--window` (else `--title`, else the
tmux default), with `BKF_STATE_DIR` when the caller has it set, `BKF_DELEGATED=1`
with `--delegated`, and for `agy` `AGY_CLI_AUTO_COMPACT_OVERRIDE` (from the caller's
environment when set, else `<compact_percent>%` from `~/.agent-hooks/context.json`). `--size` sizes a new session. The placement rules are those of
`session_tmux.py`: inside tmux, the window goes into the caller's session, grouped
with the windows of the same repository (right after the caller's window when the
working directory is in its repository, else right after the last window of that
repository, else at the end). Outside tmux, the window goes right after the last
window of the repository in the session that already holds such windows (a
worktree of the repository counts; the session with the most attached clients
wins, then the first by name, and only sessions with names tmux accepts as targets
count). With no such window, the repository's session is used, created when
missing. A terminal attaches to the session: iTerm2 gets `tmux -CC attach`,
Terminal.app `tmux attach`. Elsewhere, or with `--no-attach`, the output says how
to attach. `BKF_TMUX_SOCKET` makes every tmux call use a named server: the tests
use it and never touch the user's server.

**Output.** Plain: `<session>:<window id>`, then `attach with: tmux attach -t =<session>`
when no terminal shows the session. With `--json`, one object:
`{"session", "window", "pane", "worktree", "branch", "needs_attach", "caller_closes"}`, where `worktree` and
`branch` are null without `--worktree new`, and `pane` is the new window's pane id
(such as `%9`, from `session_tmux.pane_of_window`), or null when tmux cannot say it.
`caller_closes` is null without `--handoff`, else whether the caller's pane closes;
the `handoff:` line is then left out.

**Handoff.** `--handoff` says the new session continues the caller's task, so
the caller closes. After the window opens, when the caller is a Claude Code
session (`CLAUDECODE` set) in a tmux pane, the launch has the tmux server kill
that pane 3 seconds later (`run-shell -b -d 3 -C 'kill-pane -t %N'`), so the
command returns first. A person running it from their own shell, or a Codex or
agy session, is not recognised and keeps its pane: nothing must close a shell the
user typed into. The plain output ends with a `handoff:` line that says whether
the session closes and tells the agent to end its turn without a message.
[bkf plan approve](#bkf-plan) and the `handoff` skill are its callers: a handoff
has this one implementation.

**Session name.** `--session-name --dir D` prints the tmux session that the
placement above uses for `D` (the session holding the repository's windows, else
its repository session) and launches nothing. A caller can use it to bring
that session's iTerm2 window forward before a launch.

**Failure.** A refusal, or a failing step (worktree, window), prints one
`bkf launch: ` line on standard error and exits 1. A worktree already created is kept.

## bkf context

`bkf context hold [+N|off]` moves the automatic compaction of the Claude Code session it runs in,
found by `CLAUDE_CODE_SESSION_ID`, so the user runs it as `! bkf context hold` in that session.
`+N` (default `+5`) sets the session's compaction to `compact_percent + N` and its warning to
`warn_percent + N`; `off` removes the hold, so a session already past the configured point compacts on
its next turn. Claude Code still compacts when a request no longer fits the window. Compaction clears the
hold. Outside a Claude Code session it exits 1.

## bkf send

`bkf send` delivers a message into another agent session's tmux pane, as if the user had typed it.
Skills and sessions use it to tell or ask another session something.

```sh
bkf send --to TARGET (TEXT | --file F | -)
```

**Target.** `TARGET` is a pane (`%N`) or a window (`@N`); a window means its active pane. A
target that is not one of these exits 2.

**Message.** Give exactly one of `TEXT`, `--file F` or `-` (standard input); none or several
exit 2. Trailing newlines are stripped. A message that is empty after that, or that holds a
control character other than newline and tab, exits 2. An `ESC` is refused because it could end
the bracketed paste early and type the rest.

**Refusals.** Checked before anything is pasted; each exits 1 with one `bkf send:` line on
standard error:

- the target is unknown to tmux;
- the target is the sender's own pane;
- the pane is dead or in a tmux mode (copy or choose);
- no agent session with the BKF hooks runs in the pane;
- the session is waiting on a dialog.

The pane's state comes from the `pane` hook, which records each tmux pane an agent session runs
in and whether it shows a dialog. agy reports no dialogs, so a send can land in an agy dialog.

**Delivery.** The text goes to a tmux buffer and is pasted with bracketed paste, then Enter is
sent after a short delay; it never goes through `send-keys`. Text already typed in the target's prompt is not cleared: the message joins it and both are submitted together. A failing tmux step exits 1 with
`bkf send: tmux <step> failed: ...`. Success prints `sent to %N` and exits 0.

**Reply line.** When the sender runs in tmux, the message ends with a blank line and
`If a reply is needed: bkf send --to %<sender pane> - (the text on standard input)`, so the target
can answer when the message asks for an answer, without reading it as an order to reply. The reply line is added only when the target is on the same tmux server as the sender.

**Exit status.** `0` sent. `1` refused or a tmux step failed. `2` usage: a bad target, a bad message source (none or several, or an unreadable file), or an empty or control-character message.

## bkf prune

`bkf prune` lists what it would delete; `bkf prune --write` deletes it. Both run the same
plan, so the preview and the write delete the same set. A local branch is a candidate when it
is merged into the default branch and, if a worktree has it checked out, that worktree has no
uncommitted or untracked changes. The worktree is removed with `git worktree remove` and the
branch with a compare-and-delete on the tip the preview saw; a branch that moved since the
preview is kept. A branch whose reflog holds only its creation, such as a fresh session
worktree, is kept with `no commit of its own yet`.

Never deleted: the default branch, the branch checked out in the current worktree, the branch
checked out in the main checkout, a branch with a dirty or unreadable worktree, and remote
branches. A branch whose tip is not an ancestor of the default branch (a squash or rebase
merge) counts as merged only when `gh pr list --state merged --head <branch> --json headRefOid`
returns that tip. Without gh, or when gh fails, the branch is kept and listed under
`unknown merge status`. Exit `0` on success, `1` when a `--write` step was refused by git, `2` when
run outside a repository or when no default branch can be found.

## bkf hand

`bkf hand [claude arguments...]` replaces the process with `claude`, started with the bkfhand
harness: the system prompt in [system.md](/bkfhand/system.md) followed by an index of the
skills under `~/.claude/skills` and `<cwd>/.claude/skills` (those with
`disable-model-invocation: true` are left out), `--tools Bash,Read`, `--strict-mcp-config`, and
settings that turn off git instructions and commit or PR attribution and disable the plugins
enabled in the user's `settings.json`. Every argument after `hand` goes to `claude` unchanged,
`--help` included. The harness sets `CLAUDE_CODE_DISABLE_AUTO_MEMORY`, `DISABLE_AUTOUPDATER`,
`DISABLE_ERROR_REPORTING` and `DISABLE_TELEMETRY` to `1`; it leaves Claude Code's feature flags on,
because Remote Control needs them. [bkfhand](/bkfhand/bkfhand) runs `bkf hand "$@"`.
The module is [claude_harness.py](/bkf/tooling/claude_harness.py).

**Failure.** Without `claude` on the path it prints `bkf hand: claude is not on PATH` on
standard error and exits 127.
