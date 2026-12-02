from __future__ import annotations

import contextlib
import json
import math
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import bkf_common
import task_store
from task_store import Task, TaskError


HARNESS_DIR = Path(__file__).resolve().parents[2] / "agent-skills" / "harness"
TIMEOUT_VARIABLE = "BKF_PREPARE_TIMEOUT"
TIMEOUT_DEFAULT = 300.0
ATTEMPTS = 3
RETRY_WAITS = (5, 15)
PAUSE_STEP = 0.05
INTERRUPTED = 130
NOTICE_FILE = "prepare-notice.md"
STDERR_FILE = "stderr.log"
NOT_DECLARED = 3
PENDING_WHAT = "the preparation did not finish"
INTERRUPTED_WHAT = "interrupted with Ctrl-C"
NOTICE_FIRST_LINE = "[bkf launch] Automatic notice, not written by the user."
NOTICE_BEFORE = (
    'Before the user\'s request: read the log, fix the cause and run "{command}" again until it passes. '
    "Do not change versioned files (for example a lockfile) to make it pass without telling the user. "
    "If you cannot make it pass, say so to the user before going on."
)
NOTICE_SKIPPED = 'The user skipped the preparation. Run "{command}" only if the work needs it.'
NOTICE_MCP = (
    "An MCP server that failed when this session started does not reconnect by itself: after it passes, ask the user "
    "to use /mcp and Reconnect (in Codex, to restart the session)."
)


_interrupted = False


class PrepareError(TaskError):
    pass


@dataclass
class FailedCommand:
    command: str
    exit_code: int
    timed_out: bool


@dataclass
class Attempt:
    declared: bool
    passed: bool
    failed: list[FailedCommand]
    error: str
    stderr: str
    log: Path | None


def notice_path(store: Path | str, task_id: str) -> Path:
    return (Path(store) / task_id / NOTICE_FILE).absolute()


def declaring_root(path: str) -> str | None:
    result = _git(path, "rev-parse", "--show-toplevel")
    if result is None or result.returncode != 0 or not result.stdout.strip():
        return None
    return os.path.abspath(result.stdout.strip())


def declared(path: str) -> bool:
    root = declaring_root(path)
    if root is None:
        return False
    listed = _git(root, "ls-tree", "HEAD", "--", *bkf_common.DECLARATION_NAMES)
    if listed is None or listed.returncode != 0 or not listed.stdout.strip():
        return False
    status, _error = _harness(["launch-declared", "--repo", root], None, stdout=subprocess.DEVNULL)
    return status != NOT_DECLARED


def run_attempt(folder: Path, repo: str, tree: str, timeout: float) -> Attempt:
    folder.mkdir(parents=True, exist_ok=True)
    stderr = folder / STDERR_FILE
    status, error = _harness(["launch-declared", "--repo", repo], stderr)
    if status == NOT_DECLARED:
        return Attempt(declared=False, passed=False, failed=[], error="", stderr=_read(stderr), log=None)
    failed: list[FailedCommand] = []
    if status == 0 and not _interrupted:
        status, error = _harness(
            ["prepare", "--launch", "--run", str(folder), "--repo", repo, "--tree", tree, "--timeout", str(timeout)],
            stderr,
        )
        if status == 0:
            return Attempt(declared=True, passed=True, failed=[], error="", stderr=_read(stderr), log=None)
        failed = _failed_commands(folder / "prepare" / "gate.json")
    if failed:
        error = ""
    return Attempt(
        declared=True, passed=False, failed=failed, error=error, stderr=_read(stderr), log=_gate_log(folder),
    )


def prepare_task(store: Path | str, task_id: str, tree: str | None = None) -> int:
    global _interrupted
    store = Path(store).absolute()
    _interrupted = False
    previous = signal.signal(signal.SIGINT, _on_interrupt)
    try:
        return _prepare(store, task_id, tree)
    finally:
        signal.signal(signal.SIGINT, previous if previous is not None else signal.SIG_DFL)


def _prepare(store: Path, task_id: str, tree_arg: str | None) -> int:
    task = task_store.read(store, task_id)
    tree = _tree(task, tree_arg)
    command = _rerun(task, tree if tree_arg is not None else None)
    repo = declaring_root(tree) or tree
    timeout = _timeout()
    folder = store / task.id / "prepare"
    if folder.exists():
        shutil.rmtree(folder)
    attempts = 0
    log = None
    while True:
        if _interrupted:
            return _stopped(store, task.id, command, attempts, log)
        attempts += 1
        attempt = run_attempt(folder / f"attempt-{attempts}", repo, tree, timeout)
        if attempt.log is not None:
            log = attempt.log
        retry = attempts < ATTEMPTS and _retryable(attempt) and not _interrupted
        if attempt.stderr and not (retry or _interrupted):
            sys.stderr.write(attempt.stderr)
        if not attempt.declared:
            _remove_notice(store, task.id)
            print("nothing to prepare")
            return 0
        if attempt.passed:
            _remove_notice(store, task.id)
            return 0
        if _interrupted:
            return _stopped(store, task.id, command, attempts, log)
        if not retry:
            break
        seconds = RETRY_WAITS[attempts - 1]
        print(f"attempt {attempts + 1} of {ATTEMPTS} in {seconds} seconds", flush=True)
        _pause(seconds)
        if _interrupted:
            return _stopped(store, task.id, command, attempts, log)
    text = _notice_text(command, _what_happened(attempt, timeout), log, attempts=attempts)
    _write_notice(store, task.id, text)
    print(f"preparation failed: the notice is {notice_path(store, task.id)}", file=sys.stderr)
    return 1


