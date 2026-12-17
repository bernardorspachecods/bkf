# Unit 1: rule R, the evidence that a release succeeded, in one standard-library module

## Result

A new module `bkf/tooling/release_runs.py` decides, from GitHub's run history, whether a release tag `release/<environment>/<stamp>` of a commit succeeded. Its text will be embedded verbatim in `.github/workflows/release.yml` by a later unit, so it imports only the Python standard library (Python 3.12), contains no `${{`, no line that is exactly `RULE`, and no trailing whitespace. Tests in `bkf/tooling/tests/test_release_runs.py` prove every condition without network. Stop when the module, its tests, its `py-modules` entry and its line in `bkf/tooling/MAP.md` exist and the gate is green.

### Interface (later units rely on exactly this)

```python
WORKFLOW = "bernardorspachecods/bkf/.github/workflows/release.yml@"

class FetchError(Exception): ...            # the API could not be read; the message says why and what to do

@dataclasses.dataclass(frozen=True)
class Succeeded:
    url: str                                # the run's html_url

@dataclasses.dataclass(frozen=True)
class Rejected:
    reasons: tuple[str, ...]                # each says which run or tag, what was wrong and what to do

@dataclasses.dataclass(frozen=True)
class Unknown:
    cause: str                              # why GitHub could not answer, and what to do

Fetch = Callable[[str], object]             # takes an API path relative to the API root, e.g.
                                            # "repos/o/r/actions/runs?head_sha=…&event=push&per_page=100&page=1",
                                            # returns the parsed JSON, raises FetchError

def confirm(fetch: Fetch, repository: str, tag: str, commit: str, pin: str) -> Succeeded | Rejected | Unknown
def first_success(fetch: Fetch, repository: str, commit: str, pin: str, tags: Sequence[str]) -> tuple[str, Succeeded] | Rejected | Unknown
def bounded(fetch: Fetch, seconds: float, now: Callable[[], float] = time.monotonic) -> Fetch
def http_fetch(api_url: str, token: str, sleep: Callable[[float], None] = time.sleep) -> Fetch
def main(argv: Sequence[str], environ: Mapping[str, str]) -> int
if __name__ == "__main__": raise SystemExit(main(sys.argv[1:], os.environ))
```

`repository` is `owner/name`; `commit` and `pin` are full 40-character SHAs (compare `pin` case-insensitively).

### Rule R, as `confirm` applies it

1. List the push runs of the commit: `repos/{repository}/actions/runs?head_sha={commit}&event=push&per_page=100&page={n}`, from page 1 until the runs read reach `total_count` or a page is empty. More than 10 pages is `Unknown` (say there are over 1000 push runs at this commit). Keep the runs whose `head_branch` equals `tag` exactly; the query filters are not trusted alone. None: `Rejected` with one reason: GitHub lists no push run of the tag at the commit; it may not be listed yet, the environment's workflow may not trigger on that tag, Actions may be disabled, the commit message may skip CI, or the run may have expired.
2. For every such run (a tag can have several, e.g. pushed twice), read `repos/{repository}/actions/runs/{id}/attempts/1` and check, in this order, each failure being that run's reason:
   - `event == "push"`, `head_sha == commit`, `head_branch == tag`, `run_attempt == 1`; otherwise it is not the push of the tag at the commit;
   - `status == "completed"`; otherwise the run is still `<status>`: wait for it to finish;
   - `conclusion == "success"`; `startup_failure` says the run did not start and that the calling job must grant `contents: write`, `id-token: write` and `actions: read`; any other value names it;
   - `referenced_workflows` has an entry whose `path`, compared case-insensitively, starts with `WORKFLOW`; otherwise the run does not call bkf's release.yml;
   - that entry's `sha` equals `pin`; otherwise name both SHAs and say every environment's workflow must pin the same bkf commit.
3. Then read `repos/{repository}/actions/runs/{id}/attempts/1/jobs?per_page=100&page={n}` the same way (all pages until `total_count`) and require: at least one job; every job `conclusion == "success"` (otherwise name the job and its conclusion, and say the environment's workflow must hold only the job that calls bkf, conditional jobs going to a workflow of their own); at least one job whose `name` ends with `" / release"` (otherwise the run has no job of bkf's release workflow).
4. The first run that passes gives `Succeeded(html_url)` (the `html_url` of attempt 1). Otherwise `Rejected` with the reasons of all runs. A `FetchError` anywhere gives `Unknown(str(error))`; a response that is not the expected shape (missing keys, wrong types) gives `Unknown` naming the path, never an exception.

