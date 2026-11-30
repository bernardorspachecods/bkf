"""The tmux window that owns a task: a window option names the task, and every command finds it from there.

A window carries `@bkf_task` (the task id) and, until its first prompt names the task, `@bkf_default_title`. The
option survives /clear, exit and resume in the same window; a new window has none. Every tmux call here targets
the pane id from TMUX_PANE, and none is made without a pane that matches `%<number>`: without a target, tmux
answers for an arbitrary window.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple

import task_store
import task_tmux
from task_store import TaskError
from task_tmux import Result, Runner


PANE_ENV = "TMUX_PANE"
TASK_OPTION = "@bkf_task"
DEFAULT_TITLE_OPTION = "@bkf_default_title"
PANE = re.compile(r"%[0-9]+")
NOT_IN_WINDOW = "not in a tmux window"
NO_TASK = "this window has no task"


class WindowError(TaskError):
    """The window cannot say which task it holds, or a tmux call on it failed."""


class Where(NamedTuple):
    session: str
    window_id: str
    window_name: str


def pane_of(environ: Mapping[str, str]) -> str | None:
    """The pane id of this process, or None when it runs outside a tmux pane."""
    value = environ.get(PANE_ENV, "")
    return value if PANE.fullmatch(value) else None


def _pane(environ: Mapping[str, str]) -> str:
    pane = pane_of(environ)
    if pane is None:
        raise WindowError(NOT_IN_WINDOW)
    return pane


def _run(environ: Mapping[str, str], runner: Runner | None, step: str, args: list[str]) -> Result:
    result = (runner or task_tmux.default_runner)(task_tmux.tmux_argv(environ, args), None)
    if result.returncode != 0:
        detail = " ".join(result.stderr.split()) or "no error text"
        raise WindowError(f"tmux {step} failed: {detail}")
    return result


def read_task(pane: str, environ: Mapping[str, str], runner: Runner | None = None) -> str | None:
    """The task id a window holds, or None when it holds none (or the option is not a task id)."""
    value = _run(environ, runner, "show-options", ["show-options", "-wqv", "-t", pane, TASK_OPTION]).stdout.strip()
    return value if task_store.is_valid_id(value) else None


def current_task(environ: Mapping[str, str], runner: Runner | None = None) -> str | None:
    """The task of the window this process runs in; None outside a pane, without calling tmux."""
    pane = pane_of(environ)
    if pane is None:
        return None
    return read_task(pane, environ, runner)


def require_task(given: str | None, environ: Mapping[str, str], runner: Runner | None = None) -> str:
    """The task a command acts on: the id it was given, else the task of its window, else a refusal."""
    if given:
        return given
    task = current_task(environ, runner)
    if task is None:
        raise WindowError(NO_TASK)
    return task


def tag_command(task_id: str, environ: Mapping[str, str]) -> str:
    """The shell command that tags the window it runs in with task_id, to run before the agent starts.

    The window's own shell sets the option on its own pane, so the agent sees the tag from its first moment.
    """
    if not task_store.is_valid_id(task_id):
        raise WindowError(f"not a valid task id: {task_id!r}")
    socket = environ.get("BKF_TMUX_SOCKET")
    parts = ["tmux"] + (["-L", shlex.quote(socket)] if socket else [])
    parts += ["set-option", "-w", "-t", '"$TMUX_PANE"', TASK_OPTION, task_id]
    return " ".join(parts)


def live_task(store: Path, environ: Mapping[str, str], runner: Runner | None = None) -> str | None:
    """The window's task when it exists in the store; None when the window has none, it is gone, or tmux cannot say."""
    try:
        task = current_task(environ, runner)
    except TaskError:
        return None
    if task is None:
        return None
    try:
        task_store.read(store, task)
    except TaskError:
        return None
    return task


def set_task(pane: str, task_id: str, environ: Mapping[str, str], runner: Runner | None = None) -> None:
    """Tag a window with its task id."""
    if not task_store.is_valid_id(task_id):
        raise WindowError(f"not a valid task id: {task_id!r}")
    _run(environ, runner, "set-option", ["set-option", "-w", "-t", pane, TASK_OPTION, task_id])


def read_default_title(environ: Mapping[str, str], runner: Runner | None = None) -> str | None:
    """The default title the window's task still carries, or None once its first prompt named it."""
    pane = pane_of(environ)
    if pane is None:
        return None
    value = _run(environ, runner, "show-options",
                 ["show-options", "-wqv", "-t", pane, DEFAULT_TITLE_OPTION]).stdout.rstrip("\n")
    return value or None


def set_default_title(pane: str, title: str, environ: Mapping[str, str], runner: Runner | None = None) -> None:
    _run(environ, runner, "set-option", ["set-option", "-w", "-t", pane, DEFAULT_TITLE_OPTION, title])


def clear_default_title(environ: Mapping[str, str], runner: Runner | None = None) -> None:
    _run(environ, runner, "set-option", ["set-option", "-w", "-t", _pane(environ), "-u", DEFAULT_TITLE_OPTION])


def where(environ: Mapping[str, str], runner: Runner | None = None) -> Where:
    """The session, window id and window name of this process's pane."""
    pane = _pane(environ)
    text = _run(environ, runner, "display-message", [
        "display-message", "-p", "-t", pane, "#{session_name}\t#{window_id}\t#{window_name}",
    ]).stdout.rstrip("\n")
    parts = text.split("\t")
    if len(parts) != 3 or not task_tmux.WINDOW_ID.fullmatch(parts[1]):
        raise WindowError(f"tmux did not name the window of pane {pane}")
    return Where(*parts)
