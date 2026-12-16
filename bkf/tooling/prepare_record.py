from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import subprocess
from pathlib import Path

import bkf_common
import bkf_store
from unit_errors import RunError


FOLDER = "prepare-inputs"
MISSING = "missing"


@dataclasses.dataclass(frozen=True)
class Record:
    files: dict[str, str]
    finished: bool


def _git(tree: str, *arguments: str) -> subprocess.CompletedProcess[bytes] | None:
    try:
        return subprocess.run(["git", "-C", tree, *arguments], capture_output=True, check=False)
    except OSError:
        return None


def top(tree: str | os.PathLike[str]) -> str:
    folder = os.path.realpath(os.fspath(tree))
    result = _git(folder, "rev-parse", "--show-toplevel")
    if result is None or result.returncode != 0 or not result.stdout.strip():
        return folder
    return os.path.realpath(result.stdout.decode("utf-8", "surrogateescape").strip())


def record_path(tree: str | os.PathLike[str]) -> Path:
    root = top(tree)
    digest = hashlib.sha256(root.encode("utf-8", "surrogateescape")).hexdigest()
    return bkf_store.store_dir() / FOLDER / bkf_store.repo_key(bkf_store.repo_identity(root)) / f"{digest}.json"


def folder_of(tree: str | os.PathLike[str]) -> Path:
    return record_path(tree).with_suffix("")


def _digest(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return MISSING


def fingerprint(tree: str | os.PathLike[str], inputs: list[str]) -> dict[str, str]:
    root = top(tree)
    found: dict[str, str] = {}
    for pattern in inputs:
        result = _git(root, "ls-files", "-z", "--", pattern)
        if result is None or result.returncode != 0:
            raise RunError(f"cannot list the files of worktree.inputs in {root}: {pattern}")
        names = [name for name in result.stdout.decode("utf-8", "surrogateescape").split("\0") if name]
        if not names:
            raise RunError(
                f"{bkf_common.DECLARATION_NAME}: worktree.inputs names {pattern}, which holds no file: fix the path, "
                "or remove it if the preparation no longer reads it"
            )
        for name in names:
            found[name] = _digest(Path(root) / name)
    return found


def read(tree: str | os.PathLike[str]) -> Record | None:
    path = record_path(tree)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError):
        return Record({}, False)
    try:
        data = json.loads(text)
        files, finished = data["files"], data["finished"]
        if isinstance(files, dict) and isinstance(finished, bool) and all(
            isinstance(key, str) and isinstance(value, str) for key, value in files.items()
        ):
            return Record(files, finished)
    except (ValueError, KeyError, TypeError):
        pass
    return Record({}, False)


def write(tree: str | os.PathLike[str], files: dict[str, str], finished: bool) -> None:
    path = record_path(tree)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps({"tree": top(tree), "files": files, "finished": finished}, indent=2, sort_keys=True)
    bkf_store.write_atomic(path, text + "\n")


def remove(tree: str | os.PathLike[str]) -> None:
    record_path(tree).unlink(missing_ok=True)


def reason(tree: str | os.PathLike[str], inputs: list[str]) -> str | None:
    record = read(tree)
    if record is None:
        return None
    current = fingerprint(tree, inputs)
    parts = [] if record.finished else ["the last preparation did not finish"]
    added = sorted(name for name in current if name not in record.files)
    removed = sorted(name for name in record.files if name not in current)
    changed = sorted(name for name in current if name in record.files and current[name] != record.files[name])
    moved = [f"{word} {name}" for word, names in (("changed", changed), ("added", added), ("removed", removed))
             for name in names]
    if moved:
        parts.append("the inputs differ from the last preparation: " + ", ".join(moved))
    return "; ".join(parts) or None
