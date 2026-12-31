---
bkf: document
description: "What a repository that uses bkf must do and no code of bkf says: how the commands it declares in bkf.json behave, how to split the vault's folders, the order that creates and fills a vault, what a rotation command and its workflows must hold, and when the vault's weekly report runs. Not the keys of bkf.json, which its readers' errors name."
tags: [bkf, tooling, configuration, declaration, release, ci]
---

# bkf.json and the other contracts

What the code of bkf does not say. The keys and their rules are in the readers and their errors.

## Commands in bkf.json

- `worktree.prepare`: each command is safe to run again.
- `worktree.close`: each command succeeds when there is nothing to delete.
- `check.suites`: it changes nothing, and it takes under a second with nothing installed, on Linux too, because the stop
  hook runs it as well, also in a worktree that was never prepared. It prints every suite of the repository, by name and
  not by file, because several suites can share one file.
- A kind of `check.tests`: its `run` line runs every file it is given.
- A kind of cases: with no case its `run` line runs the whole suite, the suite's runner refuses a name it does not know,
  and it limits its own workers.
- The `list` of a kind of cases: it changes nothing, prints each name as the runner takes it, one per line, and is
  quick, because every check of a repository whose `covers` names a case of it runs it.
- A step with `changed`: the list in `BKF_CHANGED` starts at the step's last green, so its command runs every test it
  cannot rule out for a listed file, and everything when it cannot tell.
- A step with `lock_places` uses only the copy that `BKF_LOCK_PLACE` names.
- `open`: a server's command picks its own port for each checkout and prints the URL in its ready line, so that two
  checkouts never share a fixed port.

## Rungs and flows

- A step's `rung` is the lowest where it can still change the outcome.
- A flow's `covers` names all the code it tests: a change to a path left out waits for the step's rung.
- A suite that visits every page has no `covers`: any change would bring it into every fast check.

## Operations

An operation's command runs from `main` over what an older commit published, ends in the same place when run twice, and
succeeds only when the environment serves what it should.

A rollback's command restores what `BKF_RELEASE_TO` published, refuses by itself when that code cannot run on the data as
it is now, and leaves the repository's own records saying what is now served.

The workflow of an environment with operations holds no job that asks for green CI, because an operation must run while
CI is red; `release.yml` asks for it itself where it applies.

A private repository keeps GitHub's workflow runs 400 days (settings, Actions; 90 is the default, and the most a public
one may set), because they prove which releases succeeded.

A repository that declares `hotfix` runs `ci.yml` on a push to `hotfix/**` too. Its `refuses` is for what a hotfix
cannot undo once published, such as migrations.

## Vault section

Make one folder for each different set of releases that reads it, and no more: each is one more secret that Google
charges for.

## Create a vault and fill it

Once for each environment of the section:

1. Declare the section without `sealing_key`, and the rotation in `release.environments`, with `"run": "true"` if it
   changes nothing by itself. Write the workflows, and push it all to `main`.
2. The owner of the Google project sets Google up, with the guide `vault-owner.md`, kept in bkf's own repository.
3. `bkf release <rotation> --param CREATE=yes`. Put the key that its run prints in `sealing_key`, commit and push.
4. `bkf release <rotation>`.
5. `bkf vault seal <environment> <folder>/<NAME>` for each value, then `bkf release <rotation>`.
6. Release.

To change a value later, repeat step 5, and release what uses it.

## Vault rotation

A rotation's command:

- ends in the same place when it runs twice, because a stopped or failed rotation is signed again;
- changes nothing and succeeds without parameters;
- reads the folder before going on after a write that failed: Google may have applied it.

GitHub's log does not hide a value that the command made and has not written yet, nor a value inside a note that holds
more than it: print no such value, and keep each in a note of its own.

Every workflow that releases or rotates the same environment of the section sets this, so that one run at a time uses it:

```yaml
concurrency:
  group: vault-<environment of the section>
  cancel-in-progress: false
  queue: max
```

Without `queue: max`, GitHub keeps one run waiting in a group and cancels it when another arrives; with it, up to 100
wait. It cannot be combined with `cancel-in-progress: true`.

## Weekly report of the vault

A repository with a vault calls bkf's `vault-report.yml` from a workflow of its own, on a weekly schedule. It pins the
same bkf commit as `release.yml`: change both together.
