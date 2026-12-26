from __future__ import annotations

import base64
import binascii
import dataclasses
import datetime
import hashlib
import http.client
import json
import os
import re
import subprocess
import tempfile
import traceback
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

import vault_section

API = "https://secretmanager.googleapis.com/v1"
SIGNERS = Path(__file__).resolve().with_name("release_signers")
NAMESPACE = "bkf-vault"
BRANCH = "vault"
SIZE_LIMIT = 64 * 1024
REQUEST_SECONDS = 30
RETRY_DELAYS = (2.0, 4.0, 8.0)
SETTLE_SECONDS = 15 * 60
SETTLE_STREAK = 10
SETTLE_PAUSE = 1.0
CLOCK_TOLERANCE = 5 * 60
PUSH_ATTEMPTS = 5
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
NOTE_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}")
TOKEN = re.compile(r"[\x21-\x7e]+")
PRIVATE_KEY = re.compile(r"AGE-SECRET-KEY-(?:PQ-)?1[02-9AC-HJ-NP-Z]{58}")
SEALED_KEYS = {"v", "repository_id", "environment", "folder", "name", "value", "at"}
REGULAR_FILES = ("100644", "100755")
AUTHOR = {f"GIT_{role}_{field}": value for role in ("AUTHOR", "COMMITTER")
          for field, value in (("NAME", "bkf vault"), ("EMAIL", "vault@bkf.invalid"))}

Send = Callable[[str, str, Mapping[str, str], bytes | None], tuple[int, bytes]]


class VaultError(Exception):
    pass


class Refused(Exception):
    pass


class AgeRefused(VaultError):
    pass


class AppliedLate(VaultError):
    pass


class RunFailed(VaultError):
    def __init__(self, outcome: Outcome) -> None:
        super().__init__("; ".join(outcome.failures))
        self.outcome = outcome


@dataclasses.dataclass(frozen=True)
class Applied:
    place: str
    fingerprint: str


@dataclasses.dataclass
class Outcome:
    sealing_key: str
    applied: list[Applied] = dataclasses.field(default_factory=list)
    changed: list[str] = dataclasses.field(default_factory=list)
    unconfirmed: list[str] = dataclasses.field(default_factory=list)
    applied_late: bool = False
    finished: bool = False
    failures: list[str] = dataclasses.field(default_factory=list)
    read_files: dict[str, str] = dataclasses.field(default_factory=dict)


def utc(moment: float) -> str:
    return datetime.datetime.fromtimestamp(int(moment), datetime.timezone.utc).strftime(TIME_FORMAT)


def _is_utc(text: object) -> bool:
    try:
        return isinstance(text, str) and datetime.datetime.strptime(text, TIME_FORMAT).strftime(TIME_FORMAT) == text
    except ValueError:
        return False


def fingerprint(sealed: bytes) -> str:
    return hashlib.sha256(sealed).hexdigest()[:16]


def _value_problem(value: object) -> str | None:
    if not isinstance(value, str):
        return "is not text"
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return "is not valid UTF-8 text"
    return "holds a NUL character, which no environment variable can carry" if "\0" in value else None


def _json(content: bytes) -> object:
    try:
        return json.loads(content)
    except ValueError:
        return None


def _encoded(content: object) -> bytes:
    return json.dumps(content, sort_keys=True, separators=(",", ":")).encode()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *arguments: object) -> None:
        return None


def http_send(method: str, url: str, headers: Mapping[str, str], body: bytes | None) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=REQUEST_SECONDS) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.read()


