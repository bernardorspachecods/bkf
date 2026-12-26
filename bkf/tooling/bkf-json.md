---
bkf: document
description: "Every contract that other repositories and programs write against bkf: the sections of bkf.json and how one changes, the vault section and its weekly report, what a rotation of the vault takes and gives its command, the machine broker protocol, what a release workflow, its identity in Google or Infisical and its parameters must hold, the runs-on line of self-hosted CI, the comments code may keep, search.yaml, and features.json. Holds what to write; why is in the decisions documents."
tags: [bkf, tooling, configuration, declaration, release, ci]
---

# bkf.json and the other contracts

What a repository, a workflow or a program must write for bkf to work with it.

`bkf.json` is a repository's declarations to the bkf tools: one file at the
repository root, written by the repository and read by the bkf tools.
A change in bkf changes the base: the readers and the rules they apply.
Each repository changes only its declaration, its own `bkf.json`.

## Navigation map

| If you need to... | See |
| --- | --- |
| Declare something in `bkf.json`, or turn a section off | [Sections](#sections) |
| Declare test kinds, time budgets and CI-only steps | [Check version 2](#check-version-2) |
| Say how many cores, how much memory or which lock a step takes | [Check step weight](#check-step-weight) |
| Give a step the list of changed files | [Check step changed files](#check-step-changed-files) |
| Write or configure a program that shares the machine between steps | [Machine broker](#machine-broker) |
| Change the contract of a section in bkf | [Changing it](#changing-it) |
| Know when a changed declaration starts to count | [Review](#review) |
| Declare where a release's secrets are in Google | [Vault section](#vault-section) |
| Set Google up, stop it or open a backup, as the vault's owner | The guide `vault-owner.md`, kept in bkf's own repository |
| Have an issue opened when a secret is overdue | [Weekly report of the vault](#weekly-report-of-the-vault) |
| Set up a repository's release workflow, or bind the identity that reads its secrets | [Release workflow and identity](#release-workflow-and-identity) |
| Install the `bkf` command in a repository's CI | [Install bkf in CI](#install-bkf-in-ci) |
| Pass values to a release command | [Release parameters](#release-parameters) |
| Create a vault, or put a value in it or change one | [Create a vault and fill it](#create-a-vault-and-fill-it) |
| Write the command or the workflow that changes the values in Google | [Vault rotation](#vault-rotation) |
| Write the `runs-on` of a self-hosted job | [Self-hosted CI line](#self-hosted-ci-line) |
| Know which comments code may keep | [Allowed comments](#allowed-comments) |
| Make text files attached to documents searchable | [search.yaml](#searchyaml) |
| Write or correct the diagram of an app's features | [features.json](#featuresjson) |

## Sections

Each section is one tool's contract.

Every section but `ci`, `prod` and `vault` must be present. A section the repository does not use is
`{"off": "<reason>"}`, and the readers treat it as an absent section. `security`
cannot be off.

- `worktree`: how a session or a unit's worktree is prepared: `prepare` commands, `copy`
  paths (applied only by `bkf unit worktree`, never to a session), `launch`, `true` by
  default, which `false` turns off for a session, and `inputs`, git pathspecs from the
  repository root (typically lockfiles) that need `prepare` commands: when a tracked file
  they match changes, `bkf check` prepares the tree
  again before its steps. The `prepare` commands must be safe to run again, because
  [bkf prepare](/bkf/tooling/session_prepare.py) runs them whenever preparation is
  needed. Read by [unit_checkout.py](/bkf/tooling/unit_checkout.py).
- `check`: the repository's tests and checks, with the paths each one reads. Read from
  the working copy, so that an edited step is tested before it is committed. Its keys
  are in [Check version 2](#check-version-2), [Check step weight](#check-step-weight) and
  [Check step changed files](#check-step-changed-files).
- `comments`: the paths `bkf comments` and the comments hook pass over. The comments
  allowed everywhere else are in [Allowed comments](#allowed-comments).
- `security`: the variables an env file may hold that `bkf security` cannot prove
  worthless by their value, and the findings the repository accepts, each with its
  reason. See `bkf help security`.
- `visual`: how the repository captures the screens `bkf visual` compares. See
  `bkf help visual`.
- `release`: the environments a release can name, each with the `run` command the CI
  workflow executes for it; version 2 adds an optional `after`, the environment it is
  promoted from; a release of it needs a successful run of that environment at the
  same commit. The workflow that runs it is in
  [Release workflow and identity](#release-workflow-and-identity).
- `open`: the targets `bkf open` shows the user, each one way to do it: a server it
  starts or reuses, with the line it prints when ready (and the URL to open, when it
  has one), or a task it runs. Ports belong to the repository: a server's command
  picks its own port per checkout and prints the URL in its ready line, so two
  checkouts never share a fixed port; bkf never picks, frees or kills anything on a
  port. Read from the working copy, like `check`. See `bkf help open`.
- `ci`, optional: absent, or `{"off": "<reason>"}`, means the
  repository runs no self-hosted CI. `{"version": 1, "label": "<runner label>"}`
  names the label its runners carry beside the machine label (`hub` for
  `self-hosted,hub,pc,ci`); `dependabot` (optional) is the GitHub runner, such as
  `ubuntu-24.04`, that Dependabot's runs use. It is optional because only a few
  repositories run self-hosted CI, and the ci check
  already fails a self-hosted job that has no section. The line its jobs
  use is in [Self-hosted CI line](#self-hosted-ci-line).
- `prod`, optional like `ci`: absent, or `{"off": "<reason>"}`, means the repository
  has no Production, so a login left open on the Mac is listed but does not fail its check.
  Otherwise `{"version": 1, "supabase_refs": ["<ref>", ...]}`,
  where `supabase_refs` (optional, empty by default) lists the 20-character refs of the
  Production Supabase projects. Any other key is an error naming it. Read from `HEAD`,
  not the working copy. See `bkf help prod`.
- `vault`, optional like `ci`: the release environments it names read their secrets from Google, and any other reads them
  from Infisical. Absent, or `{"off": "<reason>"}`, it names none. Its keys are in [Vault section](#vault-section).

## Check version 2

`check.version` is 2; version 1, without `budgets` and `tests`, is refused since every
repository moved off it (plan check-once, 2026-12-21). Besides `steps`, `ignore` and `tools`,
the section requires `budgets` and `tests`, and a step may take `ci` and `kind`.

- `budgets`: required; `{"fast": S, "full": S}`, both required positive numbers of seconds. bkf has no default: the
  repository chooses.
- `tests`: required; `{"max_files": N, "kinds": {NAME: KIND}}`. `max_files` is a whole
  number at or above 1, and `kinds` may be empty, in a repository whose steps run no test files. A kind is:
  - exactly one of:
    - `files`: a non-empty list of globs matched against paths from the
      repository root: `**` is any number of folders (so `a/**/*.ts` matches `a/x.ts`),
      `*` stays inside one folder, `?` is one character.
    - `cases`: `true`, for a suite made of named cases that are not files. The kind's name is
      `[A-Za-z0-9][A-Za-z0-9._-]*` because `bkf test` names a case `KIND:CASE`.
  - `run`: required; a command that holds `{files}` exactly once in a kind of files, and `{cases}` exactly once, without
    `{files}`, in a kind of cases. Each file or case is one argument in the placeholder's place, so put it where
    arguments go. With no case the line must run the whole suite, and the suite's runner must refuse a name it does not
    know. It limits its own workers: `bkf test` asks neither the queue nor the machine broker for cores and sets no
    worker count.
  - `dir`: the folder the command runs in, a relative path inside the repository;
    default the root.
- `kind` on a step: the name of a kind of `tests`, instead of `run`; a step takes exactly one of the two. The step runs
  the kind's `run` in its `dir`. In a kind of files, `{files}` receives every tracked file whose first matching kind is
  that one, so the line must run those files, and a step whose kind has no tracked file fails. In a kind of cases, the
  step runs the line with no case. Every kind must be run by at least one step, so that the gate runs every line
  `bkf test` uses.
- `ci` on a step: `true` or `false`, default `false`. A `ci` step runs only with
  `bkf check --all` or by name. `ci` and `slow` cannot both be true.

```json
{"version": 2, "budgets": {"fast": 120, "full": 900},
 "tests": {"max_files": 10, "kinds": {
   "unit": {"files": ["apps/web/**/*.test.ts"], "dir": "apps/web", "run": "pnpm exec vitest run --maxWorkers=2 {files}"},
   "db": {"files": ["apps/api/**/*.db.test.ts"], "run": "pnpm test:db -- {files}"},
   "desktop": {"cases": true, "run": "node scripts/desktop.mjs {cases}"}}},
 "steps": {"web": {"kind": "unit", "inputs": ["apps/web"]},
           "desktop": {"kind": "desktop", "inputs": ["apps/web", "scripts"], "slow": true},
           "db": {"kind": "db", "inputs": ["apps/api"], "slow": true},
           "db-perf": {"run": "pnpm test:db-perf", "inputs": ["apps/api"], "ci": true}}}
```

The example is the value of `check`.

## Check step weight

A `check` step says what it costs, so `bkf check` can run steps together without
overloading the machine. All the keys are optional.

- `cores`: `[min, max]`, whole numbers with `1 <= min <= max`; default `[1, 1]`. The step
  gets as many of the machine's free cores as there are, up to `max`, and waits while
  fewer than `min` are free. Both are cut to the machine's core count.
- `memory_gib`: a whole number at or above 0; default 0. `bkf check` does not use it itself; it passes it to the
  machine broker, when one is configured, as the memory the step asks for.
- `lock`: a non-empty name. Steps of the same checkout with the same lock never run at
  the same time, in one check or in concurrent checks of that checkout, unless both have `lock_places`. A step that
  [another machine](#a-place-on-another-machine) runs takes the lock of that machine instead.
- `lock_places`: a whole number at or above 2, only next to `lock`: how many copies the checkout has of what the lock
  protects. Up to that many steps with places hold the lock at once, each with its own place, the lowest free
  one from 1 up. The step reads it from `BKF_LOCK_PLACE` and must use only that copy. A step with `lock` alone takes
  the whole lock, so it runs beside none of them, and gets no `BKF_LOCK_PLACE`.

A step reads the cores it got from `BKF_CORES`. Cores are counted across every `bkf
check` on the machine. When the state folder cannot be written, as in a sandboxed agent,
the counting is not shared, so each step takes exactly its `min`. bkf's secrets and production checks
start first, then the slow steps, then the declared order; what a waiting step does is in the
decisions on checks in bkf's own repository.
With a machine broker configured, it decides the cores: `BKF_CORES` is what it grants, and a step's `cores`
and `memory_gib` are what bkf asks it for. The protocol, how the broker is found and the fallback to the
slots are in [Machine broker](#machine-broker).

## Check step changed files

`changed`: `true` or `false`, default `false`. It is for a step that does less work
in `bkf check --fast` by reading which files changed: only such a step gets
`BKF_CHANGED` there, the path of a file that lists, one per line, what differs from
where the branch left its target. Its `--fast` pass serves only later `--fast`
runs with the same list of changed files.

## Machine broker

A broker whose program is named `NAME` and that keeps `~/.NAME/machine` has its queue in `~/.NAME/queue`: a
sandboxed unit may write there, and the guard on tests run by hand lets a command run through `NAME` pass.

When a broker is configured, it decides each step's cores instead of
bkf's own slots, one per core of the machine. bkf names no broker: it runs the command in `BKF_BROKER` (split like a
shell line), else the first non-empty line of `$XDG_CONFIG_HOME/bkf/broker` (default
`~/.config/bkf/broker`); with neither, the slots apply. bkf runs

```
<broker> --cores MIN:MAX --memory GIB --class C --session ROOT --name REPO/STEP
```

in the root of the checkout, with stdin and stdout pipes and the broker's stderr passed on to the check's output. `C` is
`unit` when `BKF_DELEGATED` is set, else `interactive`; `ROOT` is the checkout root, or the plan folder for a plan unit's worktree, so the units of a
plan take their turns as one session; `REPO`
is the repository's folder name; `MIN:MAX` and `GIB` are the step's `cores` and `memory_gib`.
Its environment holds `BKF_TREE`, the git tree of the working copy being checked, uncommitted and new
files included and ignored ones not, and `BKF_PLACE`, which says what bkf asks:

- `BKF_PLACE=here`: a place on this machine and nothing else. bkf asks for it once the step has its lock.
- `BKF_PLACE=there`: only whether [another machine](#a-place-on-another-machine) takes the step.
- Without it, a place on either. Only a broker that does not know `there` is asked this way.

Asked for a place, the broker waits until the machine has room, then prints one JSON line,
`{"cores": N, "memory_gib": N, "inherited": bool, "env": {...}}`, and keeps the place until
its stdin ends. bkf starts the step with `env` added to its environment and `BKF_CORES=N`;
the step's `timeout` counts from then. However the step ends (it passes, fails, times out
or the check is interrupted), bkf closes the broker's stdin and waits a few seconds for it
to exit, then kills it. At most `default_jobs()` steps of a check have a request for a place here in flight, waiting or
granted, and each holds its lock; a granted step starts as its line arrives,
and a step waiting for the broker is announced as waiting for the machine. `waited` in the
history includes that wait.

If the broker cannot start, or exits or prints something else before its line, bkf prints
one note with the broker, the reason and the broker's last line on stderr, and runs the
remaining steps of this check on its own slots. The usual cause is a sandbox that cannot write the
broker's queue. A broker that exits after granting does not affect its step. The gate commands of
`bkf unit` run with `BKF_DELEGATED=1`, so their steps ask as units.

### A place on another machine

To `BKF_PLACE=there` the broker answers at once, with one of two lines: `{"elsewhere": null}`, or the line above with
`"elsewhere": {"machine": "<name>", "run": ["<word>", ...]}`: a non-empty name and a non-empty list
of non-empty words. When the first answer of a check has no `elsewhere`, or does not come within 5 seconds, the broker
does not know the question: bkf ends that request and does not ask the question again in that check. From a broker that
has answered it, the same is a no.

A no holds for 2 minutes. A step that still waits here then is asked about again, after the steps that were never asked
about, and keeps its place in line here meanwhile.

When a machine takes the step, bkf starts `run` followed by the words it would have started here
(`bash -c <command>`), in the same folder and environment, with the same time limit and the same
stop. `BKF_PREPARE` is added to that environment: `{"commands": [...], "inputs": [...]}`, the repository's
`worktree.prepare` and `worktree.inputs`, either of which may be empty. Taking the tree there, preparing it
and stopping what runs there belong to that program. Its log is `<step>-<machine>.log`.

`BKF_STARTED` is added too: the path of a file that does not exist. The program creates it when the step gets its
place there and starts, and nothing else tells bkf so. `waited` ends and `seconds` and the time limit begin at that
moment.

`BKF_LOCK` and `BKF_LOCK_PLACES` are the step's `lock` and `lock_places`, each absent when the step does not declare it.
The program takes that lock in its own folder, and gives a step with places its `BKF_LOCK_PLACE`.

- **A step goes there without its lock here and without a place among the `default_jobs()`.** At most 4 steps of a check
  wait there for their place at once.
- **The first machine with a place runs the step.** When it has not started there 5 seconds after it was sent, bkf also
  asks for a place here, and goes on waiting there. The start on one machine ends the request to the other.
- **A program that ends without creating the file** passed if its exit code is 0, and then all its time counts as
  running. With any other code the step never started: that is a no, and the step goes on here in its turn. bkf prints a
  note the first time.
- **Exit code 0 counts as a pass here**, even when files were edited while the step ran, because it
  read the tree. The step's line and its history entry (`machine`) name the machine, and the
  entry has no `load`: that is the load of this machine, for each of its CPUs.
- **Anything else after the start is a red there**: another exit code or the time limit. A crash is the time limit,
  or an exit code from 125 up or a signal (not run, not found, killed). Exit code 125 is the program's own "not run".
- **A trusted red is the step's result.** Nothing runs here, the check fails, no pass is remembered, and the history
  entry has `machine`, the status and `content`, the key of what the step read. A crash is never trusted.
- **Otherwise the step runs here.** bkf prints one note with the last line and the path of that log, and
  asks for a place here. The run here is the result; its history entry says what was `tried`,
  and its `waited` includes the attempts before it. After a crash the whole step runs here at once.
- **The files that failed there run here first**, when the step runs a kind of files and the log names
  some of them, at most `max_files`, as failed. If they fail here, that is the step's result, and `"whole": false` in its
  history entry says that it is not a run of the step to measure. If they pass, the whole step runs here. When the step's
  least cores are above 1, bkf also asks for a second place for them, with one core for each file up to the step's most,
  the same memory and the same lock, and they run in the first place that comes. The request for the whole step stays in
  line until they fail.
- **The question is never asked** for a step with `changed` in a `--fast` run, nor
  for the steps bkf adds that read more than the tree (`bkf-secrets` and `bkf-prod`). `BKF_PLACE=here` set for the whole
  check keeps every step here. A broker that answers `here` with `elsewhere` has failed, as if its line were not a grant.

#### When a red there is trusted

The history of the repository decides it, for one step and one machine.

- **Evidence** is a red there whose content also ran here. It is right when the run here was red, and wrong when it
  passed. A crash on either side, or a pass that does not count because files were edited, is no evidence.
- **Trusted:** since the last wrong red there are 3 right ones, counting one only if it came at least 30 minutes after
  the one counted before it.
- **Still checked:** when the 9 latest trusted reds had no run here, the next one is treated as untrusted.
- **A doubted red is evidence too.** A trusted red stays open while it is the step's latest entry with its `content`.
  When that content later runs whole here, or passes there, the entry of that run has `red_there: <machine>` and the
  `content`. So `BKF_PLACE=here bkf check STEP --again` that passes takes the trust away. A crash, a pass that does
  not count and a `--fast` run of a step with `changed` settle nothing.

The history keeps its last 5000 lines, which are what `bkf check --times` measures, and of the older ones the last 50 of
each step that are trusted reds or evidence.

## Changing it

A new section, or a changed contract of an existing one, carries its own
`"version"` number, and the section's reader checks that number. So one section
can change without touching the others, and an older command refuses a declaration
it would misread.

## Review

Most readers take the file from `HEAD`, or from a unit's base, not from an
uncommitted working copy. A change counts for them only once it is committed, so
it is reviewed and committed like code.

## Vault section

It says which folders of secrets, kept in Google Secret Manager, each release reads. It holds no value. A repository
can move to it one release environment at a time: one that it does not name goes on reading Infisical. Google is set up
from what `bkf vault setup` prints, by the vault's owner, with the guide `vault-owner.md` kept in bkf's own repository.

```json
{"version": 1, "name": "sample", "google": {"project": "sample-project", "number": "1234567890"},
 "repository_id": "7654321", "subject": "repo:owner/sample",
 "environments": {"production": {"releases": {"preview": ["media", "signing"], "live": ["media"]},
                                 "rotation": "live-vault", "sealing_key": "age1..."}},
 "max_age_days": {"default": 90, "signing/CERTIFICATE": null}}
```

- `name`: the first part of every name in Google. `google`: the id and the number of the project, both strings.
- `repository_id`: GitHub's id of the repository, a string. `subject`: what GitHub answers as `sub_claim_prefix` in
  `repos/<owner>/<repository>/actions/oidc/customization/sub`.
- `environments`: each one is a set of folders that change together.
  - `releases`: each release environment and the folders it reads, in order: a name in two folders takes the value of the
    later one. Every folder must hold at least one value, or the release fails. Make one folder for each different set of
    releases that reads it, and no more: each is one more secret that Google charges for.
  - `rotation`: the release environment kept for changing the values. A release of it is a
    [rotation](#vault-rotation).
  - `sealing_key`: a public key, absent until the first rotation creates the vault and prints it.
  - Every release environment named here must exist in `release.environments` and appears once in the whole section.
- `max_age_days`: after how many days a value is due to change, for all (`default`) and for one (`<folder>/<NAME>`);
  `null` for never.
- `name`, environments and folders are lowercase letters and digits joined by single hyphens, at most 20 characters;
  `<name>-<release environment>` has 4 to 32; no folder is `bkf` or `recovery`.
- A value's name is capital letters, digits and `_`, starting with a letter, at most 64 characters, and never one that
  steers a program, such as `PATH`, `BASH_ENV` or `GITHUB_TOKEN`. The whole list is in
  [vault_section.py](/bkf/tooling/vault_section.py).

## Create a vault and fill it

Every repository does it the same way, once for each environment of the section. Touch ID signs each release and each
sealed value, and needs the MacBook's lid open.

1. Declare the section without `sealing_key`, and `release.environments` with the rotation. Give a rotation that changes
   nothing by itself `"run": "true"`. Write the workflows, and push it all to `main`.
2. The owner of the Google project runs `vault_google.py setup` on another device, with what `bkf vault setup` prints
   here. The owner's guide, `vault-owner.md` in bkf's own repository, starts with creating the account.
3. `bkf release <rotation> --param CREATE=yes`. Put the key that its run prints in `sealing_key`, in a normal commit, and push.
4. `bkf release <rotation>`. It changes nothing: `seal` needs one that succeeded with the key declared.
5. `bkf vault seal <environment> <folder>/<NAME>` for each value, then `bkf release <rotation>`, which applies them all.
6. Release.

To change a value later, repeat step 5, and release what uses it. `bkf vault status` shows what waits and what is overdue.

## Weekly report of the vault

A repository with a vault calls bkf's `vault-report.yml` from a workflow of its own, on a weekly schedule:

```yaml
name: vault-report
on:
  schedule:
    - cron: "23 6 * * 1"
  workflow_dispatch:
permissions:
  contents: read
  issues: write
jobs:
  report:
    uses: bernardorspachecods/bkf/.github/workflows/vault-report.yml@<the full commit SHA the repository pins>
```

- GitHub refuses to start it when the caller grants less than `contents: read` and `issues: write`. It needs no
  `id-token` and no secret.
- Pin the same bkf commit as `release.yml`, and change both together: the report holds its own copy of the rules of the
  vault section, and an older copy may refuse a newer section.
- It opens one issue, labeled `vault-report`, and rewrites that issue each week, when a value is past its
  `max_age_days`, an environment has no readable report of a rotation, its last rotation did not finish or is over 90 days
  old, or a sealed value has waited more than a day. It does the same when the vault could not be checked, and then the run
  fails too.
- The next run that finds none of these closes the issue.

## Release workflow and identity

A release's secrets come from one place, which `bkf.json` at the tagged commit decides for each release environment:

| | Google | Infisical |
| --- | --- | --- |
| When | the [vault section](#vault-section) names the release environment under `releases` | the section does not name it, or there is none |
| The environment's workflow passes | neither `identity-id` nor `project-id` | both |
| What is read | the folders the section gives to the released environment | the folders of `secret-paths` |
| The command receives the values | in its environment | in its environment |

A release environment that the section does not name and whose workflow does not pass both inputs is refused before any
secret is read, and so is one that the section names under `releases` and whose workflow passes either input. A
[rotation](#vault-rotation) is the exception: it may pass both inputs, or neither.
On neither path does the command's environment hold the variables that ask GitHub for an identity token, so a command
that needs one of its own cannot run in this job.

The signature protects the secrets only if each environment's identity accepts tokens
from this workflow alone. Use one identity per release environment, with access to what
that environment reads and nothing else.

In Google, it is the provider `<name>-<release environment>` of the workload identity pool `vault`, which may read the
secrets `<name>-<environment>--<folder>` of its folders. The token's audience is the provider's own URL,
`https://iam.googleapis.com/projects/<number>/locations/global/workloadIdentityPools/vault/providers/<provider>`, and the
provider demands `repository_id`, `job_workflow_ref` and `run_attempt` with the values below, a `sub` that starts with
`<subject>:ref:refs/tags/release/<release environment>/`, `runner_environment` `github-hosted` and `event_name` `push`.

In Infisical, it is bound to these claims:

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
[the sections](#sections)) and the summary read it.

The repository calls the reusable workflow for a push of a release tag, from one
workflow per environment, triggered by that environment's release tags and, with
Infisical, passing that environment's `identity-id`. The reusable workflow runs the environment
command from that tag. Each environment's workflow holds only the job that calls
`release.yml`: a skipped job blocks every promotion, so a conditional job,
such as a failure notice, goes in a workflow of its own, for example on
`workflow_run`. The calling job grants `contents: write`, `id-token: write` and
`actions: read`, and every environment's workflow pins the same commit SHA of
`bernardorspachecods/bkf`, one on its `main`; any other does not count.
Bumping the pin also needs `actions: read` in the calling job: GitHub refuses to
start a called workflow whose job asks for a permission the caller does not grant.

`runner` is the GitHub-hosted machine, `ubuntu-latest` by default: a release that signs
a Mac app passes a macOS label. The check step refuses a self-hosted machine before any
secret is read. With Infisical, `infisical-environment` is the slug the secrets come from, by default the name of
the released environment: two release environments that share one Infisical environment
pass the same slug, each still with its own identity.

The release job needs `actions: read` because it asks the run history itself, with its own token,
after `bkf release` has asked it with the user's `gh`.

## Install bkf in CI

The `bkf` command installs from its public repository, with no login and no key:

```sh
uv tool install "git+https://github.com/bernardorspachecods/bkf@<ref>#subdirectory=bkf/tooling"
```

`pipx install` takes the same address. `<ref>` is a commit or a branch of that repository.

## Release parameters

`bkf release ENV --param KEY=VALUE` (repeatable) signs parameters into the tag
message: the first line stays `release <environment>`, then a blank line and one
`KEY=value` line per parameter, in the order given. The summary lists them under
`Parameters:` before "Type y"; a release without `--param` is unchanged. The rules
are the same on the Mac and in the check step of `release.yml`:

- Key: `[A-Za-z][A-Za-z0-9_]*`, at most 64 characters, given once.
- Value: printable ASCII (space to `~`), at most 1024 characters; empty is allowed.
- At most 20 parameters.

The release command receives each one as `BKF_PARAM_<KEY>`, with the key's case
kept (`--param table=orders` gives `BKF_PARAM_table=orders`). The prefix is the
safety rule: a signed tag cannot set `PATH`, `BASH_ENV`, `GITHUB_ENV` or any other
variable, and there is no allowlist in bkf.json. The check step reads the
parameters only after `git verify-tag` passed, from the signed body given by
`git for-each-ref --format='%(contents:body)'`, so text appended after the
signature is ignored; a line that breaks a rule fails the step before any secret
is read, and the parameters are printed to the log (they are not secret). The last
step passes them to the command with `env`, never through an expression, `eval` or
an unquoted expansion, so no shell evaluates a value.

## Vault rotation

A release of the environment that the [vault section](#vault-section) names as `rotation` changes the values. It takes in
the values sealed on the Mac, and then runs the environment's `run` command, which changes the others. A stopped or failed
rotation is signed again and goes on from what it left, so the command must end in the same place when it runs twice.
Without parameters the command must change nothing and succeed: a rotation that only takes in sealed values gives none,
and `bkf vault seal` needs one that succeeded.

- `--param CREATE=yes` creates the vault: once for each environment of the section, before `sealing_key` is declared. The
  run prints the key to declare. Every other parameter belongs to the command, such as the names to rotate or an undo.
- Its workflow is that of any release, on `ubuntu-latest`. It passes `identity-id` and `project-id` only to copy values
  from Infisical, which the command then receives in its environment.
- Every workflow that releases or rotates the same environment of the section sets this, so that one run at a time uses it.
  GitHub keeps one run waiting in a group and cancels it when another arrives, so sign the next only when none waits:

  ```yaml
  concurrency:
    group: vault-<environment of the section>
    cancel-in-progress: false
  ```

The command receives no value of the vault in its environment. It receives `BKF_VAULT`, the path of a program that works
until the command ends:

| Call | What it does |
| --- | --- |
| `"$BKF_VAULT" read FOLDER` | prints a JSON object of names and values, empty for a folder without any |
| `"$BKF_VAULT" write FOLDER` | takes `{"set": {"NAME": "value"}, "remove": ["NAME"]}` on standard input, either key optional |
| `"$BKF_VAULT" state get KEY` | prints the note, or nothing when there is none |
| `"$BKF_VAULT" state put KEY` | takes the note on standard input; an empty one removes it |

- A call that fails exits with a code other than 0 and says why. After a write that failed, read the folder before going on:
  Google may have applied it.
- A note lasts from one rotation to the next. It is where the command keeps what it needs to go on or to undo, such as the
  old value before it writes the new one. Folders and all notes together hold at most 64 KiB each.
- GitHub's log hides every value and note that passes through `BKF_VAULT`, whole and line by line. It does not hide a value
  that the command made and has not written yet, nor a value inside a note that holds more than it: keep each in a note of
  its own. A note of one common word hides that word in the whole log.

## Self-hosted CI line

A repository takes part by declaring `ci` in its [bkf.json](#sections);
`bkf ci machine` finds those repositories by reading the `bkf.json` of each
non-archived repository of the signed-in GitHub account, on its default branch,
so a declaration counts once it is pushed.

`bkf ci runs-on` prints the one line every self-hosted job uses, which reads the machine from
the repository's `CI_RUNNER` variable. The rules of the line:

- With no `CI_RUNNER`, the job runs on the default machine, which the line holds.
- A value that names no machine fails the job when GitHub evaluates
  `runs-on`, and never falls through to another machine. `bkf ci machine`
  names the value and fails.
- There is no automatic choice: a job waits for the chosen machine, and the Mac
  runner VM starts when a job for it is queued.
- With `ci.dependabot`, Dependabot's runs go to that GitHub runner instead.

`bkf check` runs `bkf ci check` on every repository, declared or not: a job whose
`runs-on` names `self-hosted` and is not exactly that line, or a YAML alias to it,
fails it, and so does a self-hosted job in a repository with no `ci` section.

## Allowed comments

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

## search.yaml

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

## features.json

An optional `features.json` at the repository root holds the features of an app and how
they connect, for `bkf diagram` to draw. `bkf help diagram` owns its format, an example and
how to judge what goes in it.
