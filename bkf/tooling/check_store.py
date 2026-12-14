from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import tempfile
import time
from fcntl import LOCK_EX, LOCK_NB, flock
from pathlib import Path
from typing import Any, Mapping

import bkf_store

PROOF_LIFETIME_SECONDS = 24 * 60 * 60
KEPT_RUNS = 20
RUN_LIFETIME_SECONDS = 24 * 60 * 60
KEPT_HISTORY = 5000


class Store:
    def __init__(self, repo: str, environ: Mapping[str, str] = os.environ) -> None:
        base = bkf_store.store_dir(environ) / "check"
        digest = hashlib.sha256(repo.encode()).hexdigest()[:12]
        self.slots = base / "slots"
        self.home = base / f"{Path(repo).name}-{digest}"
        self.proofs = self.home / "proofs"
        self.runs = self.home / "runs"
        self.history = self.home / "history.jsonl"

    def proof_age(self, key: str) -> float | None:
        try:
            age = time.time() - (self.proofs / key).stat().st_mtime
        except OSError:
            return None
        return age if 0 <= age < PROOF_LIFETIME_SECONDS else None

    def prove(self, key: str) -> None:
        self.proofs.mkdir(parents=True, exist_ok=True)
        (self.proofs / key).touch()
        for proof in self.proofs.iterdir():
            if self.proof_age(proof.name) is None:
                proof.unlink(missing_ok=True)

    def forget(self, key: str) -> None:
        (self.proofs / key).unlink(missing_ok=True)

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

    def take_slot(self, count: int) -> int | None:
        self.slots.mkdir(parents=True, exist_ok=True)
        for number in range(count):
            handle = os.open(self.slots / str(number), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
            try:
                flock(handle, LOCK_EX | LOCK_NB)
                return handle
            except BlockingIOError:
                os.close(handle)
        return None

    @staticmethod
    def free_slot(handle: int) -> None:
        with contextlib.suppress(OSError):
            os.close(handle)
