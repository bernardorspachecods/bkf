from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os
import shutil
import tempfile
import time
from fcntl import LOCK_EX, LOCK_NB, LOCK_SH, flock
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

import bkf_store

PASSED = "passed"
PROOF_LIFETIME_SECONDS = 24 * 60 * 60
KEPT_RUNS = 20
RUN_LIFETIME_SECONDS = 24 * 60 * 60
KEPT_HISTORY = 50_000
FAILURE_LIFETIME_SECONDS = 7 * 24 * 60 * 60
INTERMITTENT_DAYS = 30
INTERMITTENT_LIFETIME_SECONDS = INTERMITTENT_DAYS * 24 * 60 * 60
KEPT_LOG_BYTES = 200_000


def age_of(moment: float, lifetime: float = PROOF_LIFETIME_SECONDS) -> float | None:
    age = time.time() - moment
    return age if 0 <= age < lifetime else None


def _age(path: Path, lifetime: float = PROOF_LIFETIME_SECONDS) -> float | None:
    try:
        return age_of(path.stat().st_mtime, lifetime)
    except OSError:
        return None


def _drop_expired(folder: Path, lifetime: float = PROOF_LIFETIME_SECONDS) -> None:
    for path in folder.iterdir():
        if _age(path, lifetime) is None:
            path.unlink(missing_ok=True)


def _keep_tail(source: Path, target: Path) -> None:
    try:
        with open(source, "rb") as log:
            log.seek(max(0, log.seek(0, os.SEEK_END) - KEPT_LOG_BYTES))
            target.write_bytes(log.read())
    except FileNotFoundError:
        target.write_bytes(b"")


@dataclasses.dataclass(frozen=True)
class Red:
    machine: str
    status: str
    log: Path
    age: float


@dataclasses.dataclass(frozen=True)
class Intermittent:
    status: str
    machine: str
    at: float
    log: Path
    times: int
    other_branches: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class Start:
    identity: str
    tree: str
    at: float
    proof: str


@dataclasses.dataclass(frozen=True)
class HeldLock:
    handles: tuple[int, ...] = ()
    place: int | None = None


