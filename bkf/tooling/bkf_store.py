from __future__ import annotations

import contextlib
import hashlib
import os
import re
import subprocess
import tempfile
from contextlib import contextmanager
from fcntl import LOCK_EX, LOCK_UN, flock
from pathlib import Path
from typing import Any, Iterator


STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class StoreError(Exception):
    pass


def store_dir(environ: Any = os.environ) -> Path:
    explicit = environ.get("BKF_STATE_DIR")
    if explicit:
        return Path(explicit)
    state_home = environ.get("XDG_STATE_HOME")
    if state_home:
        return Path(state_home) / "bkf"
    home = Path(environ["HOME"]) if environ.get("HOME") else Path.home()
    return home / ".local" / "state" / "bkf"


def repo_identity(path: str | os.PathLike[str]) -> str:
    return git_repo(path) or str(Path(path).resolve())


def git_repo(path: str | os.PathLike[str]) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True, text=True, check=False,
        )
    except (OSError, ValueError):
        return None
    if result.returncode != 0 or not result.stdout.strip():
        return None
    return str(Path(result.stdout.strip()).resolve().parent)


def checkout_root(path: str | os.PathLike[str]) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, check=False,
        )
    except (OSError, ValueError):
        return None
    if result.returncode != 0 or not result.stdout.strip():
        return None
    return str(Path(result.stdout.strip()).resolve())


def is_main_checkout(path: str | os.PathLike[str]) -> bool:
    main = git_repo(path)
    return main is not None and main == checkout_root(path)


def checkout_layout(path: str | os.PathLike[str]) -> tuple[str, str] | None:
    start = Path(path).resolve()
    for folder in (start, *start.parents):
        entry = folder / ".git"
        try:
            if entry.is_dir():
                return str(folder), str(entry.resolve().parent)
            if entry.is_file():
                text = entry.read_text(encoding="utf-8").strip()
                if not text.startswith("gitdir:"):
                    return None
                git_dir = (folder / text[len("gitdir:"):].strip()).resolve()
                pointer = git_dir / "commondir"
                common = (git_dir / pointer.read_text(encoding="utf-8").strip()).resolve() if pointer.is_file() \
                    else git_dir
                return str(folder), str(common.parent)
        except (OSError, ValueError):
            return None
    return None


def write_atomic(path: Path, text: str, modified: float | None = None) -> None:
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if modified is not None:
            os.utime(temporary, (modified, modified))
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


_HELD: set[str] = set()


@contextmanager
def locked(store: Path) -> Iterator[None]:
    store = Path(store)
    key = str(store.resolve())
    if key in _HELD:
        yield
        return
    store.mkdir(parents=True, exist_ok=True)
    fd = os.open(store / ".lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        flock(fd, LOCK_EX)
        _HELD.add(key)
        try:
            yield
        finally:
            _HELD.discard(key)
            flock(fd, LOCK_UN)
    finally:
        os.close(fd)


def repo_key(repo: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", repo).strip("-")[:100] or "repo"
    return f"{slug}-{hashlib.sha256(repo.encode('utf-8')).hexdigest()[:8]}"
