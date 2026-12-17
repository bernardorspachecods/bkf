# Unit 3: the release workflow checks promotion in GitHub's run history and stops pushing records

## Result

`.github/workflows/release.yml` verifies `after` with rule R, reading GitHub's run history with the job's own token, from the text of `bkf/tooling/release_runs.py` embedded verbatim in the check step; it no longer pushes `refs/tags/released/*`. `bkf/tooling/tests/test_release_workflow.py` proves it. Stop when the behaviour below holds and the gate is green.

## Receives

`bkf/tooling/release_runs.py` exists, standard library only, with no `${{`, no line that is exactly `RULE` and no trailing whitespace. Run as `python3 - <repository> <commit> <pin> <tag>...` (tags newest first) with `GITHUB_TOKEN` and `GITHUB_API_URL` in the environment, it exits 0 printing only the confirmed tag on stdout (the run URL on stderr), exits 1 with one reason per line on stderr when GitHub shows no successful run, and exits 2 with the cause on stderr when GitHub cannot be read or the arguments are wrong. It reads `GET {GITHUB_API_URL}/repos/{repository}/actions/runs?head_sha=…&event=push&per_page=100&page=N`, `…/actions/runs/{id}/attempts/1` and `…/actions/runs/{id}/attempts/1/jobs?per_page=100&page=N`.
```premise
grep -q "def main" bkf/tooling/release_runs.py
```

## Behaviour

1. **Permissions** of the `release` job: `contents: write`, `id-token: write`, `actions: read`.
2. **The identity step runs before the check step** (still after checkout, still before every Infisical step) and also writes `workflow-sha=<job_workflow_sha claim>` to `$GITHUB_OUTPUT`; a token without a 40-hex `job_workflow_sha` fails the step. It still prints the four claims and the pin warning as today.
3. **The check step** gets `WORKFLOW_SHA: ${{ steps.identity.outputs.workflow-sha }}` and `GITHUB_TOKEN: ${{ github.token }}` in `env` (`GITHUB_REPOSITORY` and `GITHUB_API_URL` come from the runner). When `after` is set, it replaces the record lookup:
   - the candidates are the tags `refs/tags/release/$after/*`, newest first by name, whose commit is `$commit` and that are valid: a tag object, first `tag` header equal to the ref name without `refs/tags/`, verifying against the signer list (the current `valid_record` checks, applied to release tags);
   - no candidate: fail with `commit $commit has no signed release to $after` and the fix to release it to `$after` with bkf release, wait for that run to pass, then release this environment again;
   - otherwise run the embedded module: `python3 - "$GITHUB_REPOSITORY" "$commit" "$WORKFLOW_SHA" "${candidates[@]}" <<'RULE'`, the module's exact text, `RULE`. Its stdout becomes `promoted`. Exit 1 fails with `GitHub shows no successful run of $after at $commit` (the module's reasons are already on stderr) and the fix to release `$after` again; exit 2 fails with `GitHub's run history could not be read` and the fix to check that the calling job grants `actions: read` and to create a new tag with bkf release once GitHub answers. Handle the exit code explicitly under `set -e`.
   - `promoted-from` is written as today; without `after` it stays empty.
4. **No record.** Remove the last step (the push of `refs/tags/released/<env>/<stamp>`) and the `version` output that only it read; `release.version` 1 and 2 are still validated as today.
5. Everything else stays: tag checks, attempt 1, one hour, signer list, domain, up to five folders, the five Infisical steps, the run step with `BKF_RELEASE_PROMOTED_FROM`.

## Start from

- `.github/workflows/release.yml:37-199` (check step; records at `:138-162`), `:200-218` (identity step), `:277-294` (record step to remove).
- `bkf/tooling/tests/test_release_workflow.py`: `ReleaseFixture` and `verify` at `:74-145` run the check script with bash; `PromotionTests` at `:229-339` and `RecordTests` at `:466-527` are rewritten or removed; `IdentityTests` at `:391-463` shows the local `HTTPServer` pattern to reuse as a fake GitHub API (point `GITHUB_API_URL` at it, set `NO_PROXY`); `WorkflowShapeTests` at `:529-615`.
- Pitfalls: the tests at `:549` and `:568` find the run step as the first step with `GITHUB_TOKEN`; once the check step has the token they pick the wrong one, so select the run step by `ENVIRONMENT` as `:613` does. `test_release_is_the_only_job_with_read_and_identity_permissions` asserts the exact permissions. `SIGNERS_BLOCK` (`:20`) and `with_signers` must keep working beside the new heredoc. YAML strips the block's indentation, so the module's lines sit indented like the rest of the script.

## Out of scope

`release_runs.py` (report a defect in it instead of changing it), `bkf_release.py` and its tests, and the documents (another unit rewrites the `bkf release` section of commands.md). No network in tests. No git command that changes state in your checkout (commit, stage, stash, reset, checkout).

## Gate

No gate line of its own: `bkf check --fast` decides.

## Criteria

- A test asserts that the text between `<<'RULE'` and `RULE` in the check step equals `bkf/tooling/release_runs.py` byte for byte.
- Check-script tests against the fake API: a confirmed promotion sets `promoted-from`; refusals before any API call for no candidate, an unsigned candidate, a misnamed one, one signed by an unlisted key, one at another commit; a rejected run (exit 1) and an unreadable API (exit 2), each with its message and `To fix`; the fake API sees the `WORKFLOW_SHA` given as the pin it compares.
- Shape tests: the three permissions; identity before check and both before the secrets; the check step's env; no step pushes or names `refs/tags/released`; the run step still receives `BKF_RELEASE_PROMOTED_FROM`.
- Identity tests: `workflow-sha` written from `job_workflow_sha`; a token without it fails.
