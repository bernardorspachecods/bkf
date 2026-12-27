from __future__ import annotations

import json
import os
import plistlib
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import bkf_common
import bkf_store
import merge_git


COMMAND_SECONDS = 900
KEEP_SECONDS = 30 * 24 * 60 * 60
SAVED = "closed"


class TeardownError(merge_git.GitError):
    pass


def close_commands(worktree: str | Path) -> list[str]:
    file = Path(worktree) / bkf_common.DECLARATION_NAME
    try:
        content = json.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as error:
        raise TeardownError(f"cannot read {file}: {error}") from None
    try:
        section = bkf_common.section(content, "worktree") if isinstance(content, dict) else None
    except ValueError as error:
        raise TeardownError(f"{file}: {error}") from None
    commands = section.get("close", []) if isinstance(section, dict) else []
    if not (isinstance(commands, list) and all(isinstance(item, str) and item.strip() for item in commands)):
        raise TeardownError(f"{file}: worktree.close must be a list of commands")
    return commands


def _run_close_commands(worktree: Path, say: Callable[[str], None]) -> None:
    for command in close_commands(worktree):
        try:
            result = subprocess.run(
                ["bash", "-c", command], cwd=worktree, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                timeout=COMMAND_SECONDS, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise TeardownError(f"worktree.close did not finish in {worktree}: {command}: {error}") from None
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()[-1500:]
            raise TeardownError(f"worktree.close failed in {worktree}: {command}\n{detail}\n"
                                "The worktree is still there: correct the cause and close again.")
        say(f"Ran {command}")


def _ignored_env_files(worktree: Path) -> list[Path]:
    result = subprocess.run(
        ["git", "-C", str(worktree), "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        raise TeardownError(f"cannot list the ignored files of {worktree}: {result.stderr.strip()}")
    return [Path(name) for name in result.stdout.split("\0")
            if name and not name.endswith("/") and Path(name).name.startswith(".env")]


def _same(left: Path, right: Path) -> bool:
    try:
        return left.read_bytes() == right.read_bytes()
    except OSError:
        return False


def _save_env_files(main: Path, worktree: Path, say: Callable[[str], None]) -> None:
    root = bkf_store.store_dir() / SAVED
    now = time.time()
    if root.is_dir():
        for old in root.iterdir():
            if now - old.stat().st_mtime > KEEP_SECONDS:
                shutil.rmtree(old)
    different = [name for name in _ignored_env_files(worktree) if not _same(worktree / name, main / name)]
    if not different:
        return
    folder = root / f"{worktree.name}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(now))}-{os.getpid()}"
    folder.mkdir(parents=True, mode=0o700)
    for name in different:
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.copyfile(worktree / name, target)
        target.chmod(0o600)
    say(f"Kept for 30 days in {folder}: {', '.join(map(str, different))} (not the same as in the main checkout)")


def _xcode_builds(worktree: Path) -> list[Path]:
    root = Path.home() / "Library" / "Developer" / "Xcode" / "DerivedData"
    found = []
    for info in sorted(root.glob("*/info.plist")):
        try:
            with info.open("rb") as stream:
                workspace = plistlib.load(stream).get("WorkspacePath")
        except (OSError, ValueError, plistlib.InvalidFileException, AttributeError):
            continue
        if isinstance(workspace, str) and Path(os.path.realpath(workspace)).is_relative_to(worktree):
            found.append(info.parent)
    return found


def _scratch(worktree: Path) -> list[Path]:
    name = re.sub(r"[^A-Za-z0-9]", "-", str(worktree))
    return sorted(Path(f"/private/tmp/claude-{os.getuid()}", name).glob("*/scratchpad"))


def clean(main: str | Path, worktree: str | Path, say: Callable[[str], None] = print) -> None:
    main, worktree = Path(main).resolve(), Path(worktree).resolve()
    if worktree == main:
        raise TeardownError(f"{main} is the main checkout: it is never closed")
    if not worktree.is_dir():
        return
    _save_env_files(main, worktree, say)
    _run_close_commands(worktree, say)
    builds = _xcode_builds(worktree)
    for folder in [*builds, *_scratch(worktree)]:
        shutil.rmtree(folder)
    if builds:
        say(f"Deleted {len(builds)} Xcode build(s) of {worktree}")


def remove(main: str | Path, worktree: str | Path, *, force: bool = False,
           say: Callable[[str], None] = print) -> None:
    if not force and not merge_git.is_clean(worktree):
        raise TeardownError(f"uncommitted changes in {worktree}")
    clean(main, worktree, say)
    merge_git.remove_worktree(main, worktree, force=force)
    say(f"Removed the worktree {worktree}.")