class Age:
    def __init__(self, program: Path) -> None:
        self._program = Path(program)

    def _run(self, name: str, arguments: list[str], given: bytes) -> bytes:
        program = self._program.with_name(name)
        try:
            done = subprocess.run([str(program), *arguments], input=given, capture_output=True, env={}, check=False)
        except OSError as error:
            raise VaultError(f"{program} did not start ({error.strerror}): install age 1.4.0, with age-keygen beside age") from None
        if done.returncode:
            raise AgeRefused(f"{name} refused with exit {done.returncode}: check that the key is the right one and that age is 1.4.0")
        return done.stdout

    def new_private_key(self) -> str:
        found = PRIVATE_KEY.search(self._run("age-keygen", [], b"").decode("ascii", "replace"))
        if found is None:
            raise VaultError("age-keygen printed no private key: check that age is 1.4.0")
        return found.group()

    def public_half(self, private_key: str) -> str:
        return self._run("age-keygen", ["-y"], private_key.encode()).decode("ascii", "replace").strip()

    def lock(self, content: bytes, recipient: str) -> bytes:
        if not vault_section.AGE_RECIPIENT.fullmatch(recipient):
            raise VaultError("the key to lock for is not the public half of an age key: it starts with age1")
        return self._run("age", ["-e", "-r", recipient], content)

    def open(self, locked: bytes, private_key: str) -> bytes:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "locked.age"
            path.write_bytes(locked)
            return self._run("age", ["-d", "-i", "-", str(path)], private_key.encode())


@dataclasses.dataclass(frozen=True)
class _Version:
    number: int
    content: bytes | None