def _stopped(store: Path, task_id: str, command: str, attempts: int, log: Path | None) -> int:
    text = _notice_text(command, INTERRUPTED_WHAT, log, attempts=attempts, skipped=True)
    _write_notice(store, task_id, text)
    print(f"preparation interrupted: the notice is {notice_path(store, task_id)}", file=sys.stderr)
    return INTERRUPTED


def _on_interrupt(signum: int, frame: object) -> None:
    global _interrupted
    _interrupted = True


def _pause(seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while not _interrupted and time.monotonic() < deadline:
        time.sleep(max(0.0, min(PAUSE_STEP, deadline - time.monotonic())))


def _retryable(attempt: Attempt) -> bool:
    return bool(attempt.failed) and not any(item.timed_out for item in attempt.failed)


def write_pending_notice(store: Path | str, task: Task, tree: str | None = None) -> None:
    store = Path(store).absolute()
    command = _rerun(task, os.path.abspath(tree) if tree is not None else None)
    _write_notice(store, task.id, _notice_text(command, PENDING_WHAT, None))


def _tree(task: Task, tree_arg: str | None) -> str:
    if tree_arg is None:
        return _worktree_path(task)
    tree = os.path.abspath(tree_arg)
    if not os.path.isdir(tree):
        raise PrepareError(f"the directory of task {task.id} is missing: {tree}")
    return tree


def _worktree_path(task: Task) -> str:
    path = (task.worktree or {}).get("path")
    if not path:
        raise PrepareError(f'task {task.id} has no worktree; run "bkf task worktree {task.id}" first')
    if not os.path.isdir(path):
        raise PrepareError(f"the worktree of task {task.id} is missing: {path}")
    return os.path.abspath(path)


def _rerun(task: Task, tree: str | None) -> str:
    command = f"bkf task prepare {task.id}"
    if tree is None:
        return command
    recorded = (task.worktree or {}).get("path")
    if recorded is not None and os.path.abspath(recorded) == tree:
        return command
    return f"{command} --dir {shlex.quote(tree)}"


def _timeout() -> float:
    text = os.environ.get(TIMEOUT_VARIABLE)
    if text is None:
        return TIMEOUT_DEFAULT
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or value <= 0:
        raise PrepareError(f"{TIMEOUT_VARIABLE} must be a finite number above zero, not {text!r}")
    return value


def _harness(arguments: list[str], stderr: Path | None, stdout: int | None = None) -> tuple[int | None, str]:
    if not HARNESS_DIR.is_dir():
        return None, f"the harness folder is missing: {HARNESS_DIR}"
    try:
        with open(stderr, "wb") if stderr is not None else contextlib.nullcontext(subprocess.DEVNULL) as handle:
            process = subprocess.Popen(
                [sys.executable, "-m", "harness", *arguments],
                cwd=HARNESS_DIR, stdin=subprocess.DEVNULL, stdout=stdout, stderr=handle,
            )
            status = process.wait()
    except OSError as error:
        return None, str(error)
    if status == 0:
        return 0, ""
    return status, _last_line(stderr) or f"the harness exited with {status}"


def _git(repo: str, *arguments: str) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(["git", "-C", repo, *arguments], capture_output=True, text=True, check=False)
    except OSError:
        return None


def _failed_commands(path: Path) -> list[FailedCommand]:
    try:
        commands = json.loads(path.read_text(encoding="utf-8"))["commands"]
        return [
            FailedCommand(str(item["command"]), int(item["exit_code"]), bool(item["timed_out"]))
            for item in commands if item["exit_code"] != 0
        ]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _gate_log(attempt: Path) -> Path | None:
    path = attempt / "prepare" / "gate.md"
    return path if path.is_file() else None


def _last_line(path: Path | None) -> str:
    if path is None or not path.is_file():
        return ""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return next((line.strip() for line in reversed(lines) if line.strip()), "")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""


def _what_happened(attempt: Attempt, timeout: float) -> str:
    if not attempt.failed:
        return attempt.error
    return "; ".join(
        f'"{" ".join(item.command.split())}" timed out after {timeout:g} seconds' if item.timed_out
        else f'"{" ".join(item.command.split())}" exited with {item.exit_code}'
        for item in attempt.failed
    )


def _notice_text(
    command: str, what: str, log: Path | None, attempts: int | None = None, skipped: bool = False,
) -> str:
    lines = [NOTICE_FIRST_LINE, "", f"What happened: {what.rstrip('.')}."]
    if attempts is not None:
        lines.append(f"Attempts: {attempts} of {ATTEMPTS}.")
    if log is not None:
        lines.append(f"Log: {log}")
    before = NOTICE_SKIPPED if skipped else NOTICE_BEFORE
    lines += ["", before.format(command=command), "", NOTICE_MCP]
    return "\n".join(lines) + "\n"


def _write_notice(store: Path, task_id: str, text: str) -> None:
    with task_store.locked(store):
        task_store.write_atomic(notice_path(store, task_id), text)
        task_store.bump(store)


def _remove_notice(store: Path, task_id: str) -> None:
    path = notice_path(store, task_id)
    with task_store.locked(store):
        if path.exists():
            path.unlink()
            task_store.bump(store)
