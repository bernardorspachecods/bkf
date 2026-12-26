from __future__ import annotations

import argparse
import datetime
import json
import os
import select
import shutil
import subprocess
import sys
import termios
import time
from pathlib import Path

import bkf_help
import bkf_release
import merge_git
import release_runs
import vault_section
import vault_store
from bkf_common import DECLARATION_NAME

EXIT_OK = 0
EXIT_CANCELLED = 1
EXIT_REFUSED = 2
MAIN = f"refs/remotes/origin/{bkf_release.TARGET}"
ON_MAIN = f"on origin/{bkf_release.TARGET}"
ERASE = b"\x08\x7f"
PASTE_GAP = 0.2


class VaultCommandError(Exception):
    pass


def _git(root: Path, *arguments: str) -> str:
    done = subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(root), *arguments],
                          capture_output=True, text=True, check=False,
                          env={**os.environ, "GIT_NO_REPLACE_OBJECTS": "1"})
    if done.returncode:
        raise VaultCommandError(f"git {' '.join(arguments)} failed: {done.stderr.strip()[-500:]}")
    return done.stdout


def _root(directory: str | Path | None) -> Path:
    top = merge_git.toplevel(directory or os.getcwd())
    if top is None:
        raise VaultCommandError("run it inside a git repository")
    return Path(top).resolve()


def _fetch_main(root: Path, *others: str) -> str:
    _git(root, "fetch", "--quiet", "--no-write-fetch-head", "--no-recurse-submodules", "origin",
         f"+refs/heads/{bkf_release.TARGET}:{MAIN}", *others)
    return _git(root, "rev-parse", "--verify", f"{MAIN}^{{commit}}").strip()


def _content_at(root: Path, commit: str, where: str) -> object:
    try:
        return json.loads(_git(root, "show", f"{commit}:{DECLARATION_NAME}"))
    except ValueError as error:
        raise VaultCommandError(f"{DECLARATION_NAME} {where} is not readable JSON: {error}") from None


def _vault_at(root: Path, commit: str, where: str) -> tuple[dict, vault_section.Vault]:
    content = _content_at(root, commit, where)
    vault = vault_section.parse(content)
    if vault is None:
        raise VaultCommandError(f"{DECLARATION_NAME} {where} declares no vault: add the vault section, commit it on "
                                f"{bkf_release.TARGET} and push it")
    return content, vault


def setup(directory: str | Path | None = None) -> int:
    root = _root(directory)
    commit = _fetch_main(root)
    content, _ = _vault_at(root, commit, ON_MAIN)
    print(json.dumps({"pin": bkf_release.pinned_commit(root, commit), vault_section.SECTION: content[vault_section.SECTION]},
                     indent=2))
    return EXIT_OK


def _declared(vault: vault_section.Vault, environment: str, where: str) -> vault_section.Environment:
    if environment not in vault.environments:
        raise VaultCommandError(f"the vault section {where} has no environment {environment!a}: name one of "
                                f"{', '.join(vault.environments)}")
    return vault.environments[environment]


def _key_at(root: Path, release: bkf_release.Release, environment: str) -> str | None:
    vault = vault_section.parse(_content_at(root, release.commit, f"at {release.tag}"))
    declared = vault.environments.get(environment) if vault else None
    return declared.sealing_key if declared else None


def _newest_success(root: Path, releases: list[bkf_release.Release], again: str) -> bkf_release.Release:
    newest_reason = ""
    for release in releases:
        outcome = bkf_release.outcome_of(root, release, bkf_release.github_fetch())
        if isinstance(outcome, release_runs.Succeeded):
            return release
        if isinstance(outcome, release_runs.Unknown):
            raise VaultCommandError(f"GitHub could not say whether {release.tag} succeeded: {outcome.cause}; seal again when it "
                                    f"can, or {again}")
        newest_reason = newest_reason or f"{release.tag}: {outcome.reasons[0]}"
    raise VaultCommandError(f"no signed release succeeded, so no sealing key is proved ({newest_reason}): {again}")