class _Google:
    def __init__(self, project: str, token: Callable[[], str], send: Send, clock: Callable[[], float],
                 sleep: Callable[[float], None]) -> None:
        self._project = project
        self._new_token = token
        self._send = send
        self._clock = clock
        self._sleep = sleep
        self._token: str | None = None
        self._newest: dict[str, _Version] = {}
        self._first_seen: dict[str, int] = {}
        self._before: dict[str, int] = {}
        self._sent: dict[str, list[bytes]] = {}
        self._confirmed: dict[str, int] = {}

    def _call(self, method: str, path: str, body: object = None, accept: tuple[str, ...] = ()) -> tuple[str, dict]:
        delays = list(RETRY_DELAYS)
        renewed = False
        while True:
            if self._token is None:
                self._token = self._new_token()
                if not TOKEN.fullmatch(self._token):
                    raise VaultError("the token for Google is empty or malformed: check the exchange that gives it")
            headers = {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}
            try:
                code, content = self._send(method, f"{API}/projects/{self._project}/secrets/{path}", headers,
                                           None if body is None else _encoded(body))
            except (OSError, http.client.HTTPException) as error:
                code, content, problem = 0, b"", type(error).__name__
            else:
                problem = f"HTTP {code}"
            if code == 401 and not renewed:
                self._token, renewed = None, True
                continue
            if (code in (0, 429) or code >= 500) and delays:
                self._sleep(delays.pop(0))
                renewed = False
                continue
            answer = _json(content)
            if code == 200 and isinstance(answer, dict):
                return "OK", answer
            error = answer.get("error") if isinstance(answer, dict) else None
            status = str(error.get("status")) if isinstance(error, dict) else ""
            if code != 200 and status in accept:
                return status, {}
            named = f" {status}" if re.fullmatch(r"[A-Z_]+", status) else ""
            raise VaultError(f"Google did not do {method} {path}: {problem}{named}; check that `bkf vault setup` is applied for this "
                             "secret and that this identity has a grant on it, then run again")

    @staticmethod
    def _number(secret: str, entry: object) -> int:
        name = entry.get("name") if isinstance(entry, dict) else None
        found = re.fullmatch(rf"projects/[^/]+/secrets/{re.escape(secret)}/versions/([0-9]+)", name if isinstance(name, str) else "")
        if found is None:
            raise VaultError(f"Google's answer about {secret} names no version of it: its API changed and vault_store.py must follow")
        return int(found.group(1))

    def _access(self, secret: str, version: int | str) -> tuple[str, _Version | None]:
        status, answer = self._call("GET", f"{secret}/versions/{version}:access", accept=("NOT_FOUND", "FAILED_PRECONDITION"))
        if status != "OK":
            return status, None
        payload = answer.get("payload")
        try:
            content = base64.b64decode(payload["data"], validate=True) if payload.get("data") else b""
        except (AttributeError, KeyError, TypeError, binascii.Error):
            raise VaultError(f"Google's answer about {secret} has no readable payload: run again") from None
        return status, _Version(self._number(secret, answer), content)

    def newest(self, secret: str) -> _Version:
        found = self._newest.get(secret)
        if found is None:
            found = self._access(secret, "latest")[1] or _Version(0, None)
            self._first_seen[secret] = max(found.number, 1)
        while True:
            status, following = self._access(secret, found.number + 1)
            if status == "NOT_FOUND":
                break
            found = following or _Version(found.number + 1, None)
        self._newest[secret] = found
        return found

    def add(self, secret: str, content: bytes) -> None:
        if len(content) > SIZE_LIMIT:
            raise VaultError(f"{secret} would pass {SIZE_LIMIT // 1024} KiB, the most Google keeps in one version: remove what is not used")
        self._before.setdefault(secret, self.newest(secret).number)
        self._sent.setdefault(secret, []).append(content)
        _, answer = self._call("POST", f"{secret}:addVersion", {"payload": {"data": base64.b64encode(content).decode()}})
        number = self._number(secret, answer)
        written = self._access(secret, number)[1]
        if written != _Version(number, content):
            raise VaultError(f"version {number} of {secret} does not read back as it was written: run again")
        self._newest[secret] = written
        self._confirmed[secret] = number

    @staticmethod
    def _is_live(entry: dict) -> bool:
        return entry.get("state") != "DESTROYED" and "scheduledDestroyTime" not in entry

    def _older(self, secret: str, newest: int) -> list[int]:
        live: dict[int, bool] = {}
        page = ""
        while True:
            _, answer = self._call("GET", f"{secret}/versions?pageSize=1000{page}")
            live |= {self._number(secret, entry): self._is_live(entry) for entry in answer.get("versions", [])}
            following = answer.get("nextPageToken")
            if not following:
                break
            page = f"&pageToken={urllib.request.quote(following, safe='')}"
        not_listed_yet = set(range(self._first_seen[secret], newest)) - set(live)
        return sorted({number for number, alive in live.items() if alive and number < newest} | not_listed_yet)

    def _wait(self, secret: str, number: int, deadline: float) -> None:
        streak = 0
        while True:
            latest = self._access(secret, "latest")[1]
            streak = streak + 1 if latest is not None and latest.number == number else 0
            if streak == SETTLE_STREAK:
                return
            if self._clock() >= deadline:
                raise VaultError(f"Google still does not name version {number} as the latest of {secret} after "
                                 f"{SETTLE_SECONDS // 60} minutes: the older versions stay, and the next rotation finishes this")
            self._sleep(SETTLE_PAUSE)

    def _destroy(self, secret: str, number: int) -> None:
        status, _ = self._call("POST", f"{secret}/versions/{number}:destroy", {}, accept=("FAILED_PRECONDITION",))
        if status != "OK" and self._is_live(self._call("GET", f"{secret}/versions/{number}")[1]):
            raise VaultError(f"Google did not destroy version {number} of {secret}: the next rotation tries again")

    def _refuse_if_ours_is_buried(self, secret: str, newest: _Version) -> None:
        sent = self._sent.get(secret, [])
        if not sent or newest.number in (self._before[secret], self._confirmed.get(secret)) or newest.content == sent[-1]:
            return
        if newest.content in sent:
            raise AppliedLate(f"version {newest.number} of {secret} is an earlier write of this run that Google applied after a later one: "
                              "check its values before the next run, which would keep them")
        raise VaultError(f"version {newest.number} of {secret} was added by someone else during this run: "
                         "read what changed in Google's log, then run again")

    def settle(self, secrets: Iterable[str]) -> None:
        due = {}
        for secret in secrets:
            newest = self.newest(secret)
            self._refuse_if_ours_is_buried(secret, newest)
            number = newest.number
            older = self._older(secret, number) if number else []
            if older or number > self._before.get(secret, number):
                due[secret] = (number, older)
        deadline = self._clock() + SETTLE_SECONDS
        for secret, (number, _) in due.items():
            self._wait(secret, number, deadline)
        for secret, (_, older) in due.items():
            for number in older:
                self._destroy(secret, number)


