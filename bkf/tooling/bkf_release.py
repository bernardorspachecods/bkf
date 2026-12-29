from __future__ import annotations

import argparse
import dataclasses
import datetime
import functools
import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import bkf_check
import bkf_common
import check_plan
import check_store
import merge_git
import release_history
import release_runs
import release_section
import vault_section
import vault_store
from release_history import History, Release
from unit_errors import RunError

EXIT_OK = 0
EXIT_DECLINED = 1
EXIT_REFUSED = 2
TARGET = "main"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
ENVIRONMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
PARAM_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
PARAM_VALUE = re.compile(r"[ -~]{0,1024}")
PARAM_MAX = 20
RELEASE_EXAMPLE = '"release": {"version": 1, "environments": {"<environment>": {"run": "<command>"}}}'
GH = "gh"
GH_SECONDS = 60
GITHUB_SECONDS = 120
RELEASE = release_section.RELEASE
STATUS = release_section.STATUS
ROLLBACK = release_section.ROLLBACK
HOTFIX = release_section.HOTFIX
CI_WORKFLOW = f".github/workflows/{release_runs.CI}"
REASON_MAX = 500
TAG_NAME = re.compile(r"release/(?P<environment>[A-Za-z0-9_-]+)/(?P<stamp>[0-9]{8}T[0-9]{6}Z)"
                      rf"(?:-(?P<operation>{release_section.OPERATION.pattern}))?")
SKIPS_CI = re.compile(r"\[(?:skip ci|ci skip|no ci|skip actions|actions skip)\]|\nskip-checks: ?true\s*\Z")
RELEASE_TAGS = "+refs/tags/release/*:refs/tags/release/*"
PINNED_VERIFICATION = ("gpg.format=ssh", "gpg.ssh.program=ssh-keygen", "gpg.openpgp.program=false", "gpg.x509.program=false")
NAME = r"(?P<repository>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?"
ORIGINS = (
    re.compile(rf"https://[^/]+/{NAME}"),
    re.compile(rf"git@[^:/]+:{NAME}"),
    re.compile(rf"ssh://git@[^/:]+(?::[0-9]+)?/{NAME}"),
)
_OWNER, _REPOSITORY, _CALLED = release_runs.WORKFLOW.split("/", 2)
BKF = f"{_OWNER}/{_REPOSITORY}"
VAULT_FOLDER = "bkf/tooling"
VAULT_PROGRAM = "vault_ci.py"
PIN = re.compile(rf"(?<![A-Za-z0-9_.-])(?i:{re.escape(_OWNER)}/{re.escape(_REPOSITORY)})/{re.escape(_CALLED)}"
                 r"([0-9a-fA-F]{40})(?![0-9A-Za-z_])")


class ReleaseError(Exception):
    pass


class Unchecked(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class Promotion:
    tag: str
    url: str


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
    vault_changes: tuple[str, ...]
    tag: str
    left: tuple[tuple[str, release_history.Attempt], ...]

    @property
    def by_name(self) -> bool:
        return bool(self.vault_changes or self.left)


@dataclasses.dataclass(frozen=True)
class Way:
    source: release_history.Entry
    target: release_history.Entry
    unconfirmed: str | None = None
    below: release_history.Entry | None = None


@dataclasses.dataclass(frozen=True)
class Operation:
    environment: str
    name: str
    commit: str
    short: str
    subject: str
    run: str
    reason: str | None
    history: History
    vault_changes: tuple[str, ...]
    tag: str
    way: Way | None

    @property
    def by_name(self) -> bool:
        return bool(self.vault_changes or (self.way and self.way.unconfirmed))


@dataclasses.dataclass(frozen=True)
class Hotfix(Operation):
    base: release_history.Entry
    live_unknown: bool
    ci: str | None
    after: str | None

    @property
    def by_name(self) -> bool:
        return bool(self.vault_changes or self.live_unknown)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bkf release",
        description="Create the signed release tag of an environment at the commit of main, verify it and push it to "
                    "origin. The CI workflow runs the release, or the operation that bkf.json declares, from that tag. "
                    "When an environment is broken, first put back what worked or stop the damage, with an operation "
                    "that bkf.json declares, and correct it afterwards: an operation runs from origin/main whatever the "
                    "checkout holds, and does not wait for CI. A hotfix releases HEAD of a branch that starts at the commit "
                    "the environment runs, without what main has waiting. A person approves in their own terminal, where it asks "
                    "to type y, or the environment's name when the vault section of bkf.json changed since its newest "
                    "successful release, when a release brings back code that was rolled back, or when GitHub does not "
                    "confirm what a rollback or a hotfix stands on. A promotion (an environment with after) asks GitHub with gh whether the release it "
                    "promotes succeeded; the summary asks it too, and goes on without it when gh cannot answer. Without a "
                    "terminal, as an agent runs it, it shows the summary, creates nothing, says what to run and exits 2.",
        epilog="What the release or operation command printed, such as the result of a query, is read with gh run view --log.",
    )
    parser.add_argument("environment", metavar="ENVIRONMENT", help="an environment declared in the release section of bkf.json")
    parser.add_argument("operation", metavar="OPERATION", nargs="?", default=RELEASE,
                        help=f"an operation of the environment declared in bkf.json; left out, it is {RELEASE}. {STATUS} only "
                             "says what the environment runs and which way out there is, without a terminal too")
    parser.add_argument("--reason", metavar="TEXT",
                        help=f"why, signed into the tag of an operation: one line of at most {REASON_MAX} characters; "
                             "left out, it is asked for")
    parser.add_argument("--to", metavar="TAG",
                        help=f"the release or hotfix tag that a {ROLLBACK} puts back; left out, it is what the release tags and "
                             "GitHub say ran before")
    parser.add_argument("--base", metavar="TAG",
                        help=f"for {HOTFIX}, when what the environment runs is not known: the release or hotfix tag it runs")
    parser.add_argument("--param", action="append", default=[], metavar="KEY=VALUE",
                        help="a parameter signed into the tag; the command receives it as BKF_PARAM_<KEY> "
                             f"(repeatable, at most {PARAM_MAX}; key: letters, digits and '_', starting with a letter, "
                             "at most 64; value: printable ASCII, at most 1024)")
    return parser


def parse_params(raw: list[str]) -> list[tuple[str, str]]:
    if len(raw) > PARAM_MAX:
        raise ReleaseError(f"{len(raw)} parameters given; at most {PARAM_MAX} are allowed: remove some --param")
    params: list[tuple[str, str]] = []
    for item in raw:
        key, separator, value = item.partition("=")
        if not separator or not PARAM_KEY.fullmatch(key):
            raise ReleaseError(f"the parameter key in {item!r} is not valid: write --param KEY=VALUE with a key of "
                               "letters, digits and '_', starting with a letter, at most 64 characters")
        if not PARAM_VALUE.fullmatch(value):
            raise ReleaseError(f"the value of parameter {key} is not valid: use printable ASCII (space to ~) "
                               "of at most 1024 characters")
        if any(key == known for known, _ in params):
            raise ReleaseError(f"the parameter {key} is given twice: give each key once")
        params.append((key, value))
    return params


