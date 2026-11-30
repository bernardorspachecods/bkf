"""Prepare a task's worktree with what its repository declares, through the harness.

The repository declares its setup in `.plan-run.json` at HEAD, and the harness runs the declared `prepare` commands in
the worktree. A preparation that did not pass leaves a notice in the task's folder for the agent that works there.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import task_store
from task_store import Task, TaskError


HARNESS_DIR = Path(__file__).resolve().parents[2] / "agent-skills" / "harness"
TIMEOUT_VARIABLE = "BKF_PREPARE_TIMEOUT"
TIMEOUT_DEFAULT = 300.0
ATTEMPTS = 3
RETRY_WAITS = (5, 15)  # seconds before attempt 2 and before attempt 3
PAUSE_STEP = 0.05  # a Ctrl-C ends a wait within this many seconds
INTERRUPTED = 130
NOTICE_FILE = "prepare-notice.md"
STDERR_FILE = "stderr.log"
NOT_DECLARED = 3
PENDING_WHAT = "the preparation did not finish"
INTERRUPTED_WHAT = "interrupted with Ctrl-C"
NOTICE_FIRST_LINE = "[bkf launch] Automatic notice, not written by the user."
NOTICE_BEFORE = (
    'Before the user\'s request: read the log, fix the cause and run "bkf task prepare {id}" again until it passes. '
    "Do not change versioned files (for example a lockfile) to make it pass without telling the user. "
    "If you cannot make it pass, say so to the user before going on."
)
NOTICE_SKIPPED = 'The user skipped the preparation. Run "bkf task prepare {id}" only if the work needs it.'
NOTICE_MCP = (
    "An MCP server that failed when this session started does not reconnect by itself: after it passes, ask the user "
    "to use /mcp and Reconnect (in Codex, to restart the session)."
)


# Set by the Ctrl-C handler. A Ctrl-C is recorded and never raised, so that the harness, a wait and a notice write each
# finish first; a second Ctrl-C changes nothing.
_interrupted = False


class PrepareError(TaskError):
    """A refused preparation: printed after 'bkf task: ' by the command."""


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
    error: str          # the error text, when no command failed
    stderr: str         # what the harness wrote to standard error, printed when it ends
    log: Path | None    # the gate.md of the attempt, when the harness wrote one


def notice_path(store: Path | str, task_id: str) -> Path:
    return (Path(store) / task_id / NOTICE_FILE).absolute()


def declared(repo: str) -> bool:
    """Whether the repository declares a preparation.

    Only a clear answer of none is false, so that a failure shows up as an error instead of as nothing declared.
    Nothing is written to this process's streams: bkf launch --json parses its output.
    """
    # Git answers first: a repository with no declaration at HEAD does not need the harness started.
    listed = _git(repo, "ls-tree", "HEAD", "--", ".plan-run.json")
    if listed is not None and listed.returncode == 0 and not listed.stdout.strip():
        return False
    status, _error = _harness(["launch-declared", "--repo", repo], None, stdout=subprocess.DEVNULL)
    return status != NOT_DECLARED


def run_attempt(folder: Path, repo: str, tree: str, timeout: float) -> Attempt:
    """Run the repository's declared preparation once, with the harness output in folder, and report what happened."""
    folder.mkdir(parents=True, exist_ok=True)
    stderr = folder / STDERR_FILE
    status, error = _harness(["launch-declared", "--repo", repo], stderr)
    if status == NOT_DECLARED:
        return Attempt(declared=False, passed=False, failed=[], error="", stderr=_read(stderr), log=None)
    failed: list[FailedCommand] = []
    # A Ctrl-C that came while the declaration was read starts no command.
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


def prepare_task(store: Path | str, task_id: str) -> int:
    """Prepare the task's worktree with what its repository declares, and return the command's exit status."""
    global _interrupted
    store = Path(store).absolute()
    _interrupted = False
    previous = signal.signal(signal.SIGINT, _on_interrupt)
    try:
        return _prepare(store, task_id)
    finally:
        signal.signal(signal.SIGINT, previous if previous is not None else signal.SIG_DFL)