@dataclasses.dataclass
class _Record:
    sealing_private_key: str
    changed: dict[str, str] = dataclasses.field(default_factory=dict)
    notes: dict[str, str] = dataclasses.field(default_factory=dict)
    taken: dict[str, str] = dataclasses.field(default_factory=dict)
    pending: dict | None = None

    def encode(self) -> bytes:
        return _encoded({"changed": self.changed, "sealing_private_key": self.sealing_private_key,
                         "state": {"notes": self.notes, "taken": self.taken, "pending": self.pending}})

    @classmethod
    def decode(cls, content: bytes, secret: str) -> _Record:
        document = _json(content)
        state = document.get("state") if isinstance(document, dict) else None
        if (not isinstance(state, dict) or set(document) != {"changed", "sealing_private_key", "state"}
                or set(state) != {"notes", "taken", "pending"}
                or not all(isinstance(part, dict) for part in (document["changed"], state["notes"], state["taken"]))
                or not all(_is_utc(moment) for moment in document["changed"].values())
                or not isinstance(document["sealing_private_key"], str)
                or not PRIVATE_KEY.fullmatch(document["sealing_private_key"])):
            raise VaultError(f"{secret} does not hold what a rotation writes there: the owner must enable its last good version")
        return cls(document["sealing_private_key"], document["changed"], **state)


