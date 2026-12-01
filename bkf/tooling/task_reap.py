from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import merge_store
import task_store
import task_tmux
from task_store import Task, TaskError


WINDOW_GONE = "ended: its tmux window is gone"
REPO_GONE = "ended: its repository is gone"
IDLE = "ended: no window recorded and no activity for a day"
IDLE_SECONDS = 24 * 60 * 60
OPEN_STATUSES = ("working", "to-merge")


@dataclass(frozen=True)
class Reaped:
    id: str
    reason: str


@dataclass(frozen=True)
class Reap:
    ended: list[Reaped]
    kept: int
    unknown: bool


class _Alive(Exception):
    pass


def verdict(
    task: Task, windows: task_tmux.WindowList | None, repo_exists: bool, now: int, queued: bool = False,
) -> str | None:
    if task.status not in OPEN_STATUSES or queued:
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
    store = Path(store)
    clock = int((now or datetime.now(timezone.utc)).timestamp())
    tasks = [task for task in task_store.list_tasks(store).tasks if task.status in OPEN_STATUSES]
    windows = task_tmux.list_windows(environ=environ, runner=runner)
    candidates: list[tuple[Task, str]] = []
    for task in tasks:
        note = verdict(task, windows, Path(task.repo).exists(), clock, _queued(store, task))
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


def _queued(store: Path, task: Task) -> bool:
    return task.status == "to-merge" and merge_store.queued(store, task.id)


def _end(store: Path, seen: Task, note: str, windows: task_tmux.WindowList | None, clock: int) -> bool:
    def change(task: Task) -> None:
        queued = _queued(store, task)
        if task.updated != seen.updated or verdict(task, windows, Path(task.repo).exists(), clock, queued) != note:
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
