The new module is in place with its tests, and the gate is green on my last edit (all 3 steps passed in 589 s; the receipt is in `.plan-porteiro/gate.log`).

**Verification**
- **Gate:** the first gate run had one failure, in my own test: it looked up a header case-sensitively, and urllib sends it as `X-github-api-version`. I fixed the test and the next run was green.
- **Local runs:** 39 of the 51 tests pass here. The other 12 start a local server, which this sandbox can't do (no port binding), so they only ran in the gate, where they pass.
- **The tests can fail:** I mutated the module seven ways (pin check off, pagination stopping only at an empty page, `startup_failure` branch off, event check dropped, deadline never checked, attempt check replaced, plus a no-op control). Each real mutation failed 1–2 tests; the control failed none.
- **Embedding:** a test checks that the module's text has no `${{`, no line that is exactly `RULE`, no trailing whitespace, and only standard-library imports. Another runs the file alone with `python -I` against a local server.
- **No clock or network of its own:** a test runs `first_success` with `time.monotonic`, `time.time`, `time.sleep`, `socket.socket` and `urlopen` patched to raise.

**Where it differs from the brief**
- **`referenced_workflows` is `null`:** treated as an empty list, so the run is rejected as "does not call bkf's release.yml". GitHub's schema allows `null` there. If the key is missing entirely, the result is still `Unknown`, as the brief says.
- **Several entries point at bkf's release.yml:** every one of them must pin the same SHA, not just one.
- **Several jobs fail in one run:** they are named in that run's single reason, not only the first.
- **Extras the brief doesn't mention:**
  - The run listing is de-duplicated by run id, in case pages shift while being read.
  - `first_success` with no tags returns a `Rejected` with one reason.
  - `main` checks its arguments (repository is `owner/name`, commit and pin are 40-character SHAs, no empty tag) and exits 2 otherwise.
  - Retries wait 2 s, then 4 s. They don't follow GitHub's `Retry-After` header.

**Left ready, not committed**
- New: `bkf/tooling/release_runs.py` and `bkf/tooling/tests/test_release_runs.py`.
- Edited: `release_runs` added to `py-modules` in `bkf/tooling/pyproject.toml`, and a line for it after `bkf_release.py` in `bkf/tooling/MAP.md`.

**Noticed outside the focus**
- The `tooling-tests` step took about 600 s, and the gate also waited for other sessions' steps before running.
- The first gate request sat unanswered for more than 10 minutes before the runner took it.