class Store:
    def __init__(self, vault: vault_section.Vault, environment: str, *, token: Callable[[], str], send: Send,
                 clock: Callable[[], float], sleep: Callable[[float], None], age: Path) -> None:
        if environment not in vault.environments:
            raise VaultError(f"bkf.json: vault.environments has no {environment}: declare it, or name one of "
                             f"{', '.join(vault.environments)}")
        self.vault = vault
        self.environment = vault.environments[environment]
        self.age = Age(age)
        self.clock = clock
        self.written: list[str] = []
        self._applied: set[str] = set()
        self._google = _Google(vault.number, token, send, clock, sleep)
        self._record_secret = vault.record_secret(environment)
        self._opened: _Record | None = None

    @property
    def _record(self) -> _Record:
        if self._opened is None:
            raise VaultError(f"{self._record_secret} is not open: call open() or create() first")
        return self._opened

    @property
    def private_key(self) -> str:
        return self._record.sealing_private_key

    @property
    def changed(self) -> dict[str, str]:
        return dict(self._record.changed)

    @property
    def unconfirmed(self) -> list[str]:
        pending = self._opened.pending if self._opened else None
        return sorted(self._applied | set(pending["changed"] if pending else ()))

    def _secret(self, folder: str) -> str:
        if folder not in self.environment.folders:
            raise VaultError(f"{self.environment.name} has no folder {folder!a}: name one of {', '.join(self.environment.folders)}, "
                             "or declare it in the vault section of bkf.json")
        return self.vault.folder_secret(self.environment.name, folder)

    def _content(self, secret: str) -> bytes | None:
        newest = self._google.newest(secret)
        if newest.number and newest.content is None:
            raise VaultError(f"the newest version of {secret} ({newest.number}) is disabled or destroyed: the owner must enable it, or "
                             "add the wanted content as a new version")
        return newest.content

    def read(self, folder: str) -> dict[str, str]:
        secret = self._secret(folder)
        content = self._content(secret)
        if content is None:
            return {}
        values = _json(content)
        if not isinstance(values, dict):
            raise VaultError(f"{secret} does not hold a JSON object of names and values: the owner must enable its last good version")
        for name, value in values.items():
            if problem := vault_section.value_name_problem(name) or _value_problem(value):
                raise VaultError(f"{secret}: {name!a} {problem}")
        return values

    def fits(self, folder: str, values: Mapping[str, str]) -> bool:
        return len(_encoded({**self.read(folder), **values})) <= SIZE_LIMIT

    def write(self, folder: str, values: Mapping[str, str], removed: Iterable[str] = ()) -> None:
        removed = list(removed)
        now = utc(self.clock())
        self._change(folder, values, removed, {name: now for name in [*values, *removed]}, {})

    def take(self, folder: str, values: Mapping[str, str], times: Mapping[str, str], files: Mapping[str, str]) -> None:
        self._change(folder, values, [], times, files)

    def _change(self, folder: str, values: Mapping[str, str], removed: list[str], times: Mapping[str, str],
                files: Mapping[str, str]) -> None:
        secret = self._secret(folder)
        for name in times:
            if problem := vault_section.value_name_problem(name) or (_value_problem(values[name]) if name in values else None):
                raise VaultError(f"{folder}/{name!a} {problem}")
        if both := sorted(set(values) & set(removed)):
            raise VaultError(f"{folder}: {', '.join(both)} is both set and removed: ask for one of them")
        if not times:
            return
        self._finish_pending()
        content = _encoded({name: value for name, value in {**self.read(folder), **values}.items() if name not in removed})
        if len(content) > SIZE_LIMIT:
            raise VaultError(f"{folder} would pass {SIZE_LIMIT // 1024} KiB, the most one folder holds: remove what is not used, or use "
                             "another folder")
        changed = {f"{folder}/{name}": moment for name, moment in times.items()}
        self._record.pending = {"folder": folder, "after": self._google.newest(secret).number, "taken": dict(files),
                                "changed": {place: max(moment, self._record.changed.get(place, ""))
                                            for place, moment in changed.items()}}
        self._save()
        self._google.add(secret, content)
        self._finish_pending()
        self._save()
        self._applied -= set(changed)
        self.written += [place for place in changed if place not in self.written]

    def _finish_pending(self) -> None:
        pending = self._record.pending
        if pending is None:
            return
        if self._google.newest(self._secret(pending["folder"])).number > pending["after"]:
            self._record.changed |= pending["changed"]
            self._record.taken |= pending["taken"]
            self._applied |= set(pending["changed"])
        self._record.pending = None

    def _save(self) -> None:
        content = self._record.encode()
        if content != self._content(self._record_secret):
            self._google.add(self._record_secret, content)

    def note(self, key: str) -> str:
        return self._record.notes.get(self._note_key(key), "")

    def put_note(self, key: str, text: str) -> None:
        key = self._note_key(key)
        if problem := _value_problem(text):
            raise VaultError(f"the note {key} {problem}")
        kept = {name: value for name, value in self._record.notes.items() if name != key}
        self._finish_pending()
        self._record.notes = {**kept, key: text} if text else kept
        self._save()

    @staticmethod
    def _note_key(key: str) -> str:
        if not NOTE_KEY.fullmatch(key):
            raise VaultError(f"{key[:200]!a} is not a key of a note: use letters, digits and _ . : / -, at most 128 characters")
        return key

    def create(self) -> str:
        if self._google.newest(self._record_secret).number:
            raise VaultError(f"{self._record_secret} already has a version, so nothing was created: sign the rotation again without "
                             "CREATE, and it prints the sealing key's public half")
        if self.environment.sealing_key is not None:
            raise VaultError(f"bkf.json declares vault.environments.{self.environment.name}.sealing_key, but {self._record_secret} has "
                             "no version: find out what happened to the store, and to create it anew remove the key from bkf.json first")
        self._opened = _Record(self.age.new_private_key())
        self._save()
        return self.age.public_half(self.private_key)

    def open(self) -> str:
        content = self._content(self._record_secret)
        if content is None:
            raise VaultError(f"{self._record_secret} has no version: if this environment was never created, sign a rotation with "
                             "--param CREATE=yes; if it was, find out what happened to the store")
        self._opened = _Record.decode(content, self._record_secret)
        public_half = self.age.public_half(self.private_key)
        if self.environment.sealing_key not in (None, public_half):
            raise VaultError(f"vault.environments.{self.environment.name}.sealing_key in bkf.json is not the public half of the key in "
                             f"{self._record_secret}: put back the one that the creating rotation printed")
        self._finish_pending()
        self._applied.clear()
        return public_half

    def was_taken(self, path: str, digest: str) -> bool:
        return self._record.taken.get(path) == digest

    def settle(self) -> None:
        self._finish_pending()
        self._save()
        self._google.settle([*(self._secret(folder) for folder in self.environment.folders), self._record_secret])

    def close(self) -> None:
        if self._record.taken:
            self._record.taken = {}
            self._save()
            self._google.settle([self._record_secret])

    def recovery_key(self) -> str:
        secret = self.vault.recovery_secret
        content = self._content(secret)
        if content is None:
            raise VaultError(f"{secret} has no version: the owner must give the public half of the recovery key to `vault_google.py setup`")
        return content.decode("ascii", "replace").strip()