class Store:
    def __init__(self, repo: str, environ: Mapping[str, str] = os.environ, shared: bool = True) -> None:
        base = bkf_store.store_dir(environ) / "check"
        digest = hashlib.sha256(repo.encode()).hexdigest()[:12]
        self.shared = shared
        self.name = Path(repo).name
        self.core_count = os.cpu_count() or 1
        self.slots = base / "slots" / "weighted"
        self.locks = base / "locks"
        self.home = base / f"{Path(repo).name}-{digest}"
        self.proofs = self.home / "proofs"
        self.reds = self.home / "reds"
        self.starts = self.home / "starts"
        self.lasts = self.home / "lasts"
        self.runs = self.home / "runs"
        self.failures = self.home / "failures"
        self.intermittent = self.home / "intermittent"
        self.history = self.home / "history.jsonl"

    def proof_age(self, key: str) -> float | None:
        return _age(self.proofs / key)

    def proof_machine(self, key: str) -> str:
        return (self.proofs / key).read_text(encoding="utf-8")

    def prove(self, key: str, machine: str, at: float | None = None) -> None:
        self.proofs.mkdir(parents=True, exist_ok=True)
        bkf_store.write_atomic(self.proofs / key, machine, modified=at)
        _drop_expired(self.proofs)

    def forget(self, key: str) -> None:
        (self.proofs / key).unlink(missing_ok=True)

    def _start_path(self, root: Path, step: str) -> Path:
        return self.starts / hashlib.sha256(f"{root}\0{step}".encode()).hexdigest()

    def start(self, root: Path, step: str) -> Start | None:
        try:
            return Start(**json.loads(self._start_path(root, step).read_text(encoding="utf-8")))
        except FileNotFoundError:
            return None

    def keep_start(self, root: Path, step: str, start: Start) -> None:
        with bkf_store.locked(self.home):
            self._write_start(root, step, start)

    def replace_start(self, root: Path, step: str, read: Start | None, start: Start) -> None:
        with bkf_store.locked(self.home):
            if self.start(root, step) == read:
                self._write_start(root, step, start)

    def _write_start(self, root: Path, step: str, start: Start) -> None:
        self.starts.mkdir(parents=True, exist_ok=True)
        bkf_store.write_atomic(self._start_path(root, step), json.dumps(dataclasses.asdict(start)))
        _drop_expired(self.starts)

    def _last_path(self, root: Path) -> Path:
        return self.lasts / hashlib.sha256(str(root).encode()).hexdigest()

    def _last_record(self, root: Path) -> dict[str, Any]:
        try:
            return json.loads(self._last_path(root).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}

    def last(self, root: Path, step: str) -> str | None:
        return self._last_record(root).get("steps", {}).get(step)

    def keep_last(self, root: Path, step: str, status: str) -> None:
        with bkf_store.locked(self.home):
            steps = {**self._last_record(root).get("steps", {}), step: status}
            self._keep_record(root, {"steps": steps})

    def tested(self, root: Path) -> str | None:
        return self._last_record(root).get("tested")

    def keep_tested(self, root: Path, tree: str) -> None:
        with bkf_store.locked(self.home):
            self._keep_record(root, {"tested": tree})

    def _keep_record(self, root: Path, change: dict[str, Any]) -> None:
        record = {"steps": {}, **self._last_record(root), **change, "root": str(root)}
        self.lasts.mkdir(parents=True, exist_ok=True)
        bkf_store.write_atomic(self._last_path(root), json.dumps(record))
        for path in self.lasts.iterdir():
            with contextlib.suppress(OSError, ValueError, KeyError):
                if not Path(json.loads(path.read_text(encoding="utf-8"))["root"]).is_dir():
                    path.unlink()

    def forget_start(self, root: Path, step: str) -> None:
        with bkf_store.locked(self.home):
            self._start_path(root, step).unlink(missing_ok=True)

    def red(self, key: str) -> Red | None:
        age = _age(self.reds / key)
        if age is None:
            return None
        kept = json.loads((self.reds / key).read_text(encoding="utf-8"))
        return Red(kept["machine"], kept["status"], Path(kept["log"]), age)

    def remember_red(self, key: str, machine: str, status: str, log: Path) -> None:
        self.reds.mkdir(parents=True, exist_ok=True)
        bkf_store.write_atomic(self.reds / key, json.dumps({"machine": machine, "status": status, "log": str(log)}))
        _drop_expired(self.reds)

    def forget_red(self, key: str) -> None:
        (self.reds / key).unlink(missing_ok=True)

    def keep_failure(self, step: str, keys: Iterable[str], subset: str | None, machine: str, status: str,
                     branch: str | None, log: Path) -> None:
        with bkf_store.locked(self.home):
            self.failures.mkdir(parents=True, exist_ok=True)
            _drop_expired(self.failures, FAILURE_LIFETIME_SECONDS)
            name = f"{time.time_ns()}-{os.getpid()}"
            _keep_tail(log, self.failures / f"{name}.log")
            red = {"step": step, "left": sorted(keys), "subset": subset, "machine": machine, "status": status,
                   "branch": branch, "at": time.time(), "log": f"{name}.log"}
            bkf_store.write_atomic(self.failures / f"{name}.json", json.dumps(red))

    def close_failures(self, step: str, keys: Iterable[str], subset: str | None, machine: str,
                       branch: str | None) -> Intermittent | None:
        if not self.failures.is_dir():
            return None
        passed = set(keys)
        with bkf_store.locked(self.home):
            _drop_expired(self.failures, FAILURE_LIFETIME_SECONDS)
            closed = []
            for path in sorted(self.failures.glob("*.json")):
                red = json.loads(path.read_text(encoding="utf-8"))
                left = set(red["left"]) - passed
                if red["step"] != step or subset not in (None, red["subset"]) or len(left) == len(red["left"]):
                    continue
                if left:
                    bkf_store.write_atomic(path, json.dumps({**red, "left": sorted(left)}), modified=red["at"])
                else:
                    closed.append((path, red))
            if not closed:
                return None
            self.intermittent.mkdir(parents=True, exist_ok=True)
            _drop_expired(self.intermittent, INTERMITTENT_LIFETIME_SECONDS)
            earlier = [record for record in self._intermittents() if record["step"] == step]
            reds = [{name: red[name] for name in ("at", "machine", "status", "branch", "log")} for _, red in closed]
            for red in reds:
                os.replace(self.failures / red["log"], self.intermittent / red["log"])
                os.utime(self.intermittent / red["log"])
            record = {"step": step, "at": time.time(), "machine": machine, "branch": branch, "reds": reds}
            bkf_store.write_atomic(self.intermittent / closed[-1][0].name, json.dumps(record))
            for path, _ in closed:
                path.unlink()
        branches = {one["branch"] for past in earlier for one in (past, *past["reds"])}
        last = reds[-1]
        return Intermittent(last["status"], last["machine"], last["at"], self.intermittent / last["log"],
                            len(earlier) + 1, tuple(sorted(branches - {branch, None})))

    def _intermittents(self) -> list[dict[str, Any]]:
        return [json.loads(path.read_text(encoding="utf-8")) for path in self.intermittent.glob("*.json")]

    def new_run(self) -> Path:
        self.runs.mkdir(parents=True, exist_ok=True)
        run = Path(tempfile.mkdtemp(prefix=time.strftime("%Y%m%d-%H%M%S-"), dir=self.runs))
        for old in sorted(path for path in self.runs.iterdir() if path.is_dir())[:-KEPT_RUNS]:
            with contextlib.suppress(OSError):
                if time.time() - old.stat().st_mtime > RUN_LIFETIME_SECONDS:
                    shutil.rmtree(old, ignore_errors=True)
        return run

    def record(self, entry: dict[str, Any]) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        with bkf_store.locked(self.home):
            lines = [*self._history_lines(), json.dumps(entry, ensure_ascii=False)]
            bkf_store.write_atomic(self.history, "\n".join(lines[-KEPT_HISTORY:]) + "\n")

    def _history_lines(self) -> list[str]:
        try:
            return self.history.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []

    def past(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self._history_lines()]

    def take_cores(self, low: int, high: int) -> list[int] | None:
        low = min(low, self.core_count)
        high = min(high, self.core_count)
        if not self.shared:
            high = low
        self.slots.mkdir(parents=True, exist_ok=True)
        mutex = os.open(self.slots / "mutex", os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
        taken: list[int] = []
        try:
            flock(mutex, LOCK_EX)
            for number in range(self.core_count):
                if len(taken) == high:
                    break
                handle = os.open(self.slots / str(number), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
                try:
                    flock(handle, LOCK_EX | LOCK_NB)
                    taken.append(handle)
                except BlockingIOError:
                    os.close(handle)
            if len(taken) < low:
                self.free_slots(taken)
                return None
            return taken
        except BaseException:
            self.free_slots(taken)
            raise
        finally:
            os.close(mutex)

    def take_lock(self, root: Path, name: str, places: int | None = None) -> HeldLock | None:
        self.locks.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha256(f"{root}\0{name}".encode()).hexdigest()
        lock = self._try_flock(self.locks / key, LOCK_EX if places is None else LOCK_SH)
        if lock is None:
            return None
        if places is None:
            return HeldLock((lock,))
        for place in range(1, places + 1):
            own = self._try_flock(self.locks / f"{key}-{place}", LOCK_EX)
            if own is not None:
                return HeldLock((lock, own), place)
        self.free_slot(lock)
        return None

    @staticmethod
    def _try_flock(path: Path, how: int) -> int | None:
        handle = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
        try:
            flock(handle, how | LOCK_NB)
            return handle
        except BlockingIOError:
            os.close(handle)
            return None

    @staticmethod
    def free_slot(handle: int) -> None:
        with contextlib.suppress(OSError):
            os.close(handle)

    def free_slots(self, handles: Iterable[int]) -> None:
        for handle in handles:
            self.free_slot(handle)


def last_results(root: Path) -> Callable[[str], str | None]:
    def last(name: str) -> str | None:
        return Store(bkf_store.repo_identity(root)).last(root, name)
    return last