def _proved(root: Path, rotation: str, environment: str) -> tuple[str, str]:
    again = f"run `bkf release {rotation}`, wait for its CI run to pass, and seal again"
    releases = bkf_release.signed_tags(root, rotation)
    if not releases:
        raise VaultCommandError(f"there is no signed release of {rotation}, so no sealing key can be trusted: {again}")
    newest = releases[0]
    where = f"at {newest.tag}"
    _, vault = _vault_at(root, newest.commit, where)
    signed = _declared(vault, environment, where)
    if signed.rotation != rotation:
        raise VaultCommandError(f"{newest.tag} was signed when {signed.rotation} was the rotation of {environment}, not {rotation}: {again}")
    if signed.sealing_key is None:
        raise VaultCommandError(f"{newest.tag} was signed before {environment} had a sealing_key: put the one that the creating "
                                f"rotation printed in {DECLARATION_NAME}, commit it on {bkf_release.TARGET}, push it, then {again}")
    succeeded = _newest_success(root, releases, again)
    proved = _key_at(root, succeeded, environment)
    if proved is None:
        raise VaultCommandError(f"{succeeded.tag}, the newest release of {rotation} that succeeded, declares no sealing_key for "
                                f"{environment}, so the one of {newest.tag} is not proved: {again}")
    if proved != signed.sealing_key:
        raise VaultCommandError(f"{newest.tag} and {succeeded.tag}, the newest release of {rotation} that succeeded, declare "
                                f"different sealing keys for {environment}: check that sealing_key in {DECLARATION_NAME} is the "
                                f"one that the creating rotation printed, then {again}")
    return vault.repository_id, signed.sealing_key


def _path_setting(root: Path, key: str) -> str:
    return subprocess.run(["git", "-C", str(root), "config", "--type=path", "--get", key], capture_output=True, text=True,
                          check=False).stdout.strip()


def _signature(root: Path, content: bytes) -> bytes:
    program = _path_setting(root, "gpg.ssh.program") or "ssh-keygen"
    try:
        done = subprocess.run([program, "-Y", "sign", "-n", vault_store.NAMESPACE, "-f", _path_setting(root, "user.signingkey")],
                              input=content, capture_output=True, check=False)
    except OSError as error:
        raise VaultCommandError(f"{program} did not start ({error.strerror}): fix `git config gpg.ssh.program`") from None
    if done.returncode:
        raise VaultCommandError(f"{program} did not sign ({done.stderr.decode('utf-8', 'replace').strip()[-300:]!a}), so nothing was "
                                "sealed: check `git config user.signingkey` and approve the signature")
    try:
        vault_store.check_signature(content, done.stdout)
    except vault_store.Refused:
        raise VaultCommandError(f"the signature is not by a key of {vault_store.SIGNERS}, so nothing was sealed. If the "
                                "MacBook's lid is closed, open it: Touch ID cannot sign then, and the signature comes out empty. If it "
                                "is open, point `git config user.signingkey` at the release key") from None
    return done.stdout


def _more_arrives(terminal: int) -> bool:
    return bool(select.select([terminal], [], [], PASTE_GAP)[0])


def _unseen_line(terminal: int, prompt: str) -> bytes:
    print(prompt, end=" ", flush=True)
    line = b""
    while b"\n" not in line:
        more = os.read(terminal, 4096)
        if not more or b"\x04" in more:
            raise VaultCommandError("the value was not finished, so nothing was sealed: run this again")
        for byte in more:
            line = line.decode("utf-8", "ignore")[:-1].encode() if byte in ERASE else line + bytes([byte])
    print()
    line, _, rest = line.partition(b"\n")
    if rest or _more_arrives(terminal):
        while _more_arrives(terminal):
            os.read(terminal, 4096)
        raise VaultCommandError("the value has more than one line, so nothing was sealed: put it in a file and give --file")
    return line


def _typed(place: str) -> bytes:
    terminal = sys.stdin.fileno()
    before = termios.tcgetattr(terminal)
    unseen = termios.tcgetattr(terminal)
    # ext: a terminal that reads by lines cuts a pasted line at 1024 bytes on macOS, without an error.
    unseen[3] &= ~(termios.ECHO | termios.ICANON)
    unseen[6][termios.VMIN], unseen[6][termios.VTIME] = 1, 0
    termios.tcsetattr(terminal, termios.TCSAFLUSH, unseen)
    try:
        first = _unseen_line(terminal, f"Value of {place} (it is not shown):")
        second = _unseen_line(terminal, "The same value again:")
    finally:
        termios.tcsetattr(terminal, termios.TCSAFLUSH, before)
    if first != second:
        raise VaultCommandError("the two values differ, so nothing was sealed: run this again")
    if any(byte < 32 or byte == 127 for byte in first):
        raise VaultCommandError("a control key, such as an arrow, is in the value, so nothing was sealed: run this again, or give --file")
    return first


