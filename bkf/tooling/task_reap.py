"""End the working tasks whose session is over: its tmux window is gone, or its repository is.

Nothing tells the store when a session closes without landing (a closed window, a crash, a killed tmux
server), so a task stays `working` for ever. The reaper reads reality instead: it moves such a task to `ended`,
which keeps the record and the worktree reference, and leaves `close` (delete after landing) as it is.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import task_store
import task_tmux
from task_store import Task, TaskError


WINDOW_GONE = "ended: its tmux window is gone"
REPO_GONE = "ended: its repository is gone"
IDLE = "ended: no window recorded and no activity for a day"
# A task with no window has no sign of life to read, so it ends once it has been quiet this long.
IDLE_SECONDS = 24 * 60 * 60
# Attention the owner still has to act on; SessionEnd keeps these tasks too.
KEPT_ATTENTION = "merge-failed"


@dataclass(frozen=True)
class Reaped:
    id: str
    reason: str


@dataclass(frozen=True)
class Reap:
    ended: list[Reaped]
    kept: int       # working tasks left as they are
    unknown: bool   # tmux could not be asked, so no window was judged


class _Alive(Exception):
    """Raised inside a store change to leave the task as it is."""


def verdict(task: Task, windows: task_tmux.WindowList | None, repo_exists: bool, now: int) -> str | None:
    """Return the note that ends the task, or None when it stays working.

    A recorded window decides: gone when tmux does not list it, or when the tmux server started after the
    task last changed, because tmux numbers windows again from @0 after a restart and the id may be another's.
    A task with no window ends when its repository is gone, or when it has been quiet for a day.
    """
    if task.status != "working":
        return None
    if task.attention and task.attention.get("reason") == KEPT_ATTENTION:
        return None
    session = task.session or {}
    name, window = session.get("tmux_session"), session.get("tmux_window")
    if name and window:
        if windows is None:
            return None
        if (name, window) not in windows.windows:
            return WINDOW_GONE
        if windows.server_start is not None and _epoch(task.updated) < windows.server_start:
            return WINDOW_GONE
        return None
    if not repo_exists:
        return REPO_GONE
    return IDLE if now - _epoch(task.updated) > IDLE_SECONDS else None


def reap(store: Path, environ: Mapping[str, str] = os.environ, *, runner: task_tmux.Runner | None = None,
         dry_run: bool = False, now: datetime | None = None) -> Reap:
    """End every working task whose session is over. Tasks are read first and windows listed after, so a task
    made in between is never judged against a window list that predates its window."""
    store = Path(store)
    clock = int((now or datetime.now(timezone.utc)).timestamp())
    tasks = [task for task in task_store.list_tasks(store).tasks if task.status == "working"]
    windows = task_tmux.list_windows(environ=environ, runner=runner)
    candidates: list[tuple[Task, str]] = []
    for task in tasks:
        note = verdict(task, windows, Path(task.repo).exists(), clock)
        if note is not None:
            candidates.append((task, note))
    if dry_run:
        return Reap([Reaped(task.id, note) for task, note in candidates], len(tasks) - len(candidates), windows is None)
    ended: list[Reaped] = []
    with task_store.locked(store):
        for task, note in candidates:
            if _end(store, task, note, windows, clock):
                ended.append(Reaped(task.id, note))
    return Reap(ended, len(tasks) - len(ended), windows is None)


def _end(store: Path, seen: Task, note: str, windows: task_tmux.WindowList | None, clock: int) -> bool:
    """End the task unless it changed since it was read; its last update stays as its last sign of life."""
    def change(task: Task) -> None:
        if task.updated != seen.updated or verdict(task, windows, Path(task.repo).exists(), clock) != note:
            raise _Alive()
        task_store.end(task, note=note)

    try:
        task_store.update(store, seen.id, change, now=parse(seen.updated))
    except (_Alive, TaskError):
        return False
    return True


def parse(stamp: str) -> datetime:
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _epoch(stamp: str) -> int:
    return int(parse(stamp).timestamp())
