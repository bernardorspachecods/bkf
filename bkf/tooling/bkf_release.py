from __future__ import annotations

import argparse
import dataclasses
import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import bkf_common
import merge_git
import release_runs

EXIT_OK = 0
EXIT_DECLINED = 1
EXIT_REFUSED = 2
TARGET = "main"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
ENVIRONMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
RELEASE_EXAMPLE = '"release": {"version": 1, "environments": {"<environment>": {"run": "<command>"}}}'
GH = "gh"
GH_SECONDS = 60
GITHUB_SECONDS = 120
SUMMARY_TAGS = 10
NAME = r"(?P<repository>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?"
ORIGINS = (
    re.compile(rf"https://[^/]+/{NAME}"),
    re.compile(rf"git@[^:/]+:{NAME}"),
    re.compile(rf"ssh://git@[^/:]+(?::[0-9]+)?/{NAME}"),
)
_OWNER, _REPOSITORY, _CALLED = release_runs.WORKFLOW.split("/", 2)
PIN = re.compile(rf"(?<![A-Za-z0-9_.-])(?i:{re.escape(_OWNER)}/{re.escape(_REPOSITORY)})/{re.escape(_CALLED)}"
                 r"([0-9a-fA-F]{40})(?![0-9A-Za-z_])")


class ReleaseError(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class Release:
    tag: str
    commit: str


class Unchecked(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class Promotion:
    tag: str
    url: str


@dataclasses.dataclass(frozen=True)
class History:
    newest: Release | None
    success: tuple[Release, str] | None = None
    rejected: tuple[tuple[str, str], ...] = ()
    unchecked: str | None = None


@dataclasses.dataclass(frozen=True)
class Plan:
    environment: str
    commit: str
    short: str
    subject: str
    run: str
    after: str | None
    promoted: Promotion | None
    history: History
    tag: str


@dataclasses.dataclass(frozen=True)
class Declaration:
    run: str | None = None
    after: str | None = None
    off: str | None = None
    problem: str | None = None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bkf release",
        description="Create the signed release tag of an environment at the commit of main, verify it and push it to "
                    "origin. The CI workflow runs the release from that tag. Run it in your own terminal: it asks you "
                    "to type y. A promotion (an environment with after) asks GitHub with gh whether the release it "
                    "promotes succeeded; the summary asks it too, and goes on without it when gh cannot answer.",
    )
    parser.add_argument("environment", metavar="ENVIRONMENT", help="an environment declared in the release section of bkf.json")
    return parser


def stamp() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _git(root: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(["git", "-C", str(root), *arguments], capture_output=True, text=True, check=False)
    except OSError as error:
        raise ReleaseError(f"git is not available: {error}") from None


def _text(result: subprocess.CompletedProcess[str]) -> str:
    return (result.stderr or result.stdout).strip()


def _output(root: Path, *arguments: str) -> str:
    result = _git(root, *arguments)
    if result.returncode != 0:
        raise ReleaseError(f"git {' '.join(arguments)} failed: {_text(result)}")
    return result.stdout.strip()


def _config(root: Path, key: str) -> str:
    return _git(root, "config", "--get", key).stdout.strip()


def _short(sha: str | None) -> str:
    return sha[:12] if sha else "(none)"


def _declared_run(root: Path, environment: str) -> Declaration:
    shown = _git(root, "show", "HEAD:bkf.json")
    if shown.returncode != 0:
        return Declaration()
    try:
        data = json.loads(shown.stdout)
    except ValueError:
        return Declaration()
    if not isinstance(data, dict):
        return Declaration()
    try:
        reason = bkf_common.off_reason(data, "release")
    except ValueError as exc:
        raise ReleaseError(str(exc)) from None
    if reason is not None:
        return Declaration(off=reason)
    release = data.get("release")
    if not isinstance(release, dict) or type(release.get("version")) is not int or release["version"] not in (1, 2):
        return Declaration()
    environments = release.get("environments")
    entry = environments.get(environment) if isinstance(environments, dict) else None
    run = entry.get("run") if isinstance(entry, dict) else None
    run = run if isinstance(run, str) and run.strip() else None
    if not isinstance(entry, dict) or "after" not in entry:
        return Declaration(run=run)
    if release["version"] == 1:
        return Declaration(run=run, problem=(
            f"bkf.json declares environments.{environment}.after, which needs release.version 2: set release.version to 2, "
            f"commit it on {TARGET}, push it and run this again"))
    target = entry["after"]
    names = environments if isinstance(environments, dict) else {}
    if not isinstance(target, str) or target == environment or target not in names:
        return Declaration(run=run, problem=(
            f"environments.{environment}.after must name another environment of release.environments: fix it in bkf.json, "
            f"commit it on {TARGET}, push it and run this again"))
    return Declaration(run=run, after=target)


def _signed(root: Path, ref: str) -> str | None:
    if _git(root, "cat-file", "-t", ref).stdout.strip() != "tag":
        return None
    body = _git(root, "cat-file", "tag", ref)
    headers = [line.removeprefix("tag ") for line in body.stdout.splitlines() if line.startswith("tag ")]
    if body.returncode != 0 or not headers or headers[0] != ref.removeprefix("refs/tags/"):
        return None
    if _git(root, "verify-tag", ref).returncode != 0:
        return None
    commit = _git(root, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}")
    return commit.stdout.strip() if commit.returncode == 0 else None


def _signed_tags(root: Path, environment: str, commit: str | None = None, limit: int | None = None) -> list[Release]:
    refs = sorted(_output(root, "for-each-ref", "--format=%(refname)", f"refs/tags/release/{environment}/").splitlines(),
                  reverse=True)
    releases: list[Release] = []
    for ref in refs:
        if limit is not None and len(releases) == limit:
            break
        if commit is not None and _git(root, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}").stdout.strip() != commit:
            continue
        signed = _signed(root, ref)
        if signed is not None:
            releases.append(Release(ref.removeprefix("refs/tags/"), signed))
    return releases


def _github(root: Path) -> str:
    url = _config(root, "remote.origin.url")
    for origin in ORIGINS:
        found = origin.fullmatch(url)
        if found:
            return found["repository"]
    raise Unchecked(f"origin ({url or 'not set'}) is not a GitHub repository, so GitHub cannot say whether a release "
                    "succeeded: point origin at the GitHub repository whose workflows run the release with "
                    "`git remote set-url origin https://github.com/<owner>/<name>.git`")


def _pin(root: Path, commit: str) -> str:
    found = _git(root, "grep", "-h", "-I", "-i", "-F", "-e", release_runs.WORKFLOW, commit, "--", ".github/workflows/")
    if found.returncode not in (0, 1):
        raise ReleaseError(f"git grep for bkf's release.yml at {_short(commit)} failed: {_text(found)}")
    pins = sorted({pin.lower() for line in found.stdout.splitlines() for pin in PIN.findall(line)})
    if not pins:
        raise Unchecked(f"the workflows at {_short(commit)} do not pin bkf's release.yml to a full commit SHA: call "
                        f"{release_runs.WORKFLOW}<40-character commit SHA> in .github/workflows/, commit it on "
                        f"{TARGET} and push it")
    if len(pins) > 1:
        raise Unchecked(f"the workflows at {_short(commit)} pin bkf's release.yml at {', '.join(pins)}: every "
                        "environment's workflow must pin the same bkf commit; pin one of them in every workflow of "
                        f".github/workflows/, commit it on {TARGET} and push it")
    return pins[0]


def _gh(path: str) -> object:
    command = [GH, "api", "--hostname", "github.com", "-H", "Accept: application/vnd.github+json",
               "-H", "X-GitHub-Api-Version: 2022-11-28", path]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=GH_SECONDS, check=False)
    except FileNotFoundError:
        raise release_runs.FetchError(f"gh is not installed ({GH} was not found): install it with `brew install gh` "
                                      "and sign in with `gh auth login`") from None
    except subprocess.TimeoutExpired:
        raise release_runs.FetchError(f"gh api {path} did not answer within {GH_SECONDS} seconds: check "
                                      "https://www.githubstatus.com and your network") from None
    except OSError as error:
        raise release_runs.FetchError(f"gh could not run ({error}): install it with `brew install gh` and sign in "
                                      "with `gh auth login`") from None
    if result.returncode != 0:
        raise release_runs.FetchError(f"gh api {path} failed ({_text(result) or f'exit {result.returncode}'}): check "
                                      "`gh auth status`; a 404 means the signed-in account cannot see this repository")
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise release_runs.FetchError(f"gh api {path} printed something that is not JSON: check `gh --version` and "
                                      "`gh auth status`") from None


def _github_fetch() -> release_runs.Fetch:
    return release_runs.bounded(_gh, GITHUB_SECONDS)


def _promotion(root: Path, after: str, head: str, short: str) -> Promotion:
    candidates = _signed_tags(root, after, commit=head)
    if not candidates:
        raise ReleaseError(f"HEAD {short} has no successful release to {after}: run `bkf release {after}`, "
                           "wait for its CI run to pass, and run this again")
    try:
        repository = _github(root)
        pin = _pin(root, head)
    except Unchecked as unchecked:
        raise ReleaseError(f"GitHub cannot confirm the release of HEAD {short} to {after}: {unchecked}; then run "
                           f"`bkf release {after}`, wait for its CI run to pass, and run this again") from None
    result = release_runs.first_success(_github_fetch(), repository, head, pin, [tag.tag for tag in candidates])
    if isinstance(result, release_runs.Unknown):
        raise ReleaseError(f"GitHub could not confirm the release of HEAD {short} to {after}: {result.cause}; "
                           "run this again when GitHub answers")
    if isinstance(result, release_runs.Rejected):
        reasons = "".join(f"\n  {reason}" for reason in result.reasons)
        raise ReleaseError(f"GitHub does not confirm that a release of HEAD {short} to {after} succeeded:{reasons}\n"
                           "Do what the reason says, then run this again.")
    tag, succeeded = result
    return Promotion(tag, succeeded.url)


def _history(root: Path, environment: str) -> History:
    tags = _signed_tags(root, environment, limit=SUMMARY_TAGS)
    if not tags:
        return History(None)
    rejected: list[tuple[str, str]] = []
    fetch = _github_fetch()
    for release in tags:
        try:
            outcome = release_runs.confirm(fetch, _github(root), release.tag, release.commit, _pin(root, release.commit))
        except Unchecked as unchecked:
            outcome = release_runs.Unknown(str(unchecked))
        if isinstance(outcome, release_runs.Succeeded):
            return History(tags[0], (release, outcome.url), tuple(rejected))
        if isinstance(outcome, release_runs.Unknown):
            return History(tags[0], None, tuple(rejected), outcome.cause)
        rejected.append((release.tag, outcome.reasons[0]))
    return History(tags[0], None, tuple(rejected))


def _refusals(root: Path, environment: str) -> tuple[list[str], str | None, str | None]:
    problems: list[str] = []
    branch = merge_git.branch_of(root)
    if branch != TARGET:
        problems.append(f"you are on {branch or 'a detached HEAD'}, not {TARGET}: run `git switch {TARGET}` and run this again")
    if not merge_git.is_clean(root):
        problems.append("there are changes to commit: commit them on main or set them aside, then run this again")
    fetched = _git(root, "fetch", "origin", TARGET)
    if fetched.returncode != 0:
        problems.append(f"git fetch origin {TARGET} failed ({_text(fetched)}): check the origin remote with `git remote -v`")
    else:
        head = merge_git.head_of(root)
        remote = merge_git.ref_sha(root, f"refs/remotes/origin/{TARGET}")
        if head is None or head != remote:
            problems.append(f"HEAD {_short(head)} is not origin/{TARGET} {_short(remote)}: push with `git push origin {TARGET}`, "
                            f"or update with `git pull --ff-only origin {TARGET}`, then run this again")
    released = _git(root, "fetch", "origin", "+refs/tags/release/*:refs/tags/release/*")
    if released.returncode != 0:
        problems.append(f"git fetch of the release tags from origin failed ({_text(released)}): "
                        "check the origin remote with `git remote -v`")
    declaration = _declared_run(root, environment)
    if declaration.off is not None:
        problems.append(f"the repository turned the release off ({declaration.off}): there is nothing to release")
    elif declaration.run is None:
        problems.append(f"bkf.json at HEAD does not declare this release: add {RELEASE_EXAMPLE} with "
                        f"environments.{environment}, commit it on {TARGET}, push it and run this again")
    if declaration.problem is not None:
        problems.append(declaration.problem)
    if _config(root, "gpg.format") != "ssh" or not _config(root, "user.signingkey"):
        problems.append("git does not sign with an SSH key: run `git config gpg.format ssh` and "
                        "`git config user.signingkey <path to your private key>`, then run this again")
    return problems, declaration.run, declaration.after


def _plan(root: Path, environment: str, run: str, after: str | None) -> Plan:
    commit = _output(root, "rev-parse", "HEAD")
    short = _output(root, "rev-parse", "--short", "HEAD")
    promoted = _promotion(root, after, commit, short) if after is not None else None
    return Plan(
        environment=environment,
        commit=commit,
        short=short,
        subject=_output(root, "log", "-1", "--format=%s"),
        run=run,
        after=after,
        promoted=promoted,
        history=_history(root, environment),
        tag=f"release/{environment}/{stamp()}",
    )


def _last_lines(history: History) -> list[str]:
    if history.newest is None:
        return ["Last release: none yet"]
    if history.success is not None:
        release, url = history.success
        lines = [f"Last successful release: {release.tag} (GitHub run {url})"]
    else:
        lines = [f"Last release: {history.newest.tag}"]
    if history.rejected:
        lines += ["Not succeeded:", *(f"  {tag}: {reason}" for tag, reason in history.rejected)]
    if history.unchecked is not None:
        lines.append(f"Success not checked: {history.unchecked}")
    elif history.success is None:
        lines.append(f"No success among the last {len(history.rejected)} releases")
    return lines


def _show(root: Path, plan: Plan) -> None:
    history = plan.history
    base = history.success[0] if history.success is not None else history.newest
    since = base.commit if base else EMPTY_TREE
    log = _output(root, "log", "--oneline", f"{since}..HEAD") if base else _output(root, "log", "--oneline", "HEAD")
    stat = _output(root, "diff", "--stat", since, "HEAD")
    lines = [f"Release {plan.environment} of {TARGET} at {plan.short}: {plan.subject}"]
    if plan.promoted is not None:
        lines.append(f"Promoted from: {plan.promoted.tag} (GitHub run {plan.promoted.url})")
    lines += _last_lines(history)
    lines += [
        f"CI runs: {plan.run}",
        "",
        "Commits:",
        log or "  none since the last release",
        "",
        "Files:",
        stat or "  no file changes",
        "",
        f"This creates the signed tag {plan.tag} at {plan.short} and pushes it to origin.",
    ]
    print("\n".join(lines))


def _confirmed() -> bool:
    sys.stdout.write("Type y to release, anything else cancels: ")
    sys.stdout.flush()
    return sys.stdin.readline().strip() == "y"


def _publish(root: Path, plan: Plan) -> int:
    _output(root, "tag", "-s", "-m", f"release {plan.environment}", plan.tag, plan.commit)
    verified = _git(root, "verify-tag", plan.tag)
    if verified.returncode != 0:
        _output(root, "tag", "-d", plan.tag)
        return _refuse(f"git verify-tag rejected the new tag, so it was deleted: {_text(verified)}. "
                       "Check gpg.ssh.allowedSignersFile.")
    pushed = _git(root, "push", "origin", plan.tag)
    if pushed.returncode != 0:
        return _refuse(f"the tag {plan.tag} is local but the push failed ({_text(pushed)}): push it with "
                       f"`git push origin {plan.tag}`, or delete it with `git tag -d {plan.tag}`")
    print(f"Released {plan.environment} as {plan.tag} at {plan.short}.")
    return EXIT_OK


def _refuse(message: str) -> int:
    print(f"bkf release: {message}", file=sys.stderr)
    return EXIT_REFUSED


def main(argv: list[str] | None = None, directory: str | Path | None = None) -> int:
    args = build_parser().parse_args(argv)
    environment = args.environment
    if not ENVIRONMENT.fullmatch(environment):
        return _refuse(f"{environment!r} is not an environment name: use letters, digits, '-' and '_', "
                       "starting with a letter or digit")
    if not sys.stdin.isatty():
        return _refuse("a person approves a release at a terminal, so an agent or a script cannot run it: "
                       f"run `bkf release {environment}` in your own terminal")
    try:
        top = merge_git.toplevel(directory or os.getcwd())
        if top is None:
            return _refuse("run it inside a git repository")
        root = Path(top).resolve()
        problems, run, after = _refusals(root, environment)
        if problems or run is None:
            for problem in problems:
                print(f"bkf release: {problem}", file=sys.stderr)
            return EXIT_REFUSED
        plan = _plan(root, environment, run, after)
        _show(root, plan)
        if not _confirmed():
            print("Cancelled: nothing was created.")
            return EXIT_DECLINED
        return _publish(root, plan)
    except (ReleaseError, merge_git.GitError) as error:
        return _refuse(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
