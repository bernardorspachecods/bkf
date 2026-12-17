# Unit 2: bkf release reads promotion and the summary from GitHub's run history

## Result

`bkf release <environment>` (`bkf/tooling/bkf_release.py`) stops using the `refs/tags/released/*` records. It only counts signed release tags, confirms them through rule R (`release_runs`, unit 1) with the user's own `gh`, refuses a promotion that GitHub does not confirm, and builds the summary's "last successful release" from the same rule. A release without `after` keeps working without `gh`. Stop when `bkf/tooling/tests/test_release.py` proves the behaviour below and the gate is green.

## Receives

`bkf/tooling/release_runs.py` exists with: `confirm(fetch, repository, tag, commit, pin)` and `first_success(fetch, repository, commit, pin, tags)` returning `Succeeded(url)`, `Rejected(reasons)` or `Unknown(cause)` (`first_success` returns `(tag, Succeeded)` on success and stops at the first `Unknown`); `bounded(fetch, seconds, now=time.monotonic)`; `FetchError`; `WORKFLOW = "bernardorspachecods/bkf/.github/workflows/release.yml@"`. A `Fetch` takes an API path relative to the API root (e.g. `repos/o/r/actions/runs?head_sha=…`) and returns parsed JSON or raises `FetchError`.
```premise
grep -q "def first_success" bkf/tooling/release_runs.py
```

## Behaviour

1. **Signed tags only.** A tag `refs/tags/release/<env>/<stamp>` counts, for the promotion and for the summary, only when it is an annotated tag object, its first `tag` header equals its ref name without `refs/tags/`, and `git verify-tag` passes with the user's git configuration. This replaces `_valid_record`, now applied to release tags, and fixes a bug on main today: `_tags` takes any tag, so an unsigned `release/prod/99990101T000000Z` at HEAD becomes the last release and hides every commit from the summary.
2. **No records.** Remove `RELEASED`, the fetch of `refs/tags/released/*`, `_records` and the record path of `choose`. Keep fetching `+refs/tags/release/*:refs/tags/release/*`.
3. **The repository** is `owner/name` taken from the raw `git config --get remote.origin.url` (forms `https://<host>/owner/name(.git)`, `git@<host>:owner/name(.git)`, `ssh://git@<host>[:port]/owner/name(.git)`); the host is ignored, because bkf's workflow lives on github.com, so an SSH alias such as `github-work` still works. Not parseable: a promotion is refused saying origin is not a GitHub repository; the summary says the success was not checked.
4. **The pin** at a commit is the one distinct SHA found by `git grep` at that commit in `.github/workflows/` for `bernardorspachecods/bkf/.github/workflows/release.yml@<40 hex>` (owner and repository case-insensitive). None: say the workflows at that commit do not pin bkf's release.yml to a full commit SHA. More than one: say every environment's workflow must pin the same bkf commit.
5. **gh.** A module constant `GH = "gh"` (tests patch it). The fetch runs `[GH, "api", "--hostname", "github.com", "-H", "Accept: application/vnd.github+json", "-H", "X-GitHub-Api-Version: 2022-11-28", path]` with a 60 s timeout and never passes `-f`, `-F`, `-X` or `--method`, so it stays a GET. Raise `release_runs.FetchError` when gh is missing (install it with `brew install gh` and sign in with `gh auth login`), exits non-zero (show its stderr; check `gh auth status`; a 404 means the signed-in account cannot see this repository), times out, or prints something that is not JSON. Each use goes through `bounded(..., 120)`.
6. **Promotion** (`after` declared): the candidates are the signed tags `release/<after>/*` whose commit is HEAD, newest first. None: refuse as today (`HEAD <short> has no successful release to <after>: run \`bkf release <after>\`, wait for its CI run to pass, and run this again`). Otherwise `first_success` with the pin at HEAD: `Succeeded` makes it the promotion; `Rejected` refuses, listing the reasons; `Unknown` refuses with the cause and says to run this again when GitHub answers. Missing repository or pin also refuses. All of this happens before the summary and the `y`. The summary line becomes `Promoted from: <tag> (GitHub run <url>)`.
7. **Summary.** Take the signed tags `release/<env>/*`, newest first, at most 10, and `confirm` each with the pin at its own commit, stopping at the first `Succeeded` or `Unknown`:
   - a success: `Last successful release: <tag> (GitHub run <url>)`, the diff from its commit, and the tags above it under `Not succeeded:` as `  <tag>: <first reason>`;
   - an `Unknown` (gh missing or failing, origin not GitHub, no pin at that commit): the rejected tags seen so far under `Not succeeded:`, then `Success not checked: <cause>`, and the diff from the newest signed tag;
   - ten rejected and none succeeded: `No success among the last 10 releases`, the diff from the newest signed tag;
   - no signed tag: `Last release: none yet`, as today.
   Without `after`, gh is never required: the release proceeds in every case above.
8. The argparse description adds that a promotion asks GitHub with `gh`.

## Start from

- `bkf/tooling/bkf_release.py:143-187` (`_named`, `choose`, `_tags`, `_valid_record`, `_records`), `:190-241` (`_refusals`, `_plan`), `:244-274` (`_last_lines`, `_show`).
- `bkf/tooling/tests/test_release.py:30-111` (the fixture with a local bare origin), `:164-270` (promotion and summary tests to rewrite).
- Tests reach "GitHub" through a fake `gh`: a small executable script written into the test's temp folder, with `bkf_release.GH` patched to its path. It serves a JSON response per API path from a file it reads, logs each argument list, and exits non-zero on any argument that would make `gh api` send a body or another method (`-f`, `-F`, `-X`, `--method`, `--input`). Make origin look like GitHub without network: set `remote.origin.url` to `https://github.com/owner/app.git` and `url.<the bare origin path>.insteadOf` to that URL, so fetch and push still reach the local bare repository. Commit a `.github/workflows/release-staging.yml` in the fixture that pins `bernardorspachecods/bkf/.github/workflows/release.yml@<40 hex>`.
- Pitfall: `git remote get-url` applies `insteadOf`; read the raw value with `git config --get remote.origin.url`.

## Out of scope

`release_runs.py` (report a defect in it instead of changing it), `.github/workflows/release.yml` and its tests, and the documents (another unit rewrites the `bkf release` section of commands.md). No network in tests. No git command that changes state in your checkout (commit, stage, stash, reset, checkout).

## Gate

No gate line of its own: `bkf check --fast` decides.

## Criteria

- Tests, through the fake gh, for: a confirmed promotion and its summary line; refusals for no signed candidate, an unsigned or misnamed or other-commit candidate, a rejected run (its reason shown), gh missing, gh failing, origin not GitHub, no pin, two pins; the summary with a success and newer failures, with an `Unknown`, with ten failures, without gh on a release that has no `after` (it still creates the tag); the unsigned future-dated tag that no longer hides the commits; the fake gh never asked for anything but GET.
- A refusal creates no tag, locally or on origin, as the existing tests assert.
- Every refusal says what to do next.
