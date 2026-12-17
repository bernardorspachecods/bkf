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
PER_PAGE = 100
MAX_PAGES = 10
ATTEMPTS = 3
RETRY_DELAYS = (2.0, 4.0)
REQUEST_SECONDS = 30
BOUND_SECONDS = 300
DEFAULT_API = "https://api.github.com"
SHA = re.compile(r"[0-9a-fA-F]{40}")
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
USAGE = "usage: release_runs.py <owner/name> <commit> <pin> <tag> [<tag>...] (tags newest first)"


class FetchError(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class Succeeded:
    url: str


@dataclasses.dataclass(frozen=True)
class Rejected:
    reasons: tuple[str, ...]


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


def _check_run(fetch: Fetch, repository: str, tag: str, commit: str, pin: str, run_id: int) -> Succeeded | str:
    path = f"repos/{repository}/actions/runs/{run_id}/attempts/1"
    attempt = fetch(path)

    def read(key: str, *kinds: type) -> object:
        return _field(attempt, key, kinds, path, "")

    label = f"run {read('html_url', str)}"
    expected = (("event", "push"), ("head_sha", commit), ("head_branch", tag), ("run_attempt", 1))
    for key, wanted in expected:
        actual = read(key, type(wanted), type(None))
        if actual != wanted:
            return (
                f"{label} has {key} {actual!r} where the first attempt of the push of {tag} at {commit}"
                f" has {wanted!r}, so it is not that push; ignore it, and if no other run succeeded, release again"
            )
    status = read("status", str)
    if status != "completed":
        return f"{label} is still {status}: wait for it to finish, then check again"
    conclusion = read("conclusion", str)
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
    return _check_jobs(fetch, f"{path}/jobs?", label) or Succeeded(read("html_url", str))


def _check_jobs(fetch: Fetch, prefix: str, label: str) -> str | None:
    jobs: list[tuple[str, str | None]] = []
    for path, index, job in _pages(fetch, prefix, "jobs", "jobs in this run"):
        where = f"jobs[{index}]."
        jobs.append((_field(job, "name", (str,), path, where), _field(job, "conclusion", (str, type(None)), path, where)))
    if not jobs:
        return f"{label} has no jobs: the environment's workflow must hold the job that calls bkf's release.yml; fix it and release again"
    failed = [f"{name!r} ({conclusion or 'no conclusion'})" for name, conclusion in jobs if conclusion != "success"]
    if failed:
        return (
            f"{label} has jobs that did not succeed: {', '.join(failed)}; the environment's workflow must hold only"
            " the job that calls bkf, conditional jobs going to a workflow of their own; fix it and release again"
        )
    if not any(name.endswith(" / release") for name, _ in jobs):
        return (
            f"{label} has no job of bkf's release workflow (no job name ends with ' / release'): the environment's"
            " workflow must call bkf's release.yml; fix it and release again"
        )
    return None


def confirm(fetch: Fetch, repository: str, tag: str, commit: str, pin: str) -> Succeeded | Rejected | Unknown:
    try:
        run_ids = _run_ids(fetch, repository, tag, commit)
        if not run_ids:
            return Rejected((
                f"GitHub lists no push run of {tag} at {commit}: it may not be listed yet (wait a minute and check"
                " again), the environment's workflow may not trigger on that tag, Actions may be disabled, the commit"
                " message may skip CI, or the run may have expired; fix the cause and release again",
            ))
        reasons: list[str] = []
        for run_id in run_ids:
            outcome = _check_run(fetch, repository, tag, commit, pin, run_id)
            if isinstance(outcome, Succeeded):
                return outcome
            reasons.append(outcome)
        return Rejected(tuple(reasons))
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
    if len(argv) < 4:
        print(USAGE, file=sys.stderr)
        return 2
    repository, commit, pin, *tags = argv
    for name, value, pattern in (("repository", repository, REPOSITORY), ("commit", commit, SHA), ("pin", pin, SHA)):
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
    result = first_success(fetch, repository, commit, pin, tags)
    if isinstance(result, Unknown):
        print(result.cause, file=sys.stderr)
        return 2
    if isinstance(result, Rejected):
        for reason in result.reasons:
            print(reason, file=sys.stderr)
        return 1
    tag, succeeded = result
    print(tag)
    print(succeeded.url, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:], os.environ))
