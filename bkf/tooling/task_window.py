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
    pass


class Where(NamedTuple):
    session: str
    window_id: str
    window_name: str


def pane_of(environ: Mapping[str, str]) -> str | None:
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
    value = _run(environ, runner, "show-options", ["show-options", "-wqv", "-t", pane, TASK_OPTION]).stdout.strip()
    return value if task_store.is_valid_id(value) else None


def current_task(environ: Mapping[str, str], runner: Runner | None = None) -> str | None:
    pane = pane_of(environ)
    if pane is None:
        return None
    return read_task(pane, environ, runner)


def require_task(given: str | None, environ: Mapping[str, str], runner: Runner | None = None) -> str:
    if given:
        return given
    task = current_task(environ, runner)
    if task is None:
        raise WindowError(NO_TASK)
    return task


def tag_command(task_id: str, environ: Mapping[str, str]) -> str:
    if not task_store.is_valid_id(task_id):
        raise WindowError(f"not a valid task id: {task_id!r}")
    socket = environ.get("BKF_TMUX_SOCKET")
    parts = ["tmux"] + (["-L", shlex.quote(socket)] if socket else [])
    parts += ["set-option", "-w", "-t", '"$TMUX_PANE"', TASK_OPTION, task_id]
    return " ".join(parts)


def live_task(store: Path, environ: Mapping[str, str], runner: Runner | None = None) -> str | None:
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
    if not task_store.is_valid_id(task_id):
        raise WindowError(f"not a valid task id: {task_id!r}")
    _run(environ, runner, "set-option", ["set-option", "-w", "-t", pane, TASK_OPTION, task_id])


def read_default_title(environ: Mapping[str, str], runner: Runner | None = None) -> str | None:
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
    pane = _pane(environ)
    text = _run(environ, runner, "display-message", [
        "display-message", "-p", "-t", pane, "#{session_name}\t#{window_id}\t#{window_name}",
    ]).stdout.rstrip("\n")
    parts = text.split("\t")
    if len(parts) != 3 or not task_tmux.WINDOW_ID.fullmatch(parts[1]):
        raise WindowError(f"tmux did not name the window of pane {pane}")
    return Where(*parts)