`first_success` tries `tags` in the order given (callers pass newest first) and returns `(tag, Succeeded)` for the first success. It stops at the first `Unknown` and returns it. With no success, it returns `Rejected` with every reason prefixed by its tag.

`bounded` returns a fetch that raises `FetchError` (saying GitHub did not answer within that many seconds) once `now()` passes the start plus `seconds`, checked before each call.

`http_fetch` sends GET `{api_url}/{path}` with `Accept: application/vnd.github+json`, `Authorization: Bearer {token}`, `X-GitHub-Api-Version: 2022-11-28`, a 30 s timeout, and parses JSON. It retries up to three attempts in all on connection errors, timeouts, HTTP 429 and 5xx, sleeping through `sleep` between them; any other HTTP error raises `FetchError` with the status, the path and GitHub's `message`, and for 403 and 404 adds that the calling job must grant `actions: read`. It never sends a body or another method.

`main` is the CI entry: `argv` is `repository commit pin tag...` (tags newest first); `environ` gives `GITHUB_TOKEN` and `GITHUB_API_URL` (default `https://api.github.com`, trailing slash ignored). It calls `first_success` through `bounded(http_fetch(...), 300)`. Exit 0: print only the tag on stdout, and the run URL on stderr. Exit 1 (`Rejected`): each reason on its own line on stderr. Exit 2 (`Unknown`), and for wrong arguments or a missing token: the cause on stderr.

### Real response shapes (recorded live from public repositories)

```json
{"total_count":5,"workflow_runs":[{"id":35975432786,"name":"goreleaser","event":"push","head_branch":"v2.0.2","head_sha":"879f048103adf0214b85943b52d8d65b08d772c5","run_attempt":1,"status":"completed","conclusion":"success","path":".github/workflows/goreleaser.yml","html_url":"https://github.com/o/r/actions/runs/35975432786","referenced_workflows":[{"path":"charmbracelet/meta/.github/workflows/goreleaser.yml@main","ref":"refs/heads/main","sha":"74d6431aa8ede4afe0c2ecf0549554d001fb2d95"}]}]}
```
`…/attempts/1` returns one run object of the same shape. `…/attempts/1/jobs`:
```json
{"total_count":1,"jobs":[{"name":"goreleaser / release","status":"completed","conclusion":"success","run_attempt":1}]}
```
A successful run can hold skipped jobs, including a skipped call of a reusable workflow, which shows only the caller job's name: `{"name":"untrusted","conclusion":"skipped"}`. A run whose jobs were all skipped has `conclusion: "skipped"`. A branch with the tag's name gives the same `head_branch`.

## Start from

- `bkf/tooling/bkf_git.py:51-69`: how bkf already reads `gh` JSON and fails on bad shapes.
- `bkf/tooling/tests/test_release_workflow.py:391-424`: a local `HTTPServer` in a thread, the pattern for testing `http_fetch` and `main` (set `NO_PROXY`).
- `bkf/tooling/pyproject.toml`: add `release_runs` to `py-modules`. `bkf/tooling/MAP.md:95`: add a line for the new file beside `bkf_release.py`, saying when to open it.

## Creates

`bkf/tooling/release_runs.py`
`bkf/tooling/tests/test_release_runs.py`

## Out of scope

`bkf_release.py`, `.github/workflows/release.yml`, their tests and the documents other than MAP.md: later units wire the module in. No network in tests. No git command that changes state (commit, stage, stash, reset, checkout).

## Gate

No gate line of its own: `bkf check --fast` decides.

## Criteria

- One test per condition of R that only that condition fails (event, head_sha, head_branch, attempt, status, each conclusion family incl. `startup_failure`, no reference, other SHA, zero jobs, a skipped job, a failed job, no `" / release"` job), plus: several runs for one tag where a later one succeeds; pagination across pages for runs and for jobs; over 10 pages; malformed responses; `first_success` order and its stop at `Unknown`; `bounded` with a fake clock; `http_fetch` against a local server (headers sent, GET only, retry on 500 with an injected `sleep` that records instead of waiting, 404 message); `main` exit codes 0/1/2 and its stdout holding only the tag.
- The decision code reads no clock and no network except through the injected `fetch`, `now` and `sleep`.
- Every reason and cause tells the reader what to do next.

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
