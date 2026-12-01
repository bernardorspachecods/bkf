from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TextIO

import merge_store
import task_reap
import task_session
import task_store
import task_window
from task_store import TaskError


DEBUG_ENV = "BKF_HOOK_DEBUG_FILE"
WAITING_KINDS = ("task", "handoff")
MARK_REASON = "prompt"
REPLY_NOTE = "waiting for your reply"
APPROVAL_NOTE = "waiting for your approval"
ANSWER_NOTE = "waiting for your answer"
ERROR_NOTE = "stopped on an error"
OWN_NOTES = (REPLY_NOTE, APPROVAL_NOTE, ANSWER_NOTE, ERROR_NOTE)
QUESTION_TOOL = "AskUserQuestion"
MARK_EVENTS = ("Stop", "StopFailure", "UserPromptSubmit", "PermissionRequest", "PreToolUse", "PostToolUse")
LEASE_EVENTS = ("PostToolUse", "Stop")
SESSION_END = "SessionEnd"
KEEPING_REASONS = ("clear", "resume")
CODEX_FOLDER = ".codex"
CODEX_EXEC = "exec"
REAP_EVENTS = ("SessionStart", SESSION_END)
IN_FLIGHT_KEYS = ("background_tasks", "session_crons")

Plan = tuple[str, str | None]


class _Unchanged(Exception):
    pass


def _plan(task: task_store.Task, event: str, data: Mapping[str, Any]) -> Plan | None:
    if task.status != "working" or task.kind not in WAITING_KINDS:
        return None
    if event == "Stop":
        if any(data.get(key) for key in IN_FLIGHT_KEYS):
            return ("clear", None)
        return ("set", REPLY_NOTE)
    if event == "StopFailure":
        return ("set", ERROR_NOTE)
    if event == "PermissionRequest":
        return ("set", APPROVAL_NOTE)
    if event == "PreToolUse":
        if data.get("tool_name") == QUESTION_TOOL:
            return ("set", ANSWER_NOTE)
        return ("clear", None)
    if event in ("PostToolUse", "UserPromptSubmit"):
        return ("clear", None)
    return None


def _is_own(attention: dict[str, Any] | None) -> bool:
    return bool(attention) and attention.get("reason") == MARK_REASON and attention.get("note") in OWN_NOTES


def _would_change(attention: dict[str, Any] | None, plan: Plan | None) -> bool:
    if plan is None:
        return False
    if plan[0] == "clear":
        return _is_own(attention)
    if attention is None:
        return True
    return _is_own(attention) and attention.get("note") != plan[1]


def _apply(task: task_store.Task, plan: Plan) -> None:
    if plan[0] == "clear":
        task_store.clear_attention(task)
    else:
        task_store.set_attention(task, MARK_REASON, note=plan[1], now=None)


def _mark(store: Path, task_id: str, event: str, data: Mapping[str, Any]) -> None:
    def change(task: task_store.Task) -> None:
        plan = _plan(task, event, data)
        if not _would_change(task.attention, plan):
            raise _Unchanged()
        _apply(task, plan)

    try:
        task = task_store.read(store, task_id)
        if not _would_change(task.attention, _plan(task, event, data)):
            return
        task_store.update(store, task_id, change)
    except (_Unchanged, TaskError, OSError, UnicodeError):
        return


def _renew_lease(store: Path, task_id: str, environ: Mapping[str, str]) -> None:
    try:
        merge_store.touch_from_hook(store, task_id, environ)
    except (TaskError, merge_store.MergeError, OSError, UnicodeError):
        return


def _reap(store: Path, env: Mapping[str, str], cwd: Any = None) -> None:
    try:
        if cwd is not None and (not isinstance(cwd, str) or task_store.git_repo(cwd) is None):
            return
        task_reap.reap(store, env)
    except Exception:
        return


def hook_input(stream: TextIO | None, debug_file: str | None = None) -> dict[str, Any]:
    try:
        text = (sys.stdin if stream is None else stream).read()
    except Exception:
        return {}
    if debug_file:
        _record_raw(debug_file, text)
    try:
        data: Any = json.loads(text)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _record_raw(path: str, text: str) -> None:
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text.rstrip("\n") + "\n")
    except OSError:
        return


def run(environ: Mapping[str, str] | None = None, stream: TextIO | None = None) -> int:
    env = os.environ if environ is None else environ
    try:
        entrypoint = env.get(task_session.ENTRYPOINT_ENV, "")
        if entrypoint and entrypoint != task_session.INTERACTIVE_ENTRYPOINT:
            return 0
        if task_window.pane_of(env) is None:
            return 0
        _run(env, stream)
    except Exception:
        pass
    return 0


def _run(env: Mapping[str, str], stream: TextIO | None) -> None:
    data = hook_input(stream, env.get(DEBUG_ENV))
    if _ignored(data):
        return
    event = data.get("hook_event_name")
    store = task_store.store_dir(env)
    if event == "SessionStart":
        if not task_session.interactive(env):
            return
        task_session.session_start(store, data.get("session_id"), data.get("cwd"), env)
        _reap(store, env, data.get("cwd"))
    elif event == SESSION_END:
        if not task_session.interactive(env) or data.get("reason") in KEEPING_REASONS:
            return
        task_session.session_end(store, env)
        _reap(store, env, data.get("cwd"))
    elif event in MARK_EVENTS:
        if event == "UserPromptSubmit":
            task_session.first_prompt(store, env, data.get("prompt"))
        task_id = task_window.current_task(env)
        if task_id is None:
            return
        _mark(store, task_id, event, data)
        if event in LEASE_EVENTS:
            _renew_lease(store, task_id, env)


def _ignored(data: Mapping[str, Any]) -> bool:
    path = data.get("transcript_path")
    if not isinstance(path, str) or not path:
        return True
    if CODEX_FOLDER not in Path(path).parts:
        return False
    return _codex_source(path) in (None, CODEX_EXEC)


def _codex_source(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8") as handle:
            first = json.loads(handle.readline())
        source = first["payload"]["source"]
    except (OSError, ValueError, KeyError, TypeError, UnicodeError):
        return None
    return source if isinstance(source, str) else None
