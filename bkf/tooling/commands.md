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
| Open, show or install the app the user asks to see | [bkf open](#bkf-open) |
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
| Run the single test files you are writing | [bkf test](#bkf-test) |
| Prove that nothing on disk is worth stealing and that dependencies and workflows are safe | [bkf security](#bkf-security) |
| Open an agent session in tmux with a composed prompt | [bkf launch](#bkf-launch) |
| Create, approve, list or report agentic-work plans, log their decisions, set or drop the rules in force, set their Models, write their Resume, and hand a running plan to a fresh coordinator | [bkf plan](#bkf-plan) |
| Queue a session's branch to land on the target, one at a time | [bkf merge](#bkf-merge) |
| Approve and push the signed release tag of an environment | [bkf release](#bkf-release) |
| Begin, gate, check and record the units of an agentic-work run; a wave integrates them | [bkf unit](#bkf-unit) |
| Start Claude Code with the bkfhand harness | [bkf hand](#bkf-hand) |
| Give one session more context before automatic compaction | [bkf context](#bkf-context) |
| Send a message into another agent session's tmux pane, as if the user typed it | [bkf send](#bkf-send) |
| Delete merged branches and their clean worktrees, after a preview | [bkf prune](#bkf-prune) |
| Archive Claude Code sessions and typed prompts | [bkf insights](#bkf-insights) |

## Install

The install runs in compat editable mode, so a new module in `bkf/tooling` needs no
reinstall. A new dependency or command entry point does; see [INSTALL.md](/INSTALL.md).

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

`bkf comments` exists to keep code self-explanatory: comments that explain code
belong in the code's names, structure, types or tests, while comments forced by
outside requirements and directives read by tools must remain possible.

Only comments serving one of these purposes are allowed:

1. A shebang.
2. A license notice.
3. A tool directive, such as an ignore, lint, type, coverage, formatting,
   language-version or bundler directive. The rule is strict because a comment
   that merely mentions a tool does not configure it. Exact forms are in code.
4. A link.
5. `ext:` followed by text: behavior forced by something outside the repository.
6. A module docstring, when the file reads `__doc__` in code.
7. A PEP 723 script block.

**Merge driver.** The merge driver lets branches started before a comment
cleanup merge without conflicts caused only by comments. Set it up in the
repository's shared git configuration and attributes, and remove it when the
last old branch has landed. Attributes choose files because the working tree
may still hold old settings. Run both commands:

```sh
git config merge.bkf-comments.driver 'bkf comments --merge-driver %O %A %B %P %L'
printf '%s\n' '*.ts merge=bkf-comments' '<skipped glob> merge=text' >> "$(git rev-parse --git-common-dir)/info/attributes"
```

Put skipped globs after the language rule because later attributes win. After
the merge, run `bkf comments --fix` to clean comments in files changed only by
the branch.

**Enforcement.** Enforcement is off until explicitly turned on. Turning it on
makes `bkf merge verify`, the `comments` hook and the `Stop` hook of the `check`
group block on disallowed comments; see [`bkf merge`](#bkf-merge) and
[`bkf hooks`](#bkf-hooks).

**Fix.** `bkf comments --fix` removes disallowed comments. It leaves a file
untouched when it cannot prove that removing comments preserves the program's
meaning and structure; uncertain fixes must not silently change behavior.

## bkf check

`bkf check` runs the tests and checks the current work needs, so an agent does
not choose them. It also runs the [security](#bkf-security) checks every
repository gets, including checks of files git ignores.
Inside a launched unit's sandbox it refuses and runs nothing, because the sandbox
blocks what tests need and a gate run there leaves no receipt: the unit runs
`.plan-porteiro/ponte gate`.

| When | Command |
| --- | --- |
| While you write a test, where `check` is version 2 | [`bkf test FILE...`](#bkf-test) |
| In the middle of the work | `bkf check --fast` |
| When the work is finished | `bkf check` |
| At a commit | `bkf check --commit`, called by the repository's pre-commit hook |
| Before a land | nothing: [`bkf merge verify`](#bkf-merge) runs it |
| In CI and before a release | `bkf check --all` |

A step declared [`ci`](/bkf/tooling/bkf-json.md#check-version-2) runs only with `--all` or when named, so
`bkf check`, `--fast`, `--commit` and `bkf merge verify` leave it out.

Where `check` is version 1, run the test file you are writing by hand: it needs no
`bkf check`.

**What runs.** A step is left alone when it is unchanged since the base or
already passed on the same content. A pass depends on the step's `name` and `run`,
its inputs, the files no step declares and the `tools` (for a step with a
[`kind`](/bkf/tooling/bkf-json.md#check-version-2), also on the kind's `run`, `dir` and files), so one made by `--fast`
serves the full check too. The exception is a step that declares
[`changed`](/bkf/tooling/bkf-json.md#check-step-changed-files): its `--fast` pass
serves only later `--fast` runs with the same list of changed files. `bkf check
STEP...` follows the same rules for the steps named; `--again` with them runs them
anyway, and `--all` runs every step.

**What it cannot know.** A step that reads a file it does not declare can be
skipped when that file changes. When a changed file belongs to no step and no
`ignore` entry, every step runs, except as `ci` and `--fast` leave steps out, and the file is named; when it belongs to another
step, nothing can tell, and the `--all` run in CI is what catches it, except for a
step CI skips because its `requires` program is not there. A repository with
submodules cannot be checked because changes inside a submodule are not seen.

**Weight and order.** Each step may declare `cores`, `memory_gib` and `lock` (see
[the keys](/bkf/tooling/bkf-json.md#check-step-weight)), because a step that runs 18 workers and a lint step
should not weigh the same. Steps start in this order: slow first, then the declared
order. For each step `bkf check` takes its lock, then its cores, then starts the process
and its timer, so waiting never counts against `timeout`. A step whose lock is held, by
this check or another, is passed over and the next startable step goes. A step that
finds fewer than its `min` cores free keeps its place: later steps do not take cores
before it. The waiting line names what the step waits for. Cores are one slot per core of
the machine, shared by every check on it; a step takes as many free slots as there are up
to its `max`, counted and taken under one machine-wide lock so two checks never each hold
part of what they need. A check still runs at most as many steps at once as
`default_jobs()` allows. Each step gets `BKF_CORES`, the number of cores it took.

**Machine broker.** When a broker is configured, it decides each step's cores instead of
the slots above. bkf names no broker: it runs the command in `BKF_BROKER` (split like a
shell line), else the first non-empty line of `$XDG_CONFIG_HOME/bkf/broker` (default
`~/.config/bkf/broker`); with neither, the slots apply. After a step has its lock, bkf runs

```
<broker> --cores MIN:MAX --memory GIB --class C --session ROOT --name REPO/STEP
```

with stdin and stdout pipes and the broker's stderr passed on to the check's output. `C` is
`unit` when `BKF_DELEGATED` is set, else `interactive`; `ROOT` is the checkout root, or the plan folder for a plan unit's worktree, so the units of a
plan take their turns as one session; `REPO`
is the repository's folder name; `MIN:MAX` and `GIB` are the step's `cores` and `memory_gib`.
The broker waits until the machine has room, then prints one JSON line,
`{"cores": N, "memory_gib": N, "inherited": bool, "env": {...}}`, and keeps the place until
its stdin ends. bkf starts the step with `env` added to its environment and `BKF_CORES=N`;
the step's `timeout` counts from then. However the step ends (it passes, fails, times out
or the check is interrupted), bkf closes the broker's stdin and waits a few seconds for it
to exit, then kills it. A check has at most `default_jobs()` requests in flight, waiting or
granted, each for a step whose lock it holds; a granted step starts as its line arrives,
and a step waiting for the broker is announced as waiting for the machine. `waited` in the
history includes that wait.

If the broker cannot start, or exits or prints something else before its line, bkf prints
one note with the broker, the reason and the broker's last line on stderr, and runs the
remaining steps of this check on its own slots. The usual cause is a sandbox that cannot write the
broker's queue. A broker that exits after granting does not affect its step. The gate commands of
`bkf unit` run with `BKF_DELEGATED=1`, so their steps ask as units.

**History.** Each step's result line shows `waited` (seconds from its turn until its
process started) and the cores it took, as in `ok         db (95s, waited 12s, 8 cores)`.
The history also keeps, for each check that ran a step, its mode (`fast` for `--fast`,
`full` for a bare check and `bkf merge verify`, `all`, `steps` for named steps, `commit`),
its steps and its run time: the time during which at least one step was running, so steps
that run together count once and waits do not count.

**Times and budgets.** `bkf check --times` shows each step's runs and medians. With
[check version 2](/bkf/tooling/bkf-json.md#check-version-2) it also shows the median run
time of the last 50 checks of each mode, with the budget beside `fast` and `full`, and
names each step whose median is above the budget of its level. A `slow` step is judged
against `budgets.full` by its runs in `full` checks, and one that is neither `slow` nor
`ci` against `budgets.fast` by its runs in `fast` checks; a step with no such run is not
judged. The budgets are the
repository's and this report is how it keeps them: split such a step, make it faster, or
move it down a level (`slow`, `ci`). A check prints nothing about budgets when it ends.

**Preparation.** When the tree's `worktree` section declares `inputs` and the tree has a record from its last
[bkf prepare](#bkf-prepare), `bkf check` first runs the `worktree.prepare` commands again if an input changed or the
last preparation did not finish. If preparation fails, resolve it with `bkf
prepare` or rerun `bkf check` before relying on the checks.

## bkf test

`bkf test FILE...` runs the test files an agent is writing. It exists so that there
is one command for the single test files of every stack, one that cannot run a
suite: it takes files, never folders, and no more than the repository's
[`tests.max_files`](/bkf/tooling/bkf-json.md#check-version-2). A whole kind is
`bkf check STEP`, a step that declares that
[`kind`](/bkf/tooling/bkf-json.md#check-version-2) and so runs the same line.

Inside a launched unit's sandbox it refuses and runs nothing, because the sandbox
blocks what tests need: the unit runs `.plan-porteiro/ponte bkf test FILE...`.

It does not ask the queue or the [machine broker](#bkf-check) for cores and sets no
worker count, so each kind's `run` command limits its own.

## bkf security

`bkf security` exists to establish what makes a repository safe to hand to an agent: that
nothing in its folder is worth stealing, so reading a file costs nothing, rather
than forbidding the reading. It also proves that dependencies and workflows
cannot bring in code nobody chose. Every repository gets it, through `bkf check`
and so through `bkf merge verify`, without declaring anything.

Without `--all`, only findings introduced by the branch and findings on disk
count; findings already on the target branch are treated as pre-existing. CI and
releases use `--all`. The vulnerability list is downloaded to the [state
folder](/INSTALL.md), so package names never leave the machine.

Security tools use bkf's own settings, not the repository's, so a repository
cannot weaken the checks it receives. The only ways to accept a finding are
`security.accepted` and, for gitleaks, `.gitleaksignore`.

What it cannot see: a credential declared `public` that does not have the shape
of a known credential, files outside the repository folder, vulnerabilities of
packages in a `deno.lock`, which osv-scanner cannot read, and `npx` without
`-y`, `bunx` and `npm exec`, which run a local tool as often as they download
one. The unpinned-run check searches text in every file except `*.md` and
lockfiles, without deciding whether it runs. It cannot see a command built by
concatenation or whose runner or package is in a variable. A mention that does
not run is still a finding and can be accepted in `security.accepted`.

## bkf visual

`bkf visual` lets an agent show a visible change as before and after images,
including a report that a person can inspect. `bkf help visual` holds the
procedure, and each step prints the next one.
The repository declares how its screens are captured. A breaking change to
existing declarations raises the declaration version, so an older command
refuses them instead of misreading them.

There is no anti-aliasing exclusion because captures from the same renderer
rarely differ on glyph edges.

## bkf open

`bkf open` exists because agents guessed among several ways to show the app in
each repository, such as a dev script, a session tool, a test server or a copied
install script, and often chose a dead one or one that showed another checkout.
The repository therefore declares one way per target.
A server is reused per checkout, because a second instance took a port or showed
the wrong checkout. bkf stops only the servers it started. The browser opens once,
in the background, because the user asked not to have tabs or windows thrown in
front of them.

## bkf skills

`bkf skills` keeps the skill catalog and injected module text current. After changing a skill or a module it injects, run `bkf skills --write`,
following the skill-authoring procedure.

A user-invoked skill sets both invocation markers. Skills in
`AGENT_INVOKED_SKILLS` are exempt because a hook or another skill tells an agent
to follow them; they keep the Codex marker alone.

## bkf log

`bkf log` exists so agents can record user ideas and feedback in the owning
bundle; [bkf/AGENTS.md](/bkf/AGENTS.md) says when each belongs and what an entry
must preserve. Follow that document when deciding whether to log.

## bkf orient

`bkf orient` exists to put the bundle's document maps and standing agent
instructions in session context. The document rule lives here because sessions
that write documents rarely open the `repo-maintenance` skill, and a copy in
each repository goes stale one repository at a time. The full rule remains in
that skill; [document_rule.txt](/bkf/tooling/document_rule.txt) summarizes it.

The worktree instruction stays in orientation so agents work and commit in the
plan unit's worktree rather than create another. The landing instruction stays
because agents not told that bkf lands the work use git directly and rebase;
[landing_rule.txt](/bkf/tooling/landing_rule.txt) states the rule.

`bkf hooks install` registers the orient hook, so a manual `.claude/settings.json`
snippet would duplicate the installation procedure in [bkf hooks](#bkf-hooks)
and [INSTALL.md](/INSTALL.md).

## bkf hooks

- **modes** controls implement and talk prompts. Every mode denies `git stash` except `list` and `show`, because the checkout is shared and a stash moves other agents’ uncommitted changes; the user can still run it with `!`. Every mode also denies `git rebase` except `--abort` and `--quit`, and `git pull` with `--rebase` or `-r`, because work lands with `bkf merge`; the user can still run those with `!`. Talk mode (`t:`) allows only commands it can show are read-only.
- **orient** gives agents the bundle orientation. Subagents get only the document rule because they receive no session-start orientation.
- **rules** supplies standing instructions. The hook never fails a session; the default rules file is copied only when missing and is never overwritten. Lines marked for interactive use are left out of delegated agents.
- **pane** records the pane state that `bkf send` checks before it delivers.
- **merge** renews the lease of the queue entry that holds the merge turn. It renews for every session, prints nothing, and swallows its errors.
- **check** validates work at the end of a session. The Stop hook blocks at most once per session, so an error the agent cannot fix cannot trap it; a warning or incomplete validation does not block. Two sessions in one repository at the same moment are not told apart (accepted gap). The background-command rule exists because a command moved to the background when its Bash timeout ran out would leave the session idle.
- **log** records ideas and feedback from prompts. A failed `i:` or `f:` entry still stops the prompt, so the entry is not lost. An entry is never written to a guessed file: with no single target, nothing is written.
- **guard** protects costly reads and enforces command boundaries. The first whole-file read of a large navigated document is denied and the second is allowed, because reading the whole document costs more. A wave is one `bkf unit launch` call with every brief, so the briefs of one wave stay together; launchers started in the foreground or backgrounded by hand are denied because the session cannot show their state, and a second launch with the same agent, model and effort within 3 seconds is denied as a split wave. The hook asks the user before a git command that discards work; approval is the user’s request, while `branch -d` and `worktree remove` without force pass because git refuses what is not merged or is dirty. `branch -D` and `worktree remove --force` also pass when every branch named, or the worktree’s commit, is already in the default branch and the worktree has no uncommitted file, because the user decided that asking for that formality only trained approval by reflex; a command whose directory or target the guard cannot follow still asks. A delegated agent (`BKF_DELEGATED`) may not change the merge queue because the main agent merges; `bkf merge status` stays allowed. A background command needs its own time limit because a hang leaves the session idle until the user returns; a `&` that backgrounds a job by hand is denied because the job is invisible and outlives the call. In a repository whose `check` is version 2, a test runner or a declared step or test kind script run by hand is denied, because it leaves no proof that `bkf` can reuse. Waiting by polling is denied too, in every repository:
  - a `sleep` over 30 seconds, because a command run in the background wakes the session when it exits;
  - a loop that reads the load average, because waiting for a quiet machine holds the session while nothing advances.
- **audit** audits the repository on a `bkf:` prompt. The prompt still reaches the agent, and the audit changes nothing in the repository.
- **tabname** names interactive sessions in tmux. A name the user chose is kept; a number for a session is free again when the session ends.
- **context** warns once per compaction cycle to write a continuation note and, for a plan coordinator, to update the plan. It names no skill: a second warning made agents rewrite the note, and a named skill made them reread it each cycle. The continuation survives compaction. The `PreCompact` hook holds automatic compaction while a session's hold (`bkf context hold`) is below its new limit; manual `/compact` is never blocked. A configured window smaller than the sessions' real window makes every session look full. A mission session is reminded to keep following the mission skill.
- **comments** checks edits against comment enforcement. The hook does nothing while enforcement is off and never fails the host; the edit stands and the agent is told, and the repository does not land while a disallowed comment remains.

`install` previews by default; `--write` applies the installation. The script is copied rather than linked, so hooks survive a moved checkout. Other tools’ entries and other settings are kept, and an unreadable file stops the command before anything is written. Hook failures exit 0. A probe checks the installed command itself, so a stale copy that cannot answer is reported as broken. There is no uninstall: remove the entries by hand. Codex asks for a one-time review of new hooks; run `/hooks` in Codex after the first install. A full install also removes the `bkf hooks run task` and `bkf hooks run place` entries of earlier versions.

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

Unit state is read from the unit folders rather than copied into `plan.md`, so the two never disagree.
There are two views of a plan because they serve different readers: the agent needs each unit's state and the Resume section to act, so `status` gives those; the user needs how far the plan is and what runs for how long, so `progress` gives that. Each view leaves out what the other needs.
Approval hands the plan to a new coordinator session rather than keeping the planning context: a coordinator that kept it reached its first wave with a median of 138k tokens of context, against about 40k for a fresh one. `--stay` keeps the planning session open instead. `--here` opens no session and leaves the plan with this one, for a coordinator launched with an approved brief and no planning context to drop.
A rule and the sections Models, In force, Waves and Resume have size limits, because a fresh coordinator reads them and agents did not drop rules or trim sections when only asked to. They are checked at every write that adds to `plan.md`, whichever section it touches, because Waves is edited by hand and only a later write can hold it. In running plans `plan.md` reached 35-48k characters, In force 21-23k with 7 drops in 152 decisions and superseded rules left side by side, Resume grew into a timestamped diary of 5.6k, and Waves kept the detail of closed waves (7-11k). The limits refuse rather than warn for the same reason, and a refusal loses nothing, since the full text of every decision stays in `decisions.md`. `status` lists only the units not done because a long run printed every integrated unit: 13k characters for 72 of them.
The models of a plan are the user's choice, so they live in their own section, Models, and not in In force. `bkf plan models` writes that section: its first line is the coordinator's model and effort, then the models of the units. Plans that kept them as rules left superseded versions side by side. `bkf unit launch` refuses a unit of a plan whose Models is empty, so an agent never picks the models alone; it does not check which model a launch uses, since that is the user's choice. `bkf plan approve` takes the coordinator's model and effort from Models unless `--model` overrides them.
A coordinator whose session holds much context should hand over at a wave boundary. Every later call rereads that context, and compaction keeps only what it chooses, while a fresh coordinator starts from plan.md and Resume, at about 40k tokens. Since a cached token reread costs about a tenth of one written once, a session carrying a few tens of thousands of tokens more than a fresh one already costs more over a wave than opening one, so the threshold sits near twice a fresh start. `bkf plan resume` says when the session holds more than that and names `bkf plan handoff`. `bkf plan handoff` refuses when plan.md is older than the last unit change, so it runs after Resume is written at the end of the wave. It opens the next coordinator with the Models coordinator line and closes this session.


## bkf unit

When a unit's gate is not green, the launch call takes it back to its agent for another round. Automatic rounds exist to give an implementer a chance to resolve a failed gate before handing the unit back to the coordinator. A back round resumes the agent session that has the unit's context; start a fresh session when that context is the cause of the failure.

Unit agents run in a sandbox that may write the homelab queue (`~/.homelab/queue`) when `~/.homelab/machine` exists, so their heavy calls can queue for a homelab place like any other session's.

**Version 2 repositories.** When [`check`](/bkf/tooling/bkf-json.md#check-version-2)
is version 2 at a unit's base, the unit verifies only through bkf, so that it
cannot run a suite its own way. Its gate is `bkf check --fast`, added when the
brief omits it, plus only these lines: `bkf check STEP...` naming steps declared
`slow` or `ci`, and `bkf test FILE...` with paths from the repository root. `bkf
unit` refuses any other line before anything runs. Its bridge needs no `bridge`
section and runs only `gate` and `bkf test FILE...`, the latter only while
`check.tests` matches the base's; a `bridge` that lists pnpm scripts is refused at
launch, so set it to `{"off": "..."}`.

Give brief paths as absolute paths, because implementers run the gate from their worktree. The flow itself is in the [agentic-work conversation procedure](/agent-skills/skills/agentic-work/conversation-run.md).

## bkf merge

The merge queue lands the finished branches of a repository on a target
branch, one session at a time, so each session merges the target as it is at
its turn and tests that result. A session lands its branch with the bare
form, which runs the whole flow; the subcommands are its steps. This section
owns the queue's rules.

**One queue per target.** Each repository has one queue for each target
branch, with its own turn: a landing on one target neither waits for nor
blocks a landing on another. `--target` picks the queue. Without it, a branch
that is in a queue continues there, so later steps need no `--target`; a
branch in no queue uses the default target (origin's HEAD, else `main` or
`master`). A branch in the queues of two targets is refused until `--target`
names one. A queue file from an older bkf, kept per repository, moves to the
queue of its stored target on the first command that changes it.

**The way to land.** Run `bkf merge` with no subcommand from the session's
worktree. Follow this procedure:

1. Commit the session's work before running the flow. It joins the queue or
   continues its existing place, then waits for its turn.
2. Resolve a merge conflict, commit the resolution, and run `bkf merge` again.
3. Verify before landing. If a check fails, the turn is given up; fix the failure,
   commit, and run `bkf merge` again.
4. If the target moves before land, merge it into the branch and verify again.
5. Use `--close` only when the worktree and branch should be removed after land.

The queue serializes sessions so each branch incorporates the target at its turn.
It lands with a merge commit, not a rebase, and `land` only fast-forwards the
target. Landing deletes nothing; the worktree and branch are removed only with
`--close`. Verify holds the turn while `worktree.prepare` runs again; this is
accepted, not solved. Delegated agents do not change the queue; the main agent
merges. `status` changes nothing. A holder that stops calling loses the turn, so
a dead session cannot block the queue.

**Verify and land.** `verify` and `land` run from the entry's own worktree. A
refusal during verify keeps the turn; a failed check gives it up. `land` requires
a successful verify of the current branch and target, and the target must be an
ancestor of the branch. A refusal keeps the turn.

**Take-out.** When the entry is gone while a session is in the merge flow, the
session uses the branch's last queue event to decide what to do:

- A `left` event (the owner's take-out, or the session's own `leave`): the
  session stops the merge flow, does not run `land` and does not re-enter the
  queue on its own, and goes on with its work or waits for the owner. Otherwise
  it re-enters only when the owner asks again.
- A `landed` event: the branch already landed, so there is nothing to land and
  the session does not enter again.
- A recovery event (`lock-recovered`, `dropped-dormant`, `failed`), or no event:
  the queue removed the entry, not the owner. The output gives the reason and
  says the session may run `bkf merge enter` again, which joins the back of the
  queue. This includes the `failed` event of the session's own `bkf merge fail`.

The re-entry after a land is the session's planned step, not a take-out.

**Recovery.** A holder that stops calling loses its turn, and an inactive
waiter loses its place; a dead session must not block the queue. `status` reports
what recovery would do without changing the queue.

**Status.** Read-only: it never changes a queue. It lists every queue, each
with its repository and target; `--repo` and `--worktree` keep the queues of
one repository. With `--json`, the status field names are a contract for the app.

## bkf release

A release leaves only through CI because the signed commit is what reaches
production, and secrets never pass through this Mac. An agent cannot approve a
release; run it in your own terminal. The workflow trusted signing key must
match the release key fingerprint; the key lives in the Secure Enclave and
requires Touch ID, so a process on this Mac cannot approve a release on its own.

Every check runs in the job that receives the secrets, before any step that reads
them: a re-run of failed jobs reuses the outputs of the jobs it does not re-run, so
a check in another job would not run again.

The signature protects the secrets only if each environment's Infisical identity
accepts tokens from this workflow alone. Use one identity per environment, with
access to that environment only, bound to these claims:

| Claim | Value |
| --- | --- |
| `iss` | `https://token.actions.githubusercontent.com` |
| `aud` | `https://github.com/<owner>` |
| `sub` | `repo:<owner>/<repository>:ref:refs/tags/release/<environment>/*`; a customized subject, or GitHub's subject format with owner and repository IDs, changes the prefix |
| `job_workflow_ref` | `bernardorspachecods/bkf/.github/workflows/release.yml@<the full commit SHA the repository pins>` |
| `run_attempt` | `1` |

Bound only by `sub`, an identity accepts any workflow that runs for a release tag,
and that workflow can skip the checks. Bind `job_workflow_ref` exactly, with no
glob: a pattern also accepts commits outside bkf's own history. Changing the pinned
SHA needs the same change in every identity. The release job prints the values its
own token carries.

A release `release/<environment>/<stamp>` of a commit succeeded when GitHub's run
history has a push run of that tag at that commit whose first attempt completed with
success, that calls bkf's `release.yml` at the same commit SHA as the release that
checks it, and whose jobs all succeeded, one of them bkf's job, named
`<caller job> / release`. Only signed release tags count: annotated, named after
their ref, with a valid signature. Promotion (`after` in
[bkf.json](/bkf/tooling/bkf-json.md)) and the summary read it.

`bkf release` asks the run history with the user's own `gh` before the `y`. A
promotion without `gh` is refused; a release without `after` still works, and its
summary says that the success was not checked. The release job asks again with its
own token, which is why the job needs `actions: read`.

Refused alternative: a record ref that CI pushes after a success. Anyone who can
push can create a ref, and no push can write the run history. Accepted limit:
whoever can push can delete a signed release tag and push it again within the hour
the workflow accepts it, and the same approved release then runs again.

The repository calls the reusable workflow for a push of a release tag, from one
workflow per environment, triggered by that environment's release tags and passing
that environment's `identity-id`. The reusable workflow runs the environment
command from that tag. Each environment's workflow holds only the job that calls
`release.yml`: a skipped job blocks every promotion, so a conditional job,
such as a failure notice, goes in a workflow of its own, for example on
`workflow_run`. The calling job grants `contents: write`, `id-token: write` and
`actions: read`, and every environment's workflow pins the same bkf commit SHA.
Bumping the pin also needs `actions: read` in the calling job: GitHub refuses to
start a called workflow whose job asks for a permission the caller does not grant.

## bkf launch

`bkf launch` opens an interactive agent session in tmux with a composed prompt.
The skills start their sessions through it; it can also be run by hand.

A launched session talks to the user, not to the session that opened it: a reply line added by
default was read as an order, and sessions reported to their caller instead of the user.
`--reply-to-caller`, only when the user asked the two sessions to talk, ends the prompt with how to
answer the caller's pane with `bkf send`.
`--handoff` says the new session continues the caller's task, so the caller's pane closes. A handoff from a repository's main checkout gets its own branch and worktree; from a linked worktree it continues the work in progress there. Only a Claude Code caller in tmux is closed: nothing must close a shell the user typed into, nor a Codex or agy session.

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
target answer a request without reading the message as an order to reply. The sender is told
the line is added, in the help and after each send, because senders that did not know wrote their
own reply instructions next to it and could not leave it out when the user asked; `--no-reply`
leaves it out.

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

## bkf insights

`bkf insights` exists to turn Claude Code sessions into evidence of where the agents and the human
lose time, so the harness is changed from what happened instead of from memory. Its database lives
at `store_dir()/insights/insights.duckdb`. Its design, the stages still to build and what was
refused are in [insights.md](/bkf/tooling/insights.md).

- Transcripts never enter a repository: the database and the reports stay in the store, and only
  `bkf insights ingest` reads Claude Code transcript files (`--root`, default `~/.claude`) and Codex
  rollout files (`--codex-root`, default `~/.codex`), the latter stored with `source = 'codex'`. Every
  other step works from the database.
- `bkf insights signals` computes failure signals (interrupts, rejections, corrections, error loops
  and others) for every ingested session and stores them as scores, replacing the previous run. The
  scores table keeps the shape of Langfuse scores (name, value, source, version, evidence), so they
  can move there without a conversion. `bkf insights flagged` lists the sessions with the
  most signals, filtered by `--project` and `--days`.
- `bkf insights repeats` embeds the typed prompts and stores, as one kept clustering run, the groups
  of prompts that say the same thing across at least `--min-sessions` sessions.
- `bkf insights report` writes a markdown report to `store_dir()/insights/reports/<date>.md` and
  prints its path; `bkf insights run` runs ingest, signals, repeats and report in that order. The
  report separates sessions in which Bernardo typed (interactive) from those agents ran alone, so
  the rates of human-facing signals are not diluted by agent runs; guard denials and error loops,
  which concern agents, are also rated over all sessions. The report holds counts and prompt text
  clipped to a few lines as examples, never tool inputs or results.