def _prepare(store: Path, task_id: str) -> int:
    task = task_store.read(store, task_id)
    tree = _worktree_path(task)
    timeout = _timeout()
    # Whatever an earlier run left is replaced, so the log and the notice describe this run only.
    folder = store / task.id / "prepare"
    if folder.exists():
        shutil.rmtree(folder)
    repo = os.path.abspath(task.repo)
    attempts = 0
    log = None
    while True:
        if _interrupted:
            return _stopped(store, task.id, attempts, log)
        attempts += 1
        attempt = run_attempt(folder / f"attempt-{attempts}", repo, tree, timeout)
        if attempt.log is not None:
            log = attempt.log
        retry = attempts < ATTEMPTS and _retryable(attempt) and not _interrupted
        # Only the attempt that decides the outcome is shown: an interrupted harness prints its stop, which is not.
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
            return _stopped(store, task.id, attempts, log)
        if not retry:
            break
        seconds = RETRY_WAITS[attempts - 1]
        print(f"attempt {attempts + 1} of {ATTEMPTS} in {seconds} seconds", flush=True)
        _pause(seconds)
        if _interrupted:
            return _stopped(store, task.id, attempts, log)
    _write_notice(store, task.id, _notice_text(task.id, _what_happened(attempt, timeout), log, attempts=attempts))
    print(f"preparation failed: the notice is {notice_path(store, task.id)}", file=sys.stderr)
    return 1


def _stopped(store: Path, task_id: str, attempts: int, log: Path | None) -> int:
    text = _notice_text(task_id, INTERRUPTED_WHAT, log, attempts=attempts, skipped=True)
    _write_notice(store, task_id, text)
    print(f"preparation interrupted: the notice is {notice_path(store, task_id)}", file=sys.stderr)
    return INTERRUPTED


def _on_interrupt(signum: int, frame: object) -> None:
    global _interrupted
    _interrupted = True


def _pause(seconds: float) -> None:
    """Wait the seconds, or until Ctrl-C, in steps short enough that a Ctrl-C ends the wait at once."""
    deadline = time.monotonic() + seconds
    while not _interrupted and time.monotonic() < deadline:
        time.sleep(max(0.0, min(PAUSE_STEP, deadline - time.monotonic())))


def _retryable(attempt: Attempt) -> bool:
    """A failed attempt is run again, unless a command timed out or no gate.json says which command failed."""
    return bool(attempt.failed) and not any(item.timed_out for item in attempt.failed)


def write_pending_notice(store: Path | str, task: Task) -> None:
    """Write the notice that a preparation did not finish, so that one killed midway is not silent.

    It names no log: a gate.md in the folder is from an earlier run, and a killed run writes none of its own.
    """
    store = Path(store).absolute()
    _write_notice(store, task.id, _notice_text(task.id, PENDING_WHAT, None))


def _worktree_path(task: Task) -> str:
    path = (task.worktree or {}).get("path")
    if not path:
        raise PrepareError(f'task {task.id} has no worktree; run "bkf task worktree {task.id}" first')
    if not os.path.isdir(path):
        raise PrepareError(f"the worktree of task {task.id} is missing: {path}")
    return os.path.abspath(path)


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
    """Run the harness with the arguments and wait for it.

    Returns its exit status (None when it did not start) and the error text.
    """
    # Popen and wait, not subprocess.run: run kills the harness on Ctrl-C and orphans the command it runs.
    if not HARNESS_DIR.is_dir():
        return None, f"the harness folder is missing: {HARNESS_DIR}"
    try:
        with open(stderr, "wb") if stderr is not None else contextlib.nullcontext(subprocess.DEVNULL) as handle:
            # The harness runs its own folder as cwd, so a repository's json.py or harness/ folder is never imported.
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
    # The notice is one line, so a command with line breaks is shown joined; the command that runs is unchanged.
    return "; ".join(
        f'"{" ".join(item.command.split())}" timed out after {timeout:g} seconds' if item.timed_out
        else f'"{" ".join(item.command.split())}" exited with {item.exit_code}'
        for item in attempt.failed
    )


def _notice_text(
    task_id: str, what: str, log: Path | None, attempts: int | None = None, skipped: bool = False,
) -> str:
    lines = [NOTICE_FIRST_LINE, "", f"What happened: {what.rstrip('.')}."]
    if attempts is not None:
        lines.append(f"Attempts: {attempts} of {ATTEMPTS}.")
    if log is not None:
        lines.append(f"Log: {log}")
    before = NOTICE_SKIPPED if skipped else NOTICE_BEFORE
    lines += ["", before.format(id=task_id), "", NOTICE_MCP]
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
