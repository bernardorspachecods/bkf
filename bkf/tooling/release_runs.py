from __future__ import annotations

import dataclasses
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence

WORKFLOW = "bernardorspachecods/bkf/.github/workflows/release.yml@"
CI = "ci.yml"
COMMAND_STEP = "Run the release command"
MAIN = "main"
PER_PAGE = 100
MAX_PAGES = 10
ATTEMPTS = 3
RETRY_DELAYS = (2.0, 4.0)
REQUEST_SECONDS = 30
BOUND_SECONDS = 300
DEFAULT_API = "https://api.github.com"
SHA = re.compile(r"[0-9a-fA-F]{40}")
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
USAGE = ("usage: release_runs.py release <owner/name> <commit> <pin> <tag> [<tag>...] (tags newest first)"
         " or release_runs.py ci|ci-any <owner/name> <commit>")


class FetchError(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class Succeeded:
    url: str


@dataclasses.dataclass(frozen=True)
class Rejected:
    reasons: tuple[str, ...]


class Untouched(Rejected):
    pass


class Changed(Rejected):
    pass


class Pending(Rejected):
    pass


class Unlisted(Rejected):
    pass


@dataclasses.dataclass(frozen=True)
class Unknown:
    cause: str


Fetch = Callable[[str], object]


class _Unanswered(Exception):
    pass


def _field(item: object, key: str, kinds: tuple[type, ...], path: str, where: str) -> object:
    value = item.get(key) if isinstance(item, dict) else None
    present = isinstance(item, dict) and key in item
    if not present or not isinstance(value, kinds) or (isinstance(value, bool) and bool not in kinds):
        names = " or ".join("null" if kind is type(None) else kind.__name__ for kind in kinds)
        raise _Unanswered(
            f"GitHub's answer to {path} is not the expected shape: {where}{key} is missing or not {names};"
            " run the check again, and if it repeats, GitHub's API changed and release_runs.py must follow it"
        )
    return value


def _pages(fetch: Fetch, prefix: str, key: str, what: str) -> list[tuple[str, int, object]]:
    items: list[tuple[str, int, object]] = []
    for page in range(1, MAX_PAGES + 1):
        path = f"{prefix}per_page={PER_PAGE}&page={page}"
        body = fetch(path)
        total = _field(body, "total_count", (int,), path, "")
        batch = _field(body, key, (list,), path, "")
        items.extend((path, index, item) for index, item in enumerate(batch))
        if not batch or len(items) >= total:
            return items
    raise _Unanswered(
        f"GitHub lists over {MAX_PAGES * PER_PAGE} {what}, more than rule R reads;"
        " check the release by hand in the repository's Actions tab"
    )


def _run_ids(fetch: Fetch, repository: str, tag: str, commit: str) -> list[int]:
    prefix = f"repos/{repository}/actions/runs?head_sha={commit}&event=push&"
    ids: list[int] = []
    for path, index, run in _pages(fetch, prefix, "workflow_runs", "push runs at this commit"):
        where = f"workflow_runs[{index}]."
        branch = _field(run, "head_branch", (str, type(None)), path, where)
        run_id = _field(run, "id", (int,), path, where)
        if branch == tag and run_id not in ids:
            ids.append(run_id)
    return ids


def _check_run(fetch: Fetch, repository: str, tag: str, commit: str, pin: str, run_id: int) -> Succeeded | Rejected:
    path = f"repos/{repository}/actions/runs/{run_id}/attempts/1"
    attempt = fetch(path)

    def read(key: str, *kinds: type) -> object:
        return _field(attempt, key, kinds, path, "")

    label = f"run {read('html_url', str)}"
    expected = (("event", "push"), ("head_sha", commit), ("head_branch", tag), ("run_attempt", 1))
    for key, wanted in expected:
        actual = read(key, type(wanted), type(None))
        if actual != wanted:
            return Unlisted((
                f"{label} has {key} {actual!r} where the first attempt of the push of {tag} at {commit}"
                f" has {wanted!r}, so it is not that push; ignore it, and if no other run succeeded, release again",
            ))
    status = read("status", str)
    if status != "completed":
        return Pending((f"{label} is still {status}: wait for it to finish, then check again",))
    reason = _run_problem(fetch, path, attempt, label, pin)
    jobs = _jobs(fetch, f"{path}/jobs?")
    reason = reason or _jobs_problem(jobs, label)
    if reason is None:
        return Succeeded(read("html_url", str))
    kind = Untouched if all(_before_the_command(job) for name, _, job in jobs if _of_bkf(name)) else Changed
    return kind((reason,))


def _run_problem(fetch: Fetch, path: str, attempt: object, label: str, pin: str) -> str | None:
    conclusion = _field(attempt, "conclusion", (str,), path, "")
    if conclusion == "startup_failure":
        return (
            f"{label} did not start (startup_failure): the job that calls bkf's release.yml must grant"
            " contents: write, id-token: write and actions: read; fix the environment's workflow and release again"
        )
    if conclusion != "success":
        return f"{label} ended {conclusion!r}, not 'success': open it, fix what failed and release again"
    calls = []
    for index, entry in enumerate(_field(attempt, "referenced_workflows", (list, type(None)), path, "") or []):
        where = f"referenced_workflows[{index}]."
        if _field(entry, "path", (str,), path, where).lower().startswith(WORKFLOW.lower()):
            calls.append(_field(entry, "sha", (str,), path, where))
    if not calls:
        return (
            f"{label} does not call bkf's release.yml ({WORKFLOW}<sha>): the environment's workflow must call it"
            " as a reusable workflow; fix it and release again"
        )
    for sha in calls:
        if sha.lower() != pin.lower():
            return (
                f"{label} calls bkf's release.yml at {sha}, not at the pinned {pin}: every environment's workflow"
                f" must pin the same bkf commit; pin {pin} and release again"
            )
    return None


def _jobs(fetch: Fetch, prefix: str) -> list[tuple[str, str | None, object]]:
    jobs = []
    for path, index, job in _pages(fetch, prefix, "jobs", "jobs in this run"):
        where = f"jobs[{index}]."
        name = _field(job, "name", (str,), path, where)
        jobs.append((name, _field(job, "conclusion", (str, type(None)), path, where), job))
    return jobs


def _of_bkf(name: str) -> bool:
    return name.endswith(" / release")


def _before_the_command(job: dict) -> bool:
    if job.get("conclusion") == "skipped":
        return True
    steps = job.get("steps")
    if not isinstance(steps, list):
        return False
    if not steps:
        return job.get("status") == "completed"
    return any(isinstance(step, dict) and step.get("name") == COMMAND_STEP and step.get("conclusion") == "skipped"
               for step in steps)


def _jobs_problem(jobs: list[tuple[str, str | None, object]], label: str) -> str | None:
    if not jobs:
        return f"{label} has no jobs: the environment's workflow must hold the job that calls bkf's release.yml; fix it and release again"
    failed = [f"{name!r} ({conclusion or 'no conclusion'})" for name, conclusion, _ in jobs if conclusion != "success"]
    if failed:
        return (
            f"{label} has jobs that did not succeed: {', '.join(failed)}; the environment's workflow must hold only"
            " the job that calls bkf, conditional jobs going to a workflow of their own; fix it and release again"
        )
    if not any(_of_bkf(name) for name, _, _ in jobs):
        return (
            f"{label} has no job of bkf's release workflow (no job name ends with ' / release'): the environment's"
            " workflow must call bkf's release.yml; fix it and release again"
        )
    return None


def confirm(fetch: Fetch, repository: str, tag: str, commit: str, pin: str) -> Succeeded | Rejected | Unknown:
    try:
        run_ids = _run_ids(fetch, repository, tag, commit)
        if not run_ids:
            return Unlisted((
                f"GitHub lists no push run of {tag} at {commit}: it may not be listed yet (wait a minute and check"
                " again), the environment's workflow may not trigger on that tag, Actions may be disabled, the commit"
                " message may skip CI, or the run may have expired; fix the cause and release again",
            ))
        rejected: list[Rejected] = []
        for run_id in run_ids:
            outcome = _check_run(fetch, repository, tag, commit, pin, run_id)
            if isinstance(outcome, Succeeded):
                return outcome
            rejected.append(outcome)
        kinds = {type(outcome) for outcome in rejected}
        kind = next((kind for kind in (Pending, Changed, Untouched) if kind in kinds), Unlisted)
        return kind(tuple(reason for outcome in rejected for reason in outcome.reasons))
    except (FetchError, _Unanswered) as error:
        return Unknown(str(error))


def first_success(
    fetch: Fetch, repository: str, commit: str, pin: str, tags: Sequence[str]
) -> tuple[str, Succeeded] | Rejected | Unknown:
    if not tags:
        return Rejected((f"{commit} has no release tag to check: release it first",))
    reasons: list[str] = []
    for tag in tags:
        result = confirm(fetch, repository, tag, commit, pin)
        if isinstance(result, Succeeded):
            return tag, result
        if isinstance(result, Unknown):
            return result
        reasons.extend(f"{tag}: {reason}" for reason in result.reasons)
    return Rejected(tuple(reasons))


def ci_passed(fetch: Fetch, repository: str, commit: str, branch: str | None = MAIN) -> Succeeded | Rejected | Unknown:
    of_branch = f"branch={branch}&" if branch else ""
    prefix = f"repos/{repository}/actions/workflows/{CI}/runs?head_sha={commit}&event=push&{of_branch}"
    expected = {"head_sha": commit, "event": "push", **({"head_branch": branch} if branch else {})}
    on = f" on {branch}" if branch else ""
    pushes = f"push to {branch}" if branch else "push of this branch"
    reasons: list[str] = []
    try:
        for path, index, run in _pages(fetch, prefix, "workflow_runs", f"push runs of {CI} at this commit"):
            where = f"workflow_runs[{index}]."
            if any(_field(run, key, (str, type(None)), path, where) != wanted for key, wanted in expected.items()):
                continue
            url = _field(run, "html_url", (str,), path, where)
            status = _field(run, "status", (str,), path, where)
            conclusion = _field(run, "conclusion", (str, type(None)), path, where)
            if status != "completed":
                reasons.append(f"run {url} is still {status}: wait for it to finish")
            elif conclusion == "success":
                return Succeeded(url)
            else:
                reasons.append(f"run {url} ended {conclusion!r}, not 'success': open it and fix what failed, or run it again")
    except (FetchError, _Unanswered) as error:
        return Unknown(str(error))
    return Rejected(tuple(reasons) or (
        f"GitHub lists no push run of {CI}{on} at {commit}: it may not be listed yet (wait a minute), {CI} may not"
        f" run on every {pushes}, or the commit message may skip CI",
    ))


def bounded(fetch: Fetch, seconds: float, now: Callable[[], float] = time.monotonic) -> Fetch:
    deadline = now() + seconds

    def limited(path: str) -> object:
        if now() > deadline:
            raise FetchError(
                f"GitHub did not answer within {seconds:g} seconds (stopped before {path});"
                " check https://www.githubstatus.com and run the check again"
            )
        return fetch(path)

    return limited


def _message(error: urllib.error.HTTPError) -> str:
    try:
        body = json.loads(error.read())
    except (ValueError, OSError, http.client.HTTPException):
        return error.reason if isinstance(error.reason, str) else ""
    message = body.get("message") if isinstance(body, dict) else None
    return message if isinstance(message, str) else ""


def http_fetch(api_url: str, token: str, sleep: Callable[[float], None] = time.sleep) -> Fetch:
    root = api_url.rstrip("/")
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    def fetch(path: str) -> object:
        failure = ""
        for attempt in range(ATTEMPTS):
            if attempt:
                sleep(RETRY_DELAYS[attempt - 1])
            request = urllib.request.Request(f"{root}/{path}", headers=headers, method="GET")
            try:
                with urllib.request.urlopen(request, timeout=REQUEST_SECONDS) as response:
                    body = response.read()
            except urllib.error.HTTPError as error:
                status, message = error.code, _message(error)
                failure = f"GitHub answered HTTP {status} to GET {path}: {message or 'no message'}"
                if status == 429 or status >= 500:
                    continue
                if status in (403, 404):
                    failure += (
                        "; the calling job must grant actions: read (without it GitHub answers 403 or 404):"
                        " add it to the job's permissions and run again"
                    )
                else:
                    failure += "; fix the request named here and run again"
                raise FetchError(failure) from None
            except (OSError, http.client.HTTPException) as error:
                failure = f"could not read GET {path} from {root}: {error}"
                continue
            try:
                return json.loads(body)
            except ValueError:
                raise FetchError(
                    f"GitHub's answer to GET {path} is not JSON; check that GITHUB_API_URL ({root}) is GitHub's API"
                    " and run again"
                ) from None
        raise FetchError(f"{failure}, after {ATTEMPTS} attempts; check https://www.githubstatus.com and run again")

    return fetch


def main(argv: Sequence[str], environ: Mapping[str, str]) -> int:
    of_ci = len(argv) == 3 and argv[0] in ("ci", "ci-any")
    if not of_ci and (len(argv) < 5 or argv[0] != "release"):
        print(USAGE, file=sys.stderr)
        return 2
    _, repository, commit, *rest = argv
    pins, tags = rest[:1], rest[1:]
    shapes = [("repository", repository, REPOSITORY), ("commit", commit, SHA), *(("pin", pin, SHA) for pin in pins)]
    for name, value, pattern in shapes:
        if not pattern.fullmatch(value):
            shape = "owner/name" if pattern is REPOSITORY else "a full 40-character SHA"
            print(f"the {name} {value!r} is not {shape}; {USAGE}", file=sys.stderr)
            return 2
    if not all(tags):
        print(f"a tag is empty; {USAGE}", file=sys.stderr)
        return 2
    token = environ.get("GITHUB_TOKEN", "")
    if not token:
        print("GITHUB_TOKEN is not set: pass the job's github.token as GITHUB_TOKEN and run again", file=sys.stderr)
        return 2
    fetch = bounded(http_fetch(environ.get("GITHUB_API_URL") or DEFAULT_API, token), BOUND_SECONDS)
    if of_ci:
        result = ci_passed(fetch, repository, commit, MAIN if argv[0] == "ci" else None)
    else:
        result = first_success(fetch, repository, commit, pins[0], tags)
    if isinstance(result, Unknown):
        print(result.cause, file=sys.stderr)
        return 2
    if isinstance(result, Rejected):
        for reason in result.reasons:
            print(reason, file=sys.stderr)
        return 1
    if isinstance(result, Succeeded):
        print(result.url, file=sys.stderr)
        return 0
    tag, succeeded = result
    print(tag)
    print(succeeded.url, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:], os.environ))