def _value(place: str, file: Path | None) -> str:
    if file is None:
        content = _typed(place)
    else:
        try:
            with file.open("rb") as opened:
                content = opened.read(vault_store.SIZE_LIMIT + 1)
        except OSError as error:
            raise VaultCommandError(f"{file} cannot be read: {error.strerror}") from None
    if not content:
        raise VaultCommandError("the value is empty, so nothing was sealed: run this again with the value")
    if len(content) > vault_store.SIZE_LIMIT:
        raise VaultCommandError(f"the value is over {vault_store.SIZE_LIMIT // 1024} KiB, more than one folder holds")
    try:
        value = content.decode("utf-8")
    except UnicodeDecodeError:
        raise VaultCommandError("the value is not UTF-8 text: seal a text form of it, such as base64") from None
    if "\0" in value:
        raise VaultCommandError("the value holds a NUL character, which no environment variable can carry: seal a text form of it, "
                                "such as base64")
    return value


def seal(environment: str, place: str, file: Path | None, directory: str | Path | None = None) -> int:
    if not sys.stdin.isatty():
        raise VaultCommandError("a person seals a value at a terminal, so an agent or a script cannot: run "
                                "`bkf vault seal ENV FOLDER/NAME` in your own terminal")
    folder, _, name = place.partition("/")
    if problem := vault_section.value_name_problem(name):
        raise VaultCommandError(f"{place!a} is not FOLDER/NAME: {name!a} {problem}")
    root = _root(directory)
    commit = _fetch_main(root, bkf_release.RELEASE_TAGS)
    declared = _declared(_vault_at(root, commit, ON_MAIN)[1], environment, ON_MAIN)
    if folder not in declared.folders:
        raise VaultCommandError(f"{environment} has no folder {folder!a} {ON_MAIN}: name one of {', '.join(declared.folders)}, or "
                                f"declare it there, commit it on {bkf_release.TARGET} and push it")
    repository_id, sealing_key = _proved(root, declared.rotation, environment)
    program = shutil.which("age")
    if program is None:
        raise VaultCommandError("age is not installed: install it with `brew install age`")
    value = _value(f"{environment}/{place}", file)
    at = vault_store.utc(time.time())
    locked = vault_store.Age(Path(program)).lock(json.dumps({
        "v": 1, "repository_id": repository_id, "environment": environment, "folder": folder, "name": name, "value": value, "at": at,
    }).encode(), sealing_key)
    if len(locked) > vault_store.SIZE_LIMIT:
        raise VaultCommandError(f"the sealed value is over {vault_store.SIZE_LIMIT // 1024} KiB, the most a rotation accepts")
    path = f"sealed/{environment}/{place}.age"
    vault_store.Branch(root, time.time).push(f"vault: sealed {environment}/{place}",
                                             {path: locked, f"{path}.sig": _signature(root, locked)}, {})
    print(f"Sealed {environment}/{place} at {at}, fingerprint {vault_store.fingerprint(locked)}.")
    if value.endswith("\n"):
        print("The value ends with a line break, as its file does: seal it again without one if that is not wanted.")
    print(f"It waits on the branch {vault_store.BRANCH} until `bkf release {declared.rotation}` applies it.")
    return EXIT_OK


class _BranchReader(vault_store.Branch):
    def read(self) -> tuple[dict[str, bytes], dict[str, str]]:
        tip = self._fetch()
        statuses = {file.path: self.blob(file) if self._readable(file) else b"" for file in self._files(tip, "status")}
        sealed = {file.path: vault_store.fingerprint(self.blob(file)) if self._readable(file) else "unreadable"
                  for file in self._files(tip, "sealed") if not file.path.endswith(".sig")}
        return statuses, sealed

    @staticmethod
    def _readable(file: vault_store.File) -> bool:
        return file.mode in vault_store.REGULAR_FILES and file.size <= vault_store.SIZE_LIMIT


def _moment(text: object) -> datetime.datetime:
    if not isinstance(text, str):
        raise ValueError
    return datetime.datetime.strptime(text, vault_store.TIME_FORMAT).replace(tzinfo=datetime.timezone.utc)


