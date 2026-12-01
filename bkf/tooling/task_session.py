from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import task_reap
import task_store
import task_window
from task_store import TaskError


ENTRYPOINT_ENV = "CLAUDE_CODE_ENTRYPOINT"
INTERACTIVE_ENTRYPOINT = "cli"
SESSION_SOURCE = "session"
AGENT = "claude"
SESSION_ENDED = "ended: its session ended"


def interactive(environ: Mapping[str, str]) -> bool:
    return environ.get(ENTRYPOINT_ENV) == INTERACTIVE_ENTRYPOINT


def session_start(store: Path, session_id: Any, cwd: Any, environ: Mapping[str, str]) -> None:
    if not task_store.is_valid_session_id(session_id) or not isinstance(cwd, str) or not cwd:
        return
    repo = task_store.git_repo(cwd)
    if repo is None:
        return
    window = task_window.where(environ)
    session = {
        "agent": AGENT,
        "tmux_session": window.session,
        "tmux_window": window.window_id,
        "claude_session_id": session_id,
    }
    with task_store.locked(store):
        current = task_window.current_task(environ)
        if current is not None and _task_exists(store, current):
            _refresh(store, current, session)
            return
        create_window_task(store, environ, repo, window.window_name, session)


def create_window_task(
    store: Path, environ: Mapping[str, str], repo: str, window_name: str, session: dict[str, Any] | None = None,
) -> str:
    pane = task_window.pane_of(environ)
    if pane is None:
        raise task_window.WindowError(task_window.NOT_IN_WINDOW)
    title = task_store.title_from_text(window_name) or Path(repo).name
    with task_store.locked(store):
        task = task_store.create(store, repo=repo, title=title, source=SESSION_SOURCE)
        if session is None:
            window = task_window.where(environ)
            session = {"tmux_session": window.session, "tmux_window": window.window_id}
        task_store.update(store, task.id, lambda card: task_store.start(card, session=session))
        task_window.set_task(pane, task.id, environ)
        task_window.set_default_title(pane, title, environ)
    return task.id


def session_end(store: Path, environ: Mapping[str, str]) -> None:
    with task_store.locked(store):
        current = task_window.current_task(environ)
        if current is None or not _task_exists(store, current):
            return
        card = task_store.read(store, current)
        if card.status != "working" or _keeps_task(card):
            return
        task_store.update(store, card.id, lambda active: task_store.end(active, note=SESSION_ENDED),
                          now=task_reap.parse(card.updated))


def _keeps_task(card: task_store.Task) -> bool:
    return bool(card.attention) and card.attention.get("reason") == "merge-failed"


def first_prompt(store: Path, environ: Mapping[str, str], prompt: Any) -> None:
    if not isinstance(prompt, str):
        return
    with task_store.locked(store):
        default = task_window.read_default_title(environ)
        if default is None:
            return
        title = task_store.title_from_text(prompt)
        if title is None:
            return
        current = task_window.current_task(environ)
        if current is not None and _task_exists(store, current):
            card = task_store.read(store, current)
            if card.title == default:
                task_store.update(store, card.id, lambda active: _rename(active, title))
        task_window.clear_default_title(environ)


def _rename(card: task_store.Task, title: str) -> None:
    card.title = title


def _task_exists(store: Path, task_id: str) -> bool:
    try:
        task_store.read(store, task_id)
    except TaskError:
        return False
    return True


def _refresh(store: Path, task_id: str, session: dict[str, Any]) -> None:
    def change(card: task_store.Task) -> None:
        if card.status == "ended":
            task_store.start(card)
        card.session = {**(card.session or {}), **session}

    task_store.update(store, task_id, change)
