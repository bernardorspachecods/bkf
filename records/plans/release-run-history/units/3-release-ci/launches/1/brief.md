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

---
## Role
Open and follow the role guide: /Users/bernardopacheco/bkf/agent-skills/skills/agentic-work/roles/agentic-work-implementation.md (read-only). It says how to work inside the brief and what to verify before you hand over.

## Gate receipt

`.plan-porteiro/ponte gate` runs the unit's whole gate outside your sandbox and writes the receipt the reviewer uses instead of running the gate again.
The gate decides when you are done. A red gate is the next piece of work, not the end of your turn: read its output, fix what it reports, and run the gate again.
Run it after your final edit: an edit after it makes the receipt stale, so run it again then.
End your turn only with a green gate on your final edit, or with a `BLOCKED:` line when the brief no longer holds.
The full gate output is in `.plan-porteiro/gate.log`; there is no need to redirect it.

## Command bridge

Some commands cannot run in your sandbox, such as those that need a local database or the network.
Ask for them with `.plan-porteiro/ponte pnpm <script> [args...]`; it runs outside the sandbox and returns output and exit code.
Only pnpm scripts listed in the repository's `bkf.json` are allowed, and a script you changed is refused.
Pass arguments, not shell syntax.
Run the checks named in the brief this way before you finish, and fix what fails.


---
## Rules from SKILL
The script added this text from ../../code-work/SKILL.md, as the role guide asked.

# Code work

These are the rules for every change to code. **When you decide the shape of code** (writing a plan or a brief, reviewing a unit, or changing code without a brief), also read [design.md](design.md) before you start: an implementer follows only this page and stays inside its brief, so design decisions reach the code only through you.

## Building

- Code is what the next agent copies: every example that survives spreads. Build the smallest version that works end to end, then extend it. No stopgap meant to be replaced later and no exception "just this once".
- An operation that changes state ends in the same place however often it runs: derive each step from the state that exists, and ask what happens if it runs twice or the previous run stopped halfway.
- One source of truth: each value, rule or contract lives in one place, and the rest, checks and scripts included, reads it instead of keeping a copy. Duplicated logic becomes one function.
- Reuse before building: an existing pattern, dependency or library before a new abstraction.
- Fail loudly: handle an error where something can be done about it, or let it propagate. Never swallow one without a reason a reviewer accepted.
- A bug is one instance of a class: when you fix one, search for the same defect elsewhere (the other apps, the other layers, the same pattern), fix the instances your task covers and name the others in your report.
- No speculative generality: delete abstraction or parameters nobody asked for until a real need shows. A requirement the brief or the design names, such as a second language, is not speculation.
- No middle man: a function that only passes the call on is replaced by a call to the real target.

## Verifying

- Code decides what code can decide: every required behavior has a test, type check or script. Reading code is not evidence.
- A test does not wait in real time: use simulated time, or wait for the event.
- A check must be able to fail: show it failing once before relying on it. Never weaken an existing one, nor silence a lint rule that catches real bugs.
- A check's failure message says where, what is wrong and how to fix it.
- Prove a class, not only the case: a test that finds every instance in the code and asserts the rule on each, so a new instance is covered on its own. Prove the join between two real layers, not only each layer against a double.
- A test must also survive a change that only touches internals: assert what the code's users can observe, with the expected value taken from the requirement.
- Explain a number before acting on it. Before measuring, write down the result that would change the decision; after, rule out what else the number could be measuring.
- Verify on your own, in an isolated environment: start the product, sign in and exercise it with the repository's commands, headless. Never the user's browser, nor a window that takes their focus.

Exempt: prototypes, exploration, documentation, visual experiments, trivial config.

<!-- rules injected by the script -->
