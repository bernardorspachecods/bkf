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

EXIT_OK = 0
EXIT_DECLINED = 1
EXIT_REFUSED = 2
TARGET = "main"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
ENVIRONMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
RELEASED = "refs/tags/released/"
RELEASE_EXAMPLE = '"release": {"version": 1, "environments": {"<environment>": {"run": "<command>"}}}'


class ReleaseError(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class Release:
    tag: str
    commit: str


@dataclasses.dataclass(frozen=True)
class Choice:
    promoted: Release | None
    last: Release | None
    succeeded: bool
    unsucceeded: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class Plan:
    environment: str
    commit: str
    short: str
    subject: str
    run: str
    after: str | None
    choice: Choice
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
                    "to type y.",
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


def _named(environment: str, releases: list[Release]) -> list[Release]:
    prefix = f"release/{environment}/"
    return sorted((release for release in releases if release.tag.startswith(prefix)),
                  key=lambda release: release.tag, reverse=True)


def choose(environment: str, after: str | None, head: str, records: list[Release], tags: list[Release]) -> Choice:
    promoted = None
    if after is not None:
        promoted = next((record for record in _named(after, records) if record.commit == head), None)
    successes = _named(environment, records)
    ordered = _named(environment, tags)
    if successes:
        last = successes[0]
        recorded = {record.tag for record in records}
        unsucceeded = tuple(tag.tag for tag in ordered if tag.tag > last.tag and tag.tag not in recorded)
        return Choice(promoted, last, True, unsucceeded)
    return Choice(promoted, ordered[0] if ordered else None, False, ())


def _tags(root: Path, environment: str) -> list[Release]:
    names = _output(root, "for-each-ref", "--format=%(refname)", f"refs/tags/release/{environment}/").splitlines()
    return [Release(name.removeprefix("refs/tags/"), _output(root, "rev-parse", f"{name}^{{commit}}")) for name in names]


def _valid_record(root: Path, ref: str) -> str | None:
    if _git(root, "cat-file", "-t", ref).stdout.strip() != "tag":
        return None
    body = _git(root, "cat-file", "tag", ref)
    headers = [line.removeprefix("tag ") for line in body.stdout.splitlines() if line.startswith("tag ")]
    if body.returncode != 0 or not headers or headers[0] != "release/" + ref.removeprefix(RELEASED):
        return None
    if _git(root, "verify-tag", ref).returncode != 0:
        return None
    commit = _git(root, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}")
    return commit.stdout.strip() if commit.returncode == 0 else None


def _records(root: Path) -> list[Release]:
    records = []
    for ref in _output(root, "for-each-ref", "--format=%(refname)", RELEASED).splitlines():
        commit = _valid_record(root, ref)
        if commit is not None:
            records.append(Release("release/" + ref.removeprefix(RELEASED), commit))
    return records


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
    released = _git(root, "fetch", "origin", "+refs/tags/release/*:refs/tags/release/*",
                    f"+{RELEASED}*:{RELEASED}*")
    if released.returncode != 0:
        problems.append(f"git fetch of the release tags and records from origin failed ({_text(released)}): "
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
    choice = choose(environment, after, commit, _records(root), _tags(root, environment))
    if after is not None and choice.promoted is None:
        raise ReleaseError(f"HEAD {short} has no successful release to {after}: run `bkf release {after}`, "
                           "wait for its CI run to pass, and run this again")
    return Plan(
        environment=environment,
        commit=commit,
        short=short,
        subject=_output(root, "log", "-1", "--format=%s"),
        run=run,
        after=after,
        choice=choice,
        tag=f"release/{environment}/{stamp()}",
    )


def _last_lines(choice: Choice) -> list[str]:
    if choice.last is None:
        return ["Last release: none yet"]
    if choice.succeeded:
        return [f"Last successful release: {choice.last.tag}"]
    return [f"Last release: {choice.last.tag} (no success recorded)"]


def _show(root: Path, plan: Plan) -> None:
    choice = plan.choice
    since = choice.last.commit if choice.last else EMPTY_TREE
    log = _output(root, "log", "--oneline", f"{since}..HEAD") if choice.last else _output(root, "log", "--oneline", "HEAD")
    stat = _output(root, "diff", "--stat", since, "HEAD")
    lines = [f"Release {plan.environment} of {TARGET} at {plan.short}: {plan.subject}"]
    if choice.promoted is not None:
        lines.append(f"Promoted from: {choice.promoted.tag}")
    lines += _last_lines(choice)
    if choice.unsucceeded:
        lines += ["Not succeeded (failed or still running):", *(f"  {tag}" for tag in choice.unsucceeded)]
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