def _status_lines(vault: vault_section.Vault, environment: vault_section.Environment, content: bytes | None,
                  now: datetime.datetime) -> list[str]:
    again = f"run `bkf release {environment.rotation}`"
    if content is None:
        return [f"{environment.name}: no rotation has reported yet: {again}"]
    try:
        status = json.loads(content)
        at, finished = _moment(status["at"]), status["finished"] is True
        changed = sorted((_moment(moment), place) for place, moment in status["changed"].items())
        for _, place in changed:
            folder, _, name = place.partition("/")
            if not vault_section.NAME.fullmatch(folder) or vault_section.value_name_problem(name):
                raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return [f"{environment.name}: status/{environment.name}.json is not what a rotation writes: {again}"]
    lines = [f"{environment.name}: last rotation on {at:%Y-%m-%d}, {'finished' if finished else f'NOT FINISHED: see its run, then {again}'}"]
    for moment, place in changed:
        if place.partition("/")[0] not in environment.folders:
            continue
        limit = vault.max_age_days.get(place, vault.max_age_days[vault_section.DEFAULT_AGE])
        age = now - moment
        due = "not rotated" if limit is None else f"limit {limit}"
        if limit is not None and age > datetime.timedelta(days=limit):
            due += ", OVERDUE"
        lines.append(f"  {place}: changed on {moment:%Y-%m-%d}, {age.days} days ago ({due})")
    return lines


def status(directory: str | Path | None = None) -> int:
    root = _root(directory)
    _, vault = _vault_at(root, _fetch_main(root), ON_MAIN)
    statuses, sealed = _BranchReader(root, time.time).read()
    now = datetime.datetime.fromtimestamp(time.time(), datetime.timezone.utc)
    lines = [line for environment in vault.environments.values()
             for line in _status_lines(vault, environment, statuses.get(f"status/{environment.name}.json"), now)]
    if sealed:
        lines += ["Waiting for a rotation:", *(f"  {path.removeprefix('sealed/').removesuffix('.age')!a}, fingerprint {mark}"
                                               for path, mark in sorted(sealed.items()))]
    print("\n".join([*lines, f"This is read from {DECLARATION_NAME} on origin/{bkf_release.TARGET} and the branch {vault_store.BRANCH}: "
                      "whoever can push to this repository could have changed it."]))
    return EXIT_OK


DESCRIPTION = """The repository's vault, whose values live in Google Secret Manager. The Mac reads no value. Google is changed
from another device: its owner runs bkf/tooling/vault_google.py in Google's Cloud Shell, from a clone of bkf kept there,
as bkf/tooling/vault-owner.md says."""


def build_parser() -> argparse.ArgumentParser:
    parser = bkf_help.GroupParser(prog="bkf vault", description=DESCRIPTION)
    commands = parser.add_subparsers(dest="command", required=True)
    sealing = commands.add_parser("seal", help="seal a value that you type or paste, for the next rotation to put in Google",
                                  description="Lock a value for the vault, sign it with Touch ID and push it to the branch vault, where "
                                              "it waits for the next rotation. Nothing on this Mac can open it again.")
    sealing.add_argument("environment", metavar="ENV", help="an environment of the vault section of bkf.json")
    sealing.add_argument("place", metavar="FOLDER/NAME", help="the folder and the name of the value")
    sealing.add_argument("--file", type=Path, metavar="PATH",
                         help="read the value from this file, exactly as it is, such as one with several lines")
    commands.add_parser("status", help="show how old each value is, what is overdue and what waits for a rotation")
    commands.add_parser("setup", help="print the vault section and the bkf commit on origin/main, to give to "
                                      "`vault_google.py setup` or `start`")
    return parser


def main(argv: list[str] | None = None, directory: str | Path | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "seal":
            return seal(args.environment, args.place, args.file, directory)
        return status(directory) if args.command == "status" else setup(directory)
    except KeyboardInterrupt:
        print("\nbkf vault: cancelled", file=sys.stderr)
        return EXIT_CANCELLED
    except (VaultCommandError, vault_store.VaultError, vault_section.SectionError, bkf_release.ReleaseError, bkf_release.Unchecked,
            release_runs.FetchError, merge_git.GitError) as error:
        print(f"bkf vault: {error}", file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
