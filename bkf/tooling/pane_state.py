from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Mapping
from pathlib import Path

from hook_events import is_agy

STATE_DIR = Path.home() / ".agent-hooks" / "panes"
PANE_ID = re.compile(r"%[0-9]+")
STATES = ("ready", "asking")
READY_EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "PreInvocation")
DIALOG_NOTIFICATIONS = ("permission_prompt", "elicitation_dialog")


def current_pane(environ: Mapping[str, str]) -> tuple[str, str, str] | None:
    tmux = environ.get("TMUX")
    pane = environ.get("TMUX_PANE")
    if not tmux or not pane or not PANE_ID.fullmatch(pane):
        return None
    parts = tmux.rsplit(",", 2)
    if len(parts) < 3:
        return None
    socket_path, server_pid, _session = parts
    return socket_path, server_pid, pane


def pane_key(socket_path: str, server_pid: str, pane: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", f"{socket_path}_{server_pid}_{pane}").strip("_")


def _path(key: str, state_dir: Path | None) -> Path:
    directory = STATE_DIR if state_dir is None else Path(state_dir)
    return directory / f"{key}.json"


def write(key: str, state: str, pid: int, state_dir: Path | None = None) -> None:
    path = _path(key, state_dir)
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps({"state": state, "pid": pid}), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def _valid_pid(pid: object) -> bool:
    return isinstance(pid, int) and not isinstance(pid, bool) and pid > 0


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OverflowError:
        return False
    return True


def running(pid: object) -> bool:
    return _valid_pid(pid) and _alive(pid)


def _load(key: str, state_dir: Path | None = None) -> tuple[str, int] | None:
    path = _path(key, state_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    state, pid = data.get("state"), data.get("pid")
    if not isinstance(state, str) or state not in STATES or not _valid_pid(pid):
        return None
    if not _alive(pid):
        remove(key, state_dir)
        return None
    return state, pid


def read(key: str, state_dir: Path | None = None) -> str | None:
    loaded = _load(key, state_dir)
    return loaded[0] if loaded else None


def remove(key: str, state_dir: Path | None = None) -> None:
    try:
        _path(key, state_dir).unlink(missing_ok=True)
    except OSError:
        pass


def _tmux_pane_pid(socket_path: str, pane: str) -> int | None:
    try:
        result = subprocess.run(
            ["tmux", "-S", socket_path, "display-message", "-p", "-t", pane, "#{pane_pid}"],
            capture_output=True, text=True, check=False,
        )
    except OSError:
        return None
    text = result.stdout.strip()
    if result.returncode != 0 or not text.isdigit():
        return None
    return int(text)


def _process_table() -> dict[int, int]:
    try:
        result = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True, check=False)
    except OSError:
        return {}
    table: dict[int, int] = {}
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) == 2 and all(field.isdigit() for field in fields):
            table[int(fields[0])] = int(fields[1])
    return table


def _find_agent(start: int, pane_pid: int, table: dict[int, int]) -> int | None:
    pid = start
    seen: set[int] = set()
    while pid in table and pid not in seen:
        seen.add(pid)
        parent = table[pid]
        if parent == pane_pid:
            return pid
        pid = parent
    return None


def _agent_pid(socket_path: str, pane: str) -> int | None:
    pane_pid = _tmux_pane_pid(socket_path, pane)
    if pane_pid is None:
        return None
    return _find_agent(os.getpid(), pane_pid, _process_table())


def handle(data: dict) -> None:
    pane = current_pane(os.environ)
    if pane is None:
        return
    key = pane_key(*pane)
    event = data.get("hookEventName") if is_agy(data) else data.get("hook_event_name")
    if event == "SessionEnd":
        remove(key)
        return
    if event == "Notification":
        if data.get("notification_type") not in DIALOG_NOTIFICATIONS:
            return
        state = "asking"
    elif event in READY_EVENTS:
        state = "ready"
    else:
        return
    pid = None
    if event != "SessionStart":
        loaded = _load(key)
        if loaded is not None:
            pid = loaded[1]
    if pid is None:
        pid = _agent_pid(pane[0], pane[2])
    if pid is None:
        return
    write(key, state, pid)
