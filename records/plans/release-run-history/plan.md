# Plan: release-run-history

## Goal

A release's success is proved by GitHub's run history instead of the `released/` records, which anyone with push can create: `bkf release` confirms a promotion with the user's own `gh` before the `y`, and the release workflow confirms it again with its own token, both through one rule R written once. The user chose this to prepare for future collaborators, accepting that bumping the pin needs `actions: read` in the caller.

## Done when

- `bkf/tooling/release_runs.py` holds rule R; `bkf_release.py` uses it through `gh`; `.github/workflows/release.yml` embeds its exact text and a test keeps them equal.
- No code, workflow step or document still creates, reads or describes `refs/tags/released/*` as current behaviour.
- Only signed release tags count, on the Mac and in CI (this also fixes the unsigned-tag summary bug on main).
- Every unit passed its review with `bkf check --fast` green; `bkf merge verify` runs once at the end, and the merge to main waits for the user.

## In force

- **threat**: The user is the only contributor and trusts future collaborators, but wants unforgeable evidence ready for later: the run history replaces the records. Do not reopen it.
- **compat**: Bumping the pin needs actions: read in the calling job; a consumer pinned to an older SHA keeps the old behaviour. Accepted by the user: only the user's repositories can release (the signer list holds only the user's key) and every bump already edits every Infisical identity.
- **rule-r**: Rule R is exactly as written in briefs/1-release-runs.md (push run of the tag at the commit, attempt 1 completed with success, referenced bkf release.yml at the pin SHA, every job of attempt 1 success with at least one '* / release' job), written once in release_runs.py and embedded verbatim in release.yml.
- **pin**: The pin is the job's job_workflow_sha in CI and the one bkf SHA pinned in .github/workflows at the tag's commit on the Mac; every environment's workflow pins the same SHA.
- **signed-tags**: Only signed release tags (annotated, named after their ref, signature valid) are candidates, on the Mac and in CI.
- **host**: The API host is always github.com; only owner/name comes from origin's raw URL.
- **tri-state**: R answers Succeeded, Rejected or Unknown; Unknown refuses a promotion and stops the summary's checks.
- **limits**: Accepted limits: a signed tag can be pushed again within its hour and run again; whether a workflow token with checks: write can change a finished job's conclusion was not verified live (the user does not treat collaborators as adversaries); offline fakes only repeat our reading of the API, so the first real staging release is the live check.
- **no-gh-ok**: A release without after never needs gh; its summary says when success was not checked.
- **unit-model**: From now on (user, 2026-12-17): units default to bkf unit launch claude --model sonnet --effort high. Opus 5.5 high only for a hard unit where the extra cost really pays off, never just because it would do better. This replaces the plan's 'Implementer for every unit' line for any unit or back round still to come.

## Waves

1. **Wave 1**, in parallel: `briefs/1-release-runs.md` (the module and its tests) and `briefs/4-release-docs.md` (commands.md and bkf-json.md).
   - Pass: every condition of R has a test that only it fails; `http_fetch` and `main` are tested against a local server; the module has no `${{`, no line `RULE`, no trailing whitespace, only stdlib imports; docs say every point of brief 4 once and nothing about records as current.
   - Expected failures: a missing `py-modules` entry or MAP.md line (the validator or packaging test says so); a test that sleeps for real in the retry path (send it back: `sleep` is injected); docs that keep a sentence about records or name a consumer.
2. **Wave 2**, in parallel, after wave 1 is integrated: `briefs/2-release-mac.md` and `briefs/3-release-ci.md`; both receive the module from unit 1.
   - Pass: Mac tests run only through the fake `gh` and never see anything but GET; CI tests run the real check script against a local fake API and assert the embedded text equals the module byte for byte.
   - Expected failures: the run step picked by `GITHUB_TOKEN` in the workflow tests (select by `ENVIRONMENT`); origin's URL read with `git remote get-url` (applies `insteadOf`); `set -e` swallowing the module's exit code; YAML indentation breaking the embedded text.
   - When both pass, `bkf unit wave` integrates them; then read the joined sections of `bkf_release.py`'s and `release.yml`'s neighbours for conflicts.

Implementer for every unit: `bkf unit launch claude --model claude-opus-5-5 --effort high` (the user named Opus 5.5). Reviewer: the coordinator.

The coordinator may decide alone: wording of messages, test names and structure, small defects its review settles. Escalate: any change to rule R's conditions, to the interface in brief 1, to the threat model or to what CI enforces; anything that needs a change in another repository.

## Gate lines

None beyond `bkf check --fast`, which `bkf unit` runs for every unit.

## Resume

Closed. Every unit passed on round 1 (waves 25bb963 and d2a4b45), full bkf check green, landed on main with bkf merge. The first real staging release is the live check of rule R.