@dataclasses.dataclass(frozen=True)
class File:
    path: str
    mode: str
    oid: str
    size: int


class Branch:
    def __init__(self, clone: Path, clock: Callable[[], float], credentials: Mapping[str, str] | None = None) -> None:
        self._clone = Path(clone)
        self._clock = clock
        self._credentials = credentials

    def _git(self, *arguments: str, given: bytes = b"", accept_failure: bool = False,
             extra: Mapping[str, str] | None = None) -> subprocess.CompletedProcess[bytes]:
        done = subprocess.run(
            ["git", "-C", str(self._clone), "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "gc.auto=0",
             "-c", "push.followTags=false", *arguments],
            input=given, capture_output=True, check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1", **(extra or {})})
        if done.returncode and not accept_failure:
            raise VaultError(f"git {arguments[0]} failed on the branch {BRANCH}: {done.stderr.decode('utf-8', 'replace').strip()[-300:]!a}")
        return done

    def _fetch(self) -> str | None:
        ref = f"refs/heads/{BRANCH}"
        listed = self._git("ls-remote", "origin", ref, extra=self._credentials).stdout.decode("utf-8", "surrogateescape").splitlines()
        if not any(line.partition("\t")[2] == ref for line in listed):
            return None
        self._git("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules", "origin", f"+{ref}:refs/bkf/{BRANCH}",
                  extra=self._credentials)
        return self._git("rev-parse", "--verify", f"refs/bkf/{BRANCH}^{{commit}}").stdout.decode().strip()

    def _files(self, tip: str | None, folder: str) -> list[File]:
        if tip is None:
            return []
        files = []
        for line in self._git("ls-tree", "-r", "-z", "--long", "--full-tree", tip, "--", folder).stdout.split(b"\0"):
            if line:
                about, _, path = line.partition(b"\t")
                mode, _, oid, size = about.decode().split()
                files.append(File(path.decode("utf-8", "surrogateescape"), mode, oid, int(size) if size.isdigit() else 0))
        return files

    def sealed(self, environment: str) -> list[File]:
        return self._files(self._fetch(), f"sealed/{environment}")

    def blob(self, file: File) -> bytes:
        return self._git("cat-file", "blob", file.oid).stdout

    def _commit(self, tip: str | None, message: str, files: Mapping[str, bytes], removed: Mapping[str, str]) -> str | None:
        with tempfile.TemporaryDirectory() as folder:
            index = {"GIT_INDEX_FILE": str(Path(folder) / "index")}
            if tip is not None:
                self._git("read-tree", tip, extra=index)
            present = {file.path: file.oid for file in self._files(tip, "sealed")}
            lines = [f"0 {'0' * len(oid)}\t{path}" for path, oid in removed.items() if present.get(path) == oid]
            for path, content in files.items():
                oid = self._git("hash-object", "-w", "--stdin", given=content).stdout.decode().strip()
                lines.append(f"100644 {oid}\t{path}")
            self._git("update-index", "--add", "--replace", "-z", "--index-info", extra=index,
                      given="".join(f"{line}\0" for line in lines).encode("utf-8", "surrogateescape"))
            tree = self._git("write-tree", extra=index).stdout.decode().strip()
        if tip is not None and tree == self._git("rev-parse", f"{tip}^{{tree}}").stdout.decode().strip():
            return None
        date = f"@{int(self._clock())} +0000"
        return self._git("commit-tree", *(["-p", tip] if tip else []), "-m", message, tree,
                         extra={**AUTHOR, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}).stdout.decode().strip()

    def push(self, message: str, files: Mapping[str, bytes], removed: Mapping[str, str]) -> None:
        for _ in range(PUSH_ATTEMPTS):
            tip = self._fetch()
            commit = self._commit(tip, message, files, removed)
            if commit is None:
                return
            pushed = self._git("push", "--quiet", "origin", f"{commit}:refs/heads/{BRANCH}", accept_failure=True, extra=self._credentials)
            if pushed.returncode == 0:
                return
            if self._fetch() == tip:
                raise VaultError(f"GitHub refused the push to the branch {BRANCH}: {pushed.stderr.decode('utf-8', 'replace').strip()[-300:]!a}; "
                                 "check that the job may write contents, then run again")
        raise VaultError(f"the branch {BRANCH} changed during each of {PUSH_ATTEMPTS} pushes: see who pushes to it, then run again")


def check_signature(content: bytes, signature: bytes) -> None:
    if not SIGNERS.is_file():
        raise VaultError(f"{SIGNERS} is missing, so no signature can be checked: run from a whole clone of bkf")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "signature"
        path.write_bytes(signature)
        done = subprocess.run(["ssh-keygen", "-Y", "verify", "-f", str(SIGNERS), "-I", "release", "-n", NAMESPACE, "-s", str(path)],
                              input=content, capture_output=True, check=False)
    if done.returncode:
        raise Refused(f"its signature is not by a signer of release_signers in the namespace {NAMESPACE}: seal it again")


def _regular(branch: Branch, file: File) -> bytes:
    if file.mode not in REGULAR_FILES:
        raise Refused("it is not a regular file: seal it again")
    if file.size > SIZE_LIMIT:
        raise Refused(f"it is over {SIZE_LIMIT // 1024} KiB: seal a smaller value")
    return branch.blob(file)


@dataclasses.dataclass(frozen=True)
class _Sealed:
    folder: str
    name: str
    value: str
    at: str


def _opened(store: Store, folder: str, name: str, content: bytes) -> _Sealed:
    try:
        document = _json(store.age.open(content, store.private_key))
    except AgeRefused:
        raise Refused("it does not open with this environment's sealing key: seal it again with the present one") from None
    if not isinstance(document, dict) or set(document) != SEALED_KEYS or type(document["v"]) is not int or document["v"] != 1:
        raise Refused("its content is not a sealed value of version 1: seal it again with `bkf vault seal`")
    made_for = {"repository_id": store.vault.repository_id, "environment": store.environment.name, "folder": folder, "name": name}
    for key, wanted in made_for.items():
        if document[key] != wanted:
            raise Refused(f"it was sealed for another {key}: seal it for this place")
    if problem := _value_problem(document["value"]):
        raise Refused(f"its value {problem}: seal it again")
    at = document["at"]
    if not _is_utc(at):
        raise Refused("its time is not UTC as YYYY-MM-DDTHH:MM:SSZ: seal it again with `bkf vault seal`")
    if at > utc(store.clock() + CLOCK_TOLERANCE):
        raise Refused(f"it was sealed at {at}, in the future: check the clock of the Mac and seal it again")
    last = store.changed.get(f"{folder}/{name}")
    if last is not None and at <= last:
        raise Refused(f"it was sealed at {at}, not later than the last change of this name, at {last}: seal it again if it is still wanted")
    return _Sealed(folder, name, document["value"], at)


def _place(store: Store, path: str) -> tuple[str, str]:
    parts = path.split("/")
    if len(parts) != 4 or not parts[3].endswith(".age"):
        raise Refused("it is not where a sealed value goes, sealed/<environment>/<folder>/<NAME>.age with its .sig beside it: seal it again")
    folder, name = parts[2], parts[3].removesuffix(".age")
    if folder not in store.environment.folders:
        raise Refused(f"{store.environment.name} has no such folder in the vault section of bkf.json: declare it or seal it for another")
    if problem := vault_section.value_name_problem(name):
        raise Refused(f"{name!a} {problem}")
    return folder, name


def take_in(store: Store, branch: Branch, outcome: Outcome) -> None:
    files = {file.path: file for file in branch.sealed(store.environment.name)}
    accepted: dict[str, list[tuple[_Sealed, bytes, dict[str, str], str]]] = {}
    for path, file in sorted(files.items()):
        if path.endswith(".age.sig") and path.removesuffix(".sig") in files:
            continue
        signature = files.get(f"{path}.sig")
        read = {part.path: part.oid for part in (file, signature) if part is not None}
        try:
            folder, name = _place(store, path)
            content = _regular(branch, file)
            if store.was_taken(path, hashlib.sha256(content).hexdigest()):
                outcome.applied.append(Applied(f"{folder}/{name}", fingerprint(content)))
                outcome.read_files |= read
                continue
            if signature is None:
                raise Refused("it has no signature beside it: seal it again")
            check_signature(content, _regular(branch, signature))
            sealed = _opened(store, folder, name, content)
            together = {other.name: other.value for other, *_ in accepted.get(folder, [])}
            if not store.fits(folder, {**together, name: sealed.value}):
                raise Refused(f"{folder} would pass {SIZE_LIMIT // 1024} KiB with it: remove what is not used, or use another folder")
        except Refused as refusal:
            outcome.failures.append(f"the sealed value {path[:200]!a} was refused: {refusal}")
            outcome.read_files |= read
            continue
        accepted.setdefault(folder, []).append((sealed, content, read, path))
    for folder, batch in accepted.items():
        store.take(folder, {sealed.name: sealed.value for sealed, *_ in batch}, {sealed.name: sealed.at for sealed, *_ in batch},
                   {path: hashlib.sha256(content).hexdigest() for _, content, _, path in batch})
        for sealed, content, read, _ in batch:
            outcome.applied.append(Applied(f"{folder}/{sealed.name}", fingerprint(content)))
            outcome.read_files |= read


def back_up(store: Store, branch: Branch) -> None:
    name = store.environment.name
    folders = {folder: store.read(folder) for folder in store.environment.folders}
    content = _encoded({"v": 1, "environment": name, "at": utc(store.clock()), "folders": folders})
    branch.push(f"vault: backup of {name}", {f"backup/{name}.age": store.age.lock(content, store.recovery_key())}, {})


def _changed_and_stored(store: Store) -> dict[str, str]:
    stored: dict[str, Mapping[str, str] | None] = {}
    kept = {}
    for place, moment in store.changed.items():
        folder, _, name = place.partition("/")
        if folder not in stored:
            try:
                stored[folder] = store.read(folder)
            except VaultError:
                stored[folder] = None
        values = stored[folder]
        if values is None or name in values:
            kept[place] = moment
    return kept


def report(store: Store, branch: Branch, finished: bool, read_files: Mapping[str, str]) -> None:
    name = store.environment.name
    status = {"v": 1, "at": utc(store.clock()), "finished": finished, "changed": _changed_and_stored(store)}
    branch.push(f"vault: rotation of {name}", {f"status/{name}.json": json.dumps(status, indent=1, sort_keys=True).encode() + b"\n"}, read_files)


def described(error: Exception) -> str:
    if isinstance(error, VaultError):
        return str(error)
    last = traceback.extract_tb(error.__traceback__)[-1]
    return f"{type(error).__name__} at {Path(last.filename).name}:{last.lineno} (its message is left out: it could hold a value)"


def rotate(store: Store, branch: Branch, app: Callable[[Store], None], create: str = "") -> Outcome:
    if create not in ("", "yes"):
        raise VaultError(f"CREATE is {create[:50]!a}: give CREATE=yes to create the environment, or leave it out")
    outcome = Outcome(store.create() if create else store.open())

    def went_well(what: str, step: Callable[[], None]) -> bool:
        try:
            step()
        except Exception as error:
            outcome.failures.append(f"{what} failed: {described(error)}")
            outcome.applied_late |= isinstance(error, AppliedLate)
            return False
        return True

    took_in = went_well("taking in the sealed values", lambda: take_in(store, branch, outcome))
    outcome.finished = took_in and went_well("the app's command", lambda: app(store))
    settled = went_well("settling", store.settle)
    went_well("the backup", lambda: back_up(store, branch))
    reported = went_well("the report", lambda: report(store, branch, outcome.finished, outcome.read_files))
    if took_in and settled and reported:
        went_well("closing the run", store.close)
    outcome.changed = list(store.written)
    outcome.unconfirmed = store.unconfirmed
    if outcome.failures:
        raise RunFailed(outcome)
    return outcome