def check_reason(reason: str) -> str:
    reason = reason.strip()
    if not 0 < len(reason) <= REASON_MAX or not reason.isprintable():
        raise ReleaseError(f"the reason is not valid: write one line of printable text, 1 to {REASON_MAX} characters")
    return reason


def tag_name(environment: str, operation: str = RELEASE) -> str:
    return f"release/{environment}/{stamp()}" + ("" if operation == RELEASE else f"-{operation}")


def read_tag_name(tag: str) -> re.Match[str] | None:
    return TAG_NAME.fullmatch(tag)


def tag_message(environment: str, params: list[tuple[str, str]], operation: str = RELEASE, reason: str | None = None,
                way: Way | None = None, base: str | None = None) -> str:
    facts = [] if reason is None else [("bkf.reason", reason)]
    if way is not None:
        facts += [("bkf.from", way.source.tag), ("bkf.to", way.target.tag)]
    if base is not None:
        facts.append(("bkf.base", base))
    body = [f"{key}={value}" for key, value in (*facts, *params)]
    lines = [f"{operation} {environment}", *(["", *body] if body else [])]
    return "".join(f"{line}\n" for line in lines)


def stamp() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _git(root: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(["git", "-C", str(root), *arguments], capture_output=True, text=True, check=False,
                              env={**os.environ, "GIT_NO_REPLACE_OBJECTS": "1"})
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


def _declaration(root: Path, revision: str, environment: str) -> release_section.Declaration:
    shown = _git(root, "show", f"{revision}:{bkf_common.DECLARATION_NAME}")
    if shown.returncode != 0:
        return release_section.Declaration()
    try:
        content = json.loads(shown.stdout)
    except ValueError:
        return release_section.Declaration()
    try:
        declaration = release_section.parse(content, environment)
    except ValueError as exc:
        raise ReleaseError(str(exc)) from None
    if declaration.problem is None:
        return declaration
    return dataclasses.replace(declaration, problem=f"{declaration.problem}, commit it on {TARGET}, push it and run this again")


def _verify_tag(root: Path, ref: str) -> subprocess.CompletedProcess[str]:
    if not vault_store.SIGNERS.is_file():
        raise ReleaseError(f"{vault_store.SIGNERS} is missing, so no signature can be checked: restore it in the clone of bkf")
    settings = (*PINNED_VERIFICATION, f"gpg.ssh.allowedSignersFile={vault_store.SIGNERS}")
    return _git(root, *(part for setting in settings for part in ("-c", setting)), "verify-tag", ref)


def _signed(root: Path, ref: str) -> str | None:
    if _git(root, "cat-file", "-t", ref).stdout.strip() != "tag":
        return None
    body = _git(root, "cat-file", "tag", ref)
    headers = [line.removeprefix("tag ") for line in body.stdout.splitlines() if line.startswith("tag ")]
    if body.returncode != 0 or not headers or headers[0] != ref.removeprefix("refs/tags/"):
        return None
    if _verify_tag(root, ref).returncode != 0:
        return None
    commit = _git(root, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}")
    return commit.stdout.strip() if commit.returncode == 0 else None


def signed_tags(root: Path, environment: str, commit: str | None = None, limit: int | None = None,
                wanted: Callable[[str], bool] = RELEASE.__eq__) -> list[Release]:
    refs = sorted(_output(root, "for-each-ref", "--format=%(refname)", f"refs/tags/release/{environment}/").splitlines(),
                  reverse=True)
    releases: list[Release] = []
    for ref in refs:
        if limit is not None and len(releases) == limit:
            break
        name = read_tag_name(ref.removeprefix("refs/tags/"))
        if name is None or not wanted(name["operation"] or RELEASE):
            continue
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


@functools.cache
def _is_on_main(pin: str) -> bool:
    path = f"repos/{BKF}/compare/{pin}...{TARGET}?per_page=1"
    answer = _gh(path)
    status = answer.get("status") if isinstance(answer, dict) else None
    if status not in ("ahead", "identical", "behind", "diverged"):
        raise release_runs.FetchError(f"GitHub's answer to {path} has no known status: GitHub's API changed and "
                                      "bkf_release.py must follow it")
    return status in ("ahead", "identical")


@functools.cache
def _holds_vault(pin: str) -> bool:
    path = f"repos/{BKF}/contents/{VAULT_FOLDER}?ref={pin}"
    listed = _gh(path)
    if not isinstance(listed, list):
        raise release_runs.FetchError(f"GitHub's answer to {path} is not a list of files: GitHub's API changed and "
                                      "bkf_release.py must follow it")
    return any(isinstance(entry, dict) and entry.get("name") == VAULT_PROGRAM for entry in listed)


def _has_vault(root: Path, commit: str) -> bool:
    shown = _git(root, "show", f"{commit}:{bkf_common.DECLARATION_NAME}")
    if shown.returncode != 0:
        return False
    try:
        return vault_section.parse(json.loads(shown.stdout)) is not None
    except ValueError:
        return True


def _pins(root: Path, commit: str) -> list[str]:
    found = _git(root, "grep", "-h", "-I", "-i", "-F", "-e", release_runs.WORKFLOW, commit, "--", ".github/workflows/")
    if found.returncode not in (0, 1):
        raise ReleaseError(f"git grep for bkf's release.yml at {_short(commit)} failed: {_text(found)}")
    return sorted({pin.lower() for line in found.stdout.splitlines() for pin in PIN.findall(line)})


def pinned_commit(root: Path, commit: str) -> str:
    pins = _pins(root, commit)
    if not pins:
        raise Unchecked(f"the workflows at {_short(commit)} do not pin bkf's release.yml to a full commit SHA: call "
                        f"{release_runs.WORKFLOW}<40-character commit SHA> in .github/workflows/, commit it on "
                        f"{TARGET} and push it")
    if len(pins) > 1:
        raise Unchecked(f"the workflows at {_short(commit)} pin bkf's release.yml at {', '.join(pins)}: every "
                        "environment's workflow must pin the same bkf commit; pin one of them in every workflow of "
                        f".github/workflows/, commit it on {TARGET} and push it")
    pin = pins[0]
    if not _is_on_main(pin):
        raise Unchecked(f"the workflows at {_short(commit)} pin bkf's release.yml at {pin}, which is not on {TARGET} of {BKF}: "
                        f"pin a commit of its {TARGET}, commit it on {TARGET} and push it")
    if _has_vault(root, commit) and not _holds_vault(pin):
        raise Unchecked(f"bkf.json at {_short(commit)} has a vault, and the bkf commit it pins, {pin}, is older than the vault "
                        f"(no {VAULT_FOLDER}/{VAULT_PROGRAM}): pin a newer one, commit it on {TARGET} and push it")
    return pin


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


def github_fetch() -> release_runs.Fetch:
    return release_runs.bounded(_gh, GITHUB_SECONDS)


def _promotion(root: Path, after: str, head: str, short: str) -> Promotion:
    candidates = signed_tags(root, after, commit=head)
    if not candidates:
        raise ReleaseError(f"HEAD {short} has no successful release to {after}: run `bkf release {after}`, "
                           "wait for its CI run to pass, and run this again")
    try:
        repository = _github(root)
        pin = pinned_commit(root, head)
    except release_runs.FetchError as error:
        raise ReleaseError(f"GitHub could not confirm the release of HEAD {short} to {after}: {error}; "
                           "run this again when GitHub answers") from None
    except Unchecked as unchecked:
        raise ReleaseError(f"GitHub cannot confirm the release of HEAD {short} to {after}: {unchecked}; then run "
                           f"`bkf release {after}`, wait for its CI run to pass, and run this again") from None
    result = release_runs.first_success(github_fetch(), repository, head, pin, [tag.tag for tag in candidates])
    if isinstance(result, release_runs.Unknown):
        raise ReleaseError(f"GitHub could not confirm the release of HEAD {short} to {after}: {result.cause}; "
                           "run this again when GitHub answers")
    if isinstance(result, release_runs.Rejected):
        reasons = "".join(f"\n  {reason}" for reason in result.reasons)
        raise ReleaseError(f"GitHub does not confirm that a release of HEAD {short} to {after} succeeded:{reasons}\n"
                           "Do what the reason says, then run this again.")
    tag, succeeded = result
    return Promotion(tag, succeeded.url)


def _question(root: Path, release: Release, fetch: release_runs.Fetch) -> Callable[[], release_history.Outcome]:
    try:
        repository, pin = _github(root), pinned_commit(root, release.commit)
    except (Unchecked, release_runs.FetchError) as unchecked:
        unknown = release_runs.Unknown(str(unchecked))
        return lambda: unknown
    return lambda: release_runs.confirm(fetch, repository, release.tag, release.commit, pin)


def outcome_of(root: Path, release: Release, fetch: release_runs.Fetch) -> release_history.Outcome:
    return _question(root, release, fetch)()


def _history(root: Path, environment: str) -> History:
    tags = signed_tags(root, environment, limit=release_history.LOOKED_AT + 1, wanted=release_history.KINDS.__contains__)
    tagged = [(release, read_tag_name(release.tag)["operation"] or RELEASE) for release in tags]
    fetch = github_fetch()
    return release_history.read(functools.partial(_git, root), tagged, lambda release: _question(root, release, fetch))


def _is_rotation(root: Path, commit: str, environment: str) -> bool:
    try:
        vault = vault_section.parse(json.loads(_output(root, "show", f"{commit}:{bkf_common.DECLARATION_NAME}")))
    except vault_section.SectionError as error:
        raise ReleaseError(f"{error}; commit it on {TARGET}, push it and run this again") from None
    return vault is not None and any(entry.rotation == environment for entry in vault.environments.values())


def _require_release_rung(root: Path, short: str) -> None:
    try:
        missing = bkf_check.without_a_pass(root, check_plan.Rung.RELEASE)
    except (check_plan.CheckError, RunError) as error:
        raise ReleaseError(f"the steps of the release rung cannot be read: {error}") from None
    if missing:
        hours = check_store.PROOF_LIFETIME_SECONDS // 3600
        raise ReleaseError(f"these steps of the release rung have no pass on the content of HEAD {short} from the last {hours} "
                           f"hours: {', '.join(missing)}. Run `bkf check --release`, then run this again")


def _fetch(root: Path, *wanted: str) -> str | None:
    fetched = _git(root, "fetch", "origin", *wanted)
    if fetched.returncode == 0:
        return None
    what = "the release tags from origin" if wanted == (RELEASE_TAGS,) else f"origin {' '.join(wanted)}"
    return f"git fetch of {what} failed ({_text(fetched)}): check the origin remote with `git remote -v`"


def _signing_problem(root: Path) -> str | None:
    if _config(root, "gpg.format") == "ssh" and _config(root, "user.signingkey"):
        return None
    return ("git does not sign with an SSH key: run `git config gpg.format ssh` and "
            "`git config user.signingkey <path to your private key>`, then run this again")


def _off(reason: str) -> str:
    return f"the repository turned the release off ({reason}): there is nothing to release"


def _refusals(root: Path, environment: str) -> tuple[list[str], str | None, str | None]:
    problems: list[str] = []
    branch = merge_git.branch_of(root)
    if branch != TARGET:
        problems.append(f"you are on {branch or 'a detached HEAD'}, not {TARGET}: run `git switch {TARGET}` and run this again")
    if not merge_git.is_clean(root):
        problems.append("there are changes to commit: commit them on main or set them aside, then run this again")
    unfetched = _fetch(root, TARGET)
    if unfetched is not None:
        problems.append(unfetched)
    else:
        head = merge_git.head_of(root)
        remote = merge_git.ref_sha(root, f"refs/remotes/origin/{TARGET}")
        if head is None or head != remote:
            problems.append(f"HEAD {_short(head)} is not origin/{TARGET} {_short(remote)}: push with `git push origin {TARGET}`, "
                            f"or update with `git pull --ff-only origin {TARGET}`, then run this again")
    unfetched = _fetch(root, RELEASE_TAGS)
    if unfetched is not None:
        problems.append(unfetched)
    declaration = _declaration(root, "HEAD", environment)
    if declaration.off is not None:
        problems.append(_off(declaration.off))
    elif declaration.run is None:
        problems.append(f"bkf.json at HEAD does not declare this release: add {RELEASE_EXAMPLE} with "
                        f"environments.{environment}, commit it on {TARGET}, push it and run this again")
    if declaration.problem is not None:
        problems.append(declaration.problem)
    unsigned = _signing_problem(root)
    if unsigned is not None:
        problems.append(unsigned)
    return problems, declaration.run, declaration.after


def _operation_refusals(root: Path, environment: str, operation: str) -> tuple[list[str], str | None, str | None]:
    problems = [problem for problem in (_fetch(root, TARGET), _fetch(root, RELEASE_TAGS), _signing_problem(root)) if problem]
    commit = merge_git.ref_sha(root, f"refs/remotes/origin/{TARGET}")
    if commit is None:
        return [*problems, f"there is no origin/{TARGET}: push {TARGET} with `git push origin {TARGET}`"], None, None
    declaration = _declaration(root, commit, environment)
    run = declaration.operations.get(operation)
    if declaration.off is not None:
        problems.append(_off(declaration.off))
    elif declaration.problem is not None:
        problems.append(declaration.problem)
    elif run is None:
        problems.append(f"bkf.json on origin/{TARGET} does not declare the operation {operation} of {environment}: add "
                        f'environments.{environment}.operations.{operation} with "run", with release.version '
                        f"{release_section.OPERATIONS_VERSION}, commit it on {TARGET}, push it and run this again")
    if SKIPS_CI.search(_output(root, "log", "-1", "--format=%B", commit)):
        problems.append(f"the last commit of origin/{TARGET}, {_short(commit)}, skips CI, so GitHub would not start the run "
                        f"of the tag either: push a commit without the skip to {TARGET}, then run this again")
    return problems, commit, run


def _vault_keys(root: Path, commit: str) -> dict[str, str]:
    shown = _git(root, "show", f"{commit}:{bkf_common.DECLARATION_NAME}")
    try:
        content = json.loads(shown.stdout) if shown.returncode == 0 else None
    except ValueError:
        content = None
    keys: dict[str, str] = {}

    def collect(name: str, value: object) -> None:
        if isinstance(value, dict) and value:
            for key, inner in value.items():
                collect(f"{name}.{ascii(key)[1:-1]}", inner)
        else:
            keys[name] = json.dumps(value, sort_keys=True)

    if isinstance(content, dict) and vault_section.SECTION in content:
        collect(vault_section.SECTION, content[vault_section.SECTION])
    return keys


def _shown_value(text: str) -> str:
    key = json.loads(text)
    if isinstance(key, str) and vault_section.AGE_RECIPIENT.fullmatch(key):
        return f"{key[:16]}...{key[-8:]} (fingerprint {vault_store.fingerprint(key.encode())})"
    return text


def _vault_changes(root: Path, commit: str, since: str | None) -> tuple[str, ...]:
    before = _vault_keys(root, since) if since is not None else {}
    after = _vault_keys(root, commit)
    lines = []
    for key in sorted(before.keys() | after.keys()):
        if key not in before:
            lines.append(f"added {key}: {_shown_value(after[key])}")
        elif key not in after:
            lines.append(f"removed {key}: {_shown_value(before[key])}")
        elif before[key] != after[key]:
            lines.append(f"changed {key}: {_shown_value(before[key])} -> {_shown_value(after[key])}")
    return tuple(lines)


def _last_success(history: History) -> str | None:
    return history.success[0].commit if history.success is not None else None


def _require_nothing_undone(root: Path, commit: str, history: History) -> None:
    kept = [(history.live.tag, history.live.commit)] if history.live is not None else []
    kept += [(attempt.tag, attempt.commit) for attempt in history.since_live if attempt.kind == HOTFIX]
    undone = [tag for tag, held in kept if not _descends_from(root, commit, held)]
    if undone:
        raise ReleaseError(f"HEAD {_short(commit)} does not hold the commit of {', '.join(undone)}, so this release would undo "
                           f"it. Land its branch with `bkf merge`, push {TARGET} and run this again, or roll the hotfix back")


def _has_ci(root: Path, commit: str) -> bool:
    if _git(root, "cat-file", "-e", f"{commit}:{CI_WORKFLOW}").returncode == 0:
        return True
    shown = _git(root, "show", f"{commit}:{bkf_common.DECLARATION_NAME}")
    try:
        content = json.loads(shown.stdout) if shown.returncode == 0 else None
    except ValueError:
        return False
    declared = content.get("ci") if isinstance(content, dict) else None
    return isinstance(declared, dict) and "off" not in declared


def _hotfix_base(root: Path, environment: str, history: History, named: str | None) -> release_history.Entry:
    live = history.live
    if live is not None:
        if named is not None:
            raise ReleaseError(f"--base is for when what {environment} runs is not known, and it runs {live.tag}: leave it out")
        first = next((attempt.tag for attempt in history.attempts
                      if attempt.commit == live.commit and attempt.kind in (RELEASE, HOTFIX)
                      and isinstance(attempt.outcome, release_runs.Succeeded)), live.tag)
        return release_history.Entry(first, live.commit)
    if named is None:
        causes = "".join(f"\n  {attempt.tag}: {_why_not(attempt.outcome)}" for attempt in history.since_live)
        raise ReleaseError(f"what {environment} runs is not known{':' if causes else ''}{causes}\nName the release or hotfix "
                           "tag it runs with --base TAG, then run this again")
    name = read_tag_name(named)
    commit = None
    if name is not None and name["environment"] == environment and (name["operation"] or RELEASE) in (RELEASE, HOTFIX):
        commit = _signed(root, f"refs/tags/{named}")
    if commit is None:
        raise ReleaseError(f"--base {named} is not a signed release or hotfix tag of {environment}: list them with "
                           f"`git tag --list 'release/{environment}/*'`")
    return release_history.Entry(named, commit)


def _check_hotfix(root: Path, environment: str, commit: str, main: str, refuses: tuple[str, ...], history: History,
                  named: str | None) -> tuple[release_history.Entry, str | None]:
    for attempt in history.since_live:
        if isinstance(attempt.outcome, release_runs.Pending):
            raise ReleaseError(f"{attempt.tag} is not finished and this hotfix would undo it: wait for it, or "
                               f"{_cancel_hint(root, attempt.tag)}, then run this again")
    base = _hotfix_base(root, environment, history, named)
    if commit == base.commit or not _descends_from(root, commit, base.commit):
        raise ReleaseError(f"HEAD {_short(commit)} does not add to {_short(base.commit)}, which {environment} runs ({base.tag}): "
                           f"start the hotfix with `{release_history.hotfix_line(base.commit)}`, commit the fix there and "
                           "run this from it")
    earlier = [release.commit for release in signed_tags(root, environment, wanted=HOTFIX.__eq__)]
    since = [commit, f"^{base.commit}", *(f"^{held}" for held in earlier)]
    merged = set(_output(root, "rev-list", *since).split()) - set(_output(root, "rev-list", *since, f"^{main}").split())
    if merged:
        raise ReleaseError(f"{len(merged)} commits since {base.tag} are also on origin/{TARGET}, such as "
                           f"{_short(sorted(merged)[0])}, so the branch would release what {TARGET} has waiting: make it again "
                           f"with `{release_history.hotfix_line(base.commit)}` and only the commits of the fix")
    changed = _output(root, "diff", "--name-only", "--no-renames", "-z", base.commit, commit).split("\0")
    refused = [path for path in changed if path and path.startswith(refuses)]
    if refused:
        raise ReleaseError(f"a hotfix of {environment} cannot change {', '.join(refused)} (operations.{HOTFIX}.refuses on "
                           f"origin/{TARGET}): take the change out of the branch, or release it from {TARGET}")
    try:
        repository, pin = _github(root), pinned_commit(root, main)
        if _pins(root, commit) != [pin]:
            raise ReleaseError(f"the workflows of HEAD {_short(commit)} do not pin bkf's release.yml at {pin}, as those of "
                               f"origin/{TARGET} do: change only the pin in the branch's workflows, because the rest of "
                               f"{TARGET}'s workflows may need files the branch lacks")
    except (Unchecked, release_runs.FetchError) as unchecked:
        raise ReleaseError(f"the bkf pin cannot be checked: {unchecked}") from None
    if not _has_ci(root, main):
        return base, None
    result = release_runs.ci_passed(github_fetch(), repository, commit, branch=None)
    if not isinstance(result, release_runs.Succeeded):
        why = result.cause if isinstance(result, release_runs.Unknown) else "; ".join(result.reasons)
        raise ReleaseError(f"CI is not known to be green at HEAD {_short(commit)}: {why}. {release_runs.CI} must run on a push "
                           "to hotfix/**: push the branch, wait for its run and run this again")
    return base, result.url


def _plan(root: Path, environment: str, run: str, after: str | None) -> Plan:
    commit = _output(root, "rev-parse", "HEAD")
    short = _output(root, "rev-parse", "--short", "HEAD")
    history = _history(root, environment)
    _require_nothing_undone(root, commit, history)
    promoted = _promotion(root, after, commit, short) if after is not None else None
    if promoted is None and not _is_rotation(root, commit, environment):
        _require_release_rung(root, short)
    return Plan(
        environment=environment,
        commit=commit,
        short=short,
        subject=_output(root, "log", "-1", "--format=%s"),
        run=run,
        after=after,
        promoted=promoted,
        history=history,
        vault_changes=_vault_changes(root, commit, _last_success(history)),
        tag=tag_name(environment),
        left=tuple((left, by) for left, by in history.left.items() if _descends_from(root, commit, left)),
    )


def _descends_from(root: Path, commit: str, ancestor: str) -> bool:
    return _git(root, "merge-base", "--is-ancestor", ancestor, commit).returncode == 0


def _why_not(outcome: release_history.Outcome) -> str:
    return outcome.cause if isinstance(outcome, release_runs.Unknown) else "; ".join(outcome.reasons)


def _named_target(root: Path, environment: str, tag: str) -> tuple[release_history.Entry, str | None]:
    name = read_tag_name(tag)
    kinds = (RELEASE, HOTFIX)
    commit = None
    if name is not None and name["environment"] == environment and (name["operation"] or RELEASE) in kinds:
        commit = _signed(root, f"refs/tags/{tag}")
    if commit is None:
        raise ReleaseError(f"--to {tag!r} is not a signed release or hotfix tag of {environment}: give one of those that "
                           f"`git tag --list 'release/{environment}/*'` lists")
    outcome = outcome_of(root, Release(tag, commit), github_fetch())
    target = release_history.Entry(tag, commit)
    if isinstance(outcome, release_runs.Succeeded):
        return target, None
    if isinstance(outcome, (release_runs.Unlisted, release_runs.Unknown)):
        return target, _why_not(outcome)
    raise ReleaseError(f"--to {tag} did not succeed, so it cannot be put back: {_why_not(outcome)}")


def _cancel_hint(root: Path, tag: str) -> str:
    try:
        runs = release_history.unfinished(github_fetch(), _github(root))
    except (Unchecked, release_runs.FetchError):
        runs = ()
    return next((f"stop it with `{run.cancel}`" for run in runs if run.tag == tag),
                "find its run with `gh run list` and stop it with `gh run cancel <id>`")


def _no_way_back(root: Path, environment: str, none: release_history.NoRollback) -> str:
    named = f"`bkf release {environment} {ROLLBACK} --to TAG`"
    if none.why is release_history.Why.PENDING:
        return (f"{none.why.value}: {none.attempt.tag}; wait for it or {_cancel_hint(root, none.attempt.tag)}, then run "
                f"this again, or name the release to put back with {named}")
    cause = "" if none.attempt is None else f" ({none.attempt.tag}: {_why_not(none.attempt.outcome)})"
    return f"{none.why.value}{cause}: name the release to put back with {named}"


def _way(root: Path, environment: str, history: History, to: str | None) -> Way:
    if to is None:
        found = history.way_back
        if isinstance(found, release_history.NoRollback):
            raise ReleaseError(_no_way_back(root, environment, found))
        to_live = history.since_live and history.live is not None and found.target.commit == history.live.commit
        return Way(found.source, found.target, below=history.below if to_live else None)
    target, unconfirmed = _named_target(root, environment, to)
    source = history.serving
    if source is None:
        raise ReleaseError(f"what {environment} runs is not known, so there is nothing to roll back from: release a good "
                           f"commit with `bkf release {environment}`")
    return Way(source, target, unconfirmed)


def _operation_plan(root: Path, environment: str, operation: str, commit: str, run: str, reason: str | None,
                    history: History, way: Way | None) -> Operation:
    return Operation(
        environment=environment,
        name=operation,
        commit=commit,
        short=_output(root, "rev-parse", "--short", commit),
        subject=_output(root, "log", "-1", "--format=%s", commit),
        run=run,
        reason=reason,
        history=history,
        vault_changes=_vault_changes(root, commit, _last_success(history)),
        tag=tag_name(environment, operation),
        way=way,
    )


def _hotfix_plan(root: Path, environment: str, commit: str, main: str, run: str, after: str | None,
                 refuses: tuple[str, ...], named: str | None, reason: str | None) -> Hotfix:
    history = _history(root, environment)
    base, ci = _check_hotfix(root, environment, commit, main, refuses, history, named)
    return Hotfix(
        environment=environment,
        name=HOTFIX,
        commit=commit,
        short=_output(root, "rev-parse", "--short", commit),
        subject=_output(root, "log", "-1", "--format=%s", commit),
        run=run,
        reason=reason,
        history=history,
        vault_changes=_vault_changes(root, commit, base.commit),
        tag=tag_name(environment, HOTFIX),
        way=None,
        base=base,
        live_unknown=history.live is None,
        ci=ci,
        after=after,
    )


def _ci_line(root: Path, commit: str) -> str:
    try:
        repository = _github(root)
    except Unchecked as unchecked:
        return f"CI not checked: {unchecked}"
    result = release_runs.ci_passed(github_fetch(), repository, commit)
    if isinstance(result, release_runs.Succeeded):
        return f"CI on {TARGET} at this commit: green (GitHub run {result.url})"
    if isinstance(result, release_runs.Unknown):
        return f"CI not checked: {result.cause}"
    return f"CI on {TARGET} at this commit: not green: {'; '.join(result.reasons)}"


def _newest_success(root: Path, environment: str, history: History) -> Release | None:
    released = history.success[0] if history.success is not None else None
    since = read_tag_name(released.tag)["stamp"] if released else ""
    fetch = github_fetch()
    for operation in signed_tags(root, environment, limit=release_history.LOOKED_AT, wanted=RELEASE.__ne__):
        if read_tag_name(operation.tag)["stamp"] <= since:
            break
        outcome = outcome_of(root, operation, fetch)
        if isinstance(outcome, release_runs.Succeeded):
            return operation
        if isinstance(outcome, release_runs.Unknown):
            break
    return released


def _pin_lines(root: Path, plan: Operation) -> list[str]:
    newest = _newest_success(root, plan.environment, plan.history)
    if newest is None:
        return [f"The bkf pin of origin/{TARGET} is not compared: no successful run is known. Google must already be "
                "bound to it, or it refuses this run.", ""]
    try:
        pin, used = pinned_commit(root, plan.commit), pinned_commit(root, newest.commit)
    except (Unchecked, release_runs.FetchError) as unchecked:
        return [f"The bkf pin of origin/{TARGET} is not checked: {unchecked}", ""]
    if pin == used:
        return []
    return [f"Warning: origin/{TARGET} pins bkf at {_short(pin)}, and the newest successful run ({newest.tag}) used "
            f"{_short(used)}. Google must already be bound to {pin}, or it refuses this run.", ""]


def _unfinished_lines(root: Path, header: str, subject: str) -> list[str]:
    try:
        runs = release_history.unfinished(github_fetch(), _github(root))
    except (Unchecked, release_runs.FetchError) as unchecked:
        return [f"Release runs not finished are not checked{subject}: {unchecked}"]
    if not runs:
        return []
    return [header, *(f"  {run.tag}: {run.url}, stop it with `{run.cancel}`" for run in runs)]


def _waits_lines(root: Path) -> list[str]:
    lines = _unfinished_lines(root, "Release runs not finished; this one waits behind those of its own concurrency group:",
                              ", so whether this one waits behind one of its own concurrency group is not known")
    return [*lines, ""] if lines else []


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


def _vault_lines(plan: Plan | Operation, compared: str | None = None) -> list[str]:
    if not plan.vault_changes:
        return []
    if compared is None and plan.history.success is not None:
        compared = plan.history.success[0].tag
    since = f"since {compared}" if compared else "all of it, because no successful release to compare with is known"
    return [f"The vault section of bkf.json, which decides who reads the secrets ({since}):",
            *(f"  {line}" for line in plan.vault_changes), ""]


def _left_lines(root: Path, plan: Plan) -> list[str]:
    lines = []
    for commit, by in plan.left:
        when = datetime.datetime.strptime(read_tag_name(by.tag)["stamp"], "%Y%m%dT%H%M%SZ")
        lines += [f"Warning: this release brings back {_short(commit)}, which was rolled back on {when:%Y-%m-%d %H:%M} UTC "
                  f"from {by.source.tag}: {by.reason}",
                  f"  commits after it in HEAD: {_output(root, 'rev-list', '--count', f'{commit}..{plan.commit}')}"]
    return [*lines, ""] if lines else []


def _side(root: Path, label: str, entry: release_history.Entry) -> str:
    return f"{label}: {entry.tag} at {_short(entry.commit)}: {_output(root, 'log', '-1', '--format=%s', entry.commit)}"


def _way_lines(root: Path, plan: Operation) -> list[str]:
    way = plan.way
    if way is None:
        return []
    lines = [_side(root, "From", way.source), _side(root, "To", way.target)]
    if way.unconfirmed is not None:
        lines.append(f"Warning: nothing confirms that {way.target.tag} succeeded: {way.unconfirmed}")
    if way.below is not None:
        lines.append("A newer attempt failed, so this goes back to Live. A refusal by Google counts as such a failure. If Live "
                     f"is what is broken, go one below: `bkf release {plan.environment} {ROLLBACK} --to {way.below.tag}`")
    if plan.history.since_live:
        lines += ["Attempts since Live that did not succeed:",
                  *(f"  {attempt.tag}: {_why_not(attempt.outcome)}" for attempt in plan.history.since_live)]
    return [*lines,
            "Files that differ:",
            _output(root, "diff", "--stat", way.source.commit, way.target.commit) or "  none",
            "It puts back code only: it does not undo data or migrations.",
            ""]


def _show(root: Path, plan: Plan, params: list[tuple[str, str]]) -> None:
    history = plan.history
    base = history.success[0] if history.success is not None else history.newest
    since = base.commit if base else EMPTY_TREE
    log = _output(root, "log", "--oneline", f"{since}..HEAD") if base else _output(root, "log", "--oneline", "HEAD")
    stat = _output(root, "diff", "--stat", since, "HEAD")
    lines = [f"Release {plan.environment} of {TARGET} at {plan.short}: {plan.subject}"]
    if plan.promoted is not None:
        lines.append(f"Promoted from: {plan.promoted.tag} (GitHub run {plan.promoted.url})")
    lines += _last_lines(history)
    lines += ["", *_left_lines(root, plan)] if plan.left else []
    lines += [
        f"CI runs: {plan.run}",
        *(["Parameters:", *(f"  {key}={value}" for key, value in params)] if params else []),
        "",
        "Commits:",
        log or "  none since the last release",
        "",
        "Files:",
        stat or "  no file changes",
        "",
        *_vault_lines(plan),
        f"This creates the signed tag {plan.tag} at {plan.short} and pushes it to origin.",
    ]
    print("\n".join(lines))


def _show_operation(root: Path, plan: Operation, params: list[tuple[str, str]]) -> None:
    lines = [
        f"Operation {plan.name} of {plan.environment}, from origin/{TARGET} at {plan.short}: {plan.subject}",
        _ci_line(root, plan.commit),
        f"CI runs: {plan.run}",
        f"Reason: {plan.reason or 'asked for at the terminal'}",
        *(["Parameters:", *(f"  {key}={value}" for key, value in params)] if params else []),
        "",
        *_way_lines(root, plan),
        *_waits_lines(root),
        *_pin_lines(root, plan),
        *_vault_lines(plan),
        f"This creates the signed tag {plan.tag} at {plan.short} and pushes it to origin.",
    ]
    print("\n".join(lines))


def _unproved_lines(root: Path, plan: Hotfix) -> list[str]:
    try:
        missing = bkf_check.without_a_pass(root, check_plan.Rung.RELEASE)
        lines = [f"  steps of the release rung without a pass on this content: {', '.join(missing)}"] if missing else []
    except (check_plan.CheckError, RunError) as error:
        lines = [f"  the steps of the release rung, which cannot be read: {error}"]
    if plan.after is not None:
        lines.append(f"  that it works in {plan.after}, which it does not go through")
    return ["Not proved by this hotfix:", *lines, ""] if lines else []


def _show_hotfix(root: Path, plan: Hotfix, params: list[tuple[str, str]]) -> None:
    lines = [
        f"Hotfix of {plan.environment} at {plan.short}: {plan.subject}",
        f"Starts from: {plan.base.tag} at {_short(plan.base.commit)}"
        + (", named by --base because what runs is not known" if plan.live_unknown else ""),
        f"CI at this commit: green (GitHub run {plan.ci})" if plan.ci else f"CI: origin/{TARGET} has none",
        f"CI runs: {plan.run}",
        f"Reason: {plan.reason or 'asked for at the terminal'}",
        *(["Parameters:", *(f"  {key}={value}" for key, value in params)] if params else []),
        "",
        "Commits:",
        _output(root, "log", "--oneline", f"{plan.base.commit}..{plan.commit}"),
        "",
        "Files:",
        _output(root, "diff", "--stat", plan.base.commit, plan.commit) or "  no file changes",
        "",
        *_unproved_lines(root, plan),
        *_waits_lines(root),
        *_vault_lines(plan, plan.base.tag),
        f"This creates the signed tag {plan.tag} at {plan.short} and pushes it to origin.",
    ]
    print("\n".join(lines))


def _ended(outcome: release_history.Outcome) -> str:
    if isinstance(outcome, release_runs.Succeeded):
        return f"succeeded (GitHub run {outcome.url})"
    if isinstance(outcome, release_runs.Unknown):
        return f"how it ended is not known: {outcome.cause}"
    said = {release_runs.Untouched: "failed before its command, so it changed nothing",
            release_runs.Changed: "failed, and may have changed part of it",
            release_runs.Pending: "not finished",
            release_runs.Unlisted: "how it ended is not known"}
    return f"{said[type(outcome)]}: {outcome.reasons[0]}"


def _described(root: Path, entry: release_history.Entry) -> str:
    return f"{entry.tag}, {_short(entry.commit)} {_output(root, 'log', '-1', '--format=%s', entry.commit)}"


def _live_line(root: Path, history: History) -> str:
    by = history.live_by
    if history.live is not None:
        how = f"put there by a {by.kind}"
        if by.kind == ROLLBACK:
            failed = "" if isinstance(by.outcome, release_runs.Succeeded) else " that failed"
            how += f"{failed} ({by.tag}), because: {by.reason}"
        return f"Live: {_described(root, history.live)}; {how}"
    if not history.stack:
        return "Live: nothing is known to have run"
    unanswered = [attempt for attempt in history.attempts
                  if isinstance(attempt.outcome, (release_runs.Unknown, release_runs.Unlisted))]
    cause = (f"{unanswered[-1].tag}: {_ended(unanswered[-1].outcome)}" if unanswered
             else f"no success among the {release_history.LOOKED_AT} newest tags, and older ones are not looked at")
    return f"Live: not known: {cause}"


def _main_line(root: Path, environment: str, live: release_history.Entry, main_commit: str) -> list[str]:
    operation = read_tag_name(live.tag)["operation"]
    if operation == HOTFIX and not _descends_from(root, main_commit, live.commit):
        return [f"Live is a hotfix that origin/{TARGET} does not hold: land it, because a release without it is refused"]
    count = int(_output(root, "rev-list", "--count", f"{live.commit}..{main_commit}"))
    if not count:
        return []
    return [f"origin/{TARGET} has {count} {'commit' if count == 1 else 'commits'} that {environment} does not run"]


def _operation_line(root: Path, environment: str, operation: str, fetch: release_runs.Fetch) -> str:
    newest = signed_tags(root, environment, limit=1, wanted=operation.__eq__)
    if not newest:
        return f"{operation}: never run, so never rehearsed either"
    return f"{operation}: newest run {newest[0].tag} {_ended(outcome_of(root, newest[0], fetch))}"


def _rollback_line(root: Path, environment: str, history: History) -> str:
    way = history.way_back
    if isinstance(way, release_history.Rollback):
        return (f"Rollback: `bkf release {environment} {ROLLBACK}` goes from {way.source.tag} "
                f"to {_described(root, way.target)}")
    if way.why is release_history.Why.PENDING:
        return f"Rollback: refused while {way.attempt.tag} is not finished: stop it, or wait for it"
    return f"Rollback: needs --to, because {way.why.value}"


def _hotfix_line(history: History) -> str:
    if history.hotfix_start is None:
        return "Hotfix: where it starts is not known, because Live is not known"
    return f"Hotfix: starts at Live, with `{history.hotfix_start}`"


def _status(root: Path, environment: str) -> int:
    unfetched = [problem for problem in (_fetch(root, TARGET), _fetch(root, RELEASE_TAGS)) if problem]
    commit = merge_git.ref_sha(root, f"refs/remotes/origin/{TARGET}")
    if commit is None:
        for problem in unfetched:
            _refuse(problem)
        return _refuse(f"there is no origin/{TARGET}: push {TARGET} with `git push origin {TARGET}`")
    declaration = _declaration(root, commit, environment)
    if declaration.off is not None:
        return _refuse(_off(declaration.off))
    if declaration.run is None:
        return _refuse(f"bkf.json on origin/{TARGET} does not declare the environment {environment}: add "
                       f"{RELEASE_EXAMPLE} with environments.{environment}, commit it on {TARGET} and push it")
    history = _history(root, environment)
    fetch = github_fetch()
    lines = [*(f"Not up to date: {problem}" for problem in unfetched),
             *([declaration.problem] if declaration.problem else []),
             _live_line(root, history)]
    if history.since_live:
        lines += ["Attempts since then that did not succeed:" if history.live else "Attempts that did not succeed:",
                  *(f"  {attempt.tag}: {_ended(attempt.outcome)}" for attempt in history.since_live)]
    if history.live is not None:
        lines += _main_line(root, environment, history.live, commit)
    lines += [_operation_line(root, environment, operation, fetch) for operation in declaration.operations
              if operation not in (ROLLBACK, HOTFIX)]
    lines += _unfinished_lines(root, "Release runs not finished:", "")
    if ROLLBACK in declaration.operations:
        lines.append(_rollback_line(root, environment, history))
    if HOTFIX in declaration.operations:
        lines.append(_hotfix_line(history))
    print("\n".join(lines))
    return EXIT_OK


def _for_a_terminal(environment: str, operation: str, params: list[tuple[str, str]], *options: tuple[str, str | None]) -> int:
    command = ["bkf", "release", environment, *([] if operation == RELEASE else [operation]),
               *(part for option, value in options if value is not None for part in (option, value)),
               *(part for key, value in params for part in ("--param", f"{key}={value}"))]
    sys.stdout.flush()
    return _refuse("nothing was created: a person approves at a terminal, so an agent or a script cannot. Run "
                   f"`{shlex.join(command)}` in your own terminal")


def _confirmed(plan: Plan | Operation, action: str) -> bool:
    wanted = plan.environment if plan.by_name else "y"
    sys.stdout.write(f"Type {wanted} to {action}, anything else cancels: ")
    sys.stdout.flush()
    return sys.stdin.readline().strip() == wanted


def _publish(root: Path, plan: Plan | Operation, message: str, done: str) -> int:
    _output(root, "tag", "-s", "--cleanup=verbatim", "-m", message, plan.tag, plan.commit)
    verified = _verify_tag(root, plan.tag)
    if verified.returncode != 0:
        _output(root, "tag", "-d", plan.tag)
        return _refuse(f"the new tag is not signed by a key of {vault_store.SIGNERS}, so it was deleted: {_text(verified)}. "
                       "If the MacBook's lid is closed, open it: Touch ID cannot sign then, and the signature comes out empty. "
                       "If it is open, point `git config user.signingkey` at the release key.")
    pushed = _git(root, "push", "origin", plan.tag)
    if pushed.returncode != 0:
        return _refuse(f"the tag {plan.tag} is local but the push failed ({_text(pushed)}): push it with "
                       f"`git push origin {plan.tag}`, or delete it with `git tag -d {plan.tag}`")
    print(f"{done} as {plan.tag} at {plan.short}.")
    return EXIT_OK


def _cancelled() -> int:
    print("Cancelled: nothing was created.")
    return EXIT_DECLINED


def _release(root: Path, environment: str, params: list[tuple[str, str]]) -> int:
    problems, run, after = _refusals(root, environment)
    if problems or run is None:
        for problem in problems:
            _refuse(problem)
        return EXIT_REFUSED
    plan = _plan(root, environment, run, after)
    _show(root, plan, params)
    if not sys.stdin.isatty():
        return _for_a_terminal(environment, RELEASE, params)
    if not _confirmed(plan, "release"):
        return _cancelled()
    return _publish(root, plan, tag_message(environment, params), f"Released {environment}")


def _asked_reason() -> str | None:
    sys.stdout.write("Why? ")
    sys.stdout.flush()
    answer = sys.stdin.readline().strip()
    return check_reason(answer) if answer else None


def _hotfix(root: Path, environment: str, params: list[tuple[str, str]], reason: str | None, named: str | None) -> int:
    problems = [problem for problem in (_fetch(root, TARGET), _fetch(root, RELEASE_TAGS), _signing_problem(root)) if problem]
    if not merge_git.is_clean(root):
        problems.append("there are changes to commit: commit them on the hotfix branch or set them aside, then run this again")
    commit = _output(root, "rev-parse", "HEAD")
    main = merge_git.ref_sha(root, f"refs/remotes/origin/{TARGET}")
    if main is None:
        problems.append(f"there is no origin/{TARGET}: push {TARGET} with `git push origin {TARGET}`")
    else:
        declared = _declaration(root, main, environment)
        if declared.off is not None:
            problems.append(_off(declared.off))
        elif declared.problem is not None:
            problems.append(declared.problem)
        elif HOTFIX not in declared.operations:
            problems.append(f"bkf.json on origin/{TARGET} does not declare the hotfix of {environment}: add "
                            f'environments.{environment}.operations.{HOTFIX} with "refuses", with release.version '
                            f"{release_section.OPERATIONS_VERSION}, commit it on {TARGET}, push it and run this again")
    run = _declaration(root, commit, environment).run
    if run is None:
        problems.append(f"bkf.json at HEAD does not declare environments.{environment}.run, which a hotfix runs: "
                        "commit it on the hotfix branch and run this again")
    if SKIPS_CI.search(_output(root, "log", "-1", "--format=%B", commit)):
        problems.append(f"the commit of HEAD, {_short(commit)}, skips CI, so GitHub would not start the run of the tag either: "
                        "commit without the skip, then run this again")
    if problems or main is None or run is None:
        for problem in problems:
            _refuse(problem)
        return EXIT_REFUSED
    if reason is None and sys.stdin.isatty():
        reason = _asked_reason()
        if reason is None:
            return _cancelled()
    plan = _hotfix_plan(root, environment, commit, main, run, declared.after, declared.refuses, named, reason)
    _show_hotfix(root, plan, params)
    if not sys.stdin.isatty():
        return _for_a_terminal(environment, HOTFIX, params, ("--reason", reason), ("--base", named))
    if not _confirmed(plan, "release the hotfix"):
        return _cancelled()
    code = _publish(root, plan, tag_message(environment, params, HOTFIX, reason, base=plan.base.tag), f"Signed hotfix of {environment}")
    if code == EXIT_OK:
        print("Once the run succeeds, land the branch with `bkf merge`.")
    return code


def _operate(root: Path, environment: str, operation: str, params: list[tuple[str, str]], reason: str | None,
             to: str | None) -> int:
    problems, commit, run = _operation_refusals(root, environment, operation)
    if problems or commit is None or run is None:
        for problem in problems:
            _refuse(problem)
        return EXIT_REFUSED
    history = _history(root, environment)
    way = _way(root, environment, history, to) if operation == ROLLBACK else None
    if reason is None and sys.stdin.isatty():
        reason = _asked_reason()
        if reason is None:
            return _cancelled()
    plan = _operation_plan(root, environment, operation, commit, run, reason, history, way)
    _show_operation(root, plan, params)
    if not sys.stdin.isatty():
        return _for_a_terminal(environment, operation, params, ("--reason", reason), ("--to", to))
    if not _confirmed(plan, f"run {operation}"):
        return _cancelled()
    return _publish(root, plan, tag_message(environment, params, operation, reason, way), f"Signed {operation} of {environment}")


def _refuse(message: str) -> int:
    print(f"bkf release: {message}", file=sys.stderr)
    return EXIT_REFUSED


def main(argv: list[str] | None = None, directory: str | Path | None = None) -> int:
    args = build_parser().parse_intermixed_args(argv)
    environment, operation = args.environment, args.operation
    if not ENVIRONMENT.fullmatch(environment):
        return _refuse(f"{environment!r} is not an environment name: use letters, digits, '-' and '_', "
                       "starting with a letter or digit")
    if operation not in (RELEASE, STATUS) and not release_section.is_operation_name(operation):
        return _refuse(f"{operation!r} is not an operation name: give one that bkf.json declares for {environment}")
    if operation == RELEASE and args.reason is not None:
        return _refuse("--reason is for an operation, and a release takes none: leave it out")
    if args.to is not None and operation != ROLLBACK:
        return _refuse(f"--to is for a {ROLLBACK}: leave it out")
    if operation != HOTFIX and args.base is not None:
        return _refuse(f"--base is for {HOTFIX}: leave it out")
    if operation == STATUS and (args.reason is not None or args.param):
        return _refuse(f"{STATUS} runs nothing, so it takes no --reason and no --param: leave them out")
    try:
        params = parse_params(args.param)
        reason = None if args.reason is None else check_reason(args.reason)
    except ReleaseError as error:
        return _refuse(str(error))
    try:
        top = merge_git.toplevel(directory or os.getcwd())
        if top is None:
            return _refuse("run it inside a git repository")
        root = Path(top).resolve()
        if operation == STATUS:
            return _status(root, environment)
        if operation == RELEASE:
            return _release(root, environment, params)
        if operation == HOTFIX:
            return _hotfix(root, environment, params, reason, args.base)
        return _operate(root, environment, operation, params, reason, args.to)
    except (ReleaseError, merge_git.GitError) as error:
        return _refuse(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
