from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

from bkf_store import STAMP_FORMAT, locked, repo_key, write_atomic


SCHEMA = 2
QUEUE_FOLDER = ".merge"
QUEUE_FILE = "queue.json"
EVENTS_LIMIT = 50
LEASE_ENV = "BKF_MERGE_LEASE_MINUTES"
LEASE_DEFAULT_MINUTES = 60
TOUCH_EVERY = timedelta(seconds=60)
DORMANT_AFTER = timedelta(minutes=3)
LOST_PLACE = "lost its place in the merge queue: {}"
ENTRY_KEYS = (
    "branch", "window", "worktree", "entered", "seen", "state", "turn_since", "lease_until", "phase", "verified",
)
EVENT_KEYS = ("at", "branch", "event", "reason")
STATES = ("waiting", "turn")
PHASES = ("testing", "landing")


class MergeError(Exception):
    pass


@dataclass(frozen=True)
class Recovery:
    branch: str
    event: str
    reason: str
    note: str | None


class Probe(Protocol):
    def window_alive(self, window: str | None) -> bool | None: ...

    def landed(self, branch: str) -> bool: ...


def lease_length(environ: Mapping[str, str] = os.environ) -> timedelta:
    text = environ.get(LEASE_ENV, "")
    if not text:
        return timedelta(minutes=LEASE_DEFAULT_MINUTES)
    try:
        minutes = int(text)
    except ValueError:
        raise MergeError(f"{LEASE_ENV} must be a whole number of minutes, not {text!r}") from None
    if minutes < 1:
        raise MergeError(f"{LEASE_ENV} must be at least 1 minute")
    return timedelta(minutes=minutes)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def stamp(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime(STAMP_FORMAT)


def parse(text: str) -> datetime:
    return datetime.strptime(text, STAMP_FORMAT).replace(tzinfo=timezone.utc)


def queue_path(store: Path, repo: str, target: str) -> Path:
    return Path(store) / QUEUE_FOLDER / repo_key(repo) / repo_key(target) / QUEUE_FILE


def _legacy_path(store: Path, repo: str) -> Path:
    return Path(store) / QUEUE_FOLDER / repo_key(repo) / QUEUE_FILE


def queue_paths(store: Path, repo: str | None = None) -> list[Path]:
    folder = Path(store) / QUEUE_FOLDER
    if repo is not None:
        folder = folder / repo_key(repo)
        patterns = (QUEUE_FILE, f"*/{QUEUE_FILE}")
    else:
        patterns = (f"*/{QUEUE_FILE}", f"*/*/{QUEUE_FILE}")
    if not folder.is_dir():
        return []
    return sorted(path for pattern in patterns for path in folder.glob(pattern))


def migrate(store: Path, repo: str) -> None:
    legacy = _legacy_path(store, repo)
    if not legacy.exists():
        return
    with locked(store):
        queue = load(legacy)
        if queue is None:
            return
        path = queue_path(store, repo, queue["target"])
        if path.exists():
            raise MergeError(
                f"two merge queues of {repo} land on {queue['target']}: {legacy}, from an older bkf, and {path}; "
                "delete one once the sessions in it are finished"
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(legacy, path)


def new_queue(repo: str, target: str) -> dict[str, Any]:
    return {"schema": SCHEMA, "repo": repo, "target": target, "lock": None, "entries": [], "events": []}


def load(path: Path) -> dict[str, Any] | None:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as error:
        raise MergeError(f"cannot read the merge queue {path}: {error}") from None
    try:
        data = json.loads(text)
    except ValueError:
        raise MergeError(f"the merge queue {path} is not valid JSON") from None
    if isinstance(data, dict) and data.get("schema") == 1:
        if data.get("entries") == []:
            return None
        raise MergeError(
            f"the merge queue {path} is from an older bkf (schema 1): delete it once the sessions in it are finished"
        )
    problem = _problem(data)
    if problem:
        raise MergeError(f"the merge queue {path} is unreadable: {problem}")
    return data


def save(store: Path, path: Path, queue: dict[str, Any]) -> None:
    text = json.dumps(queue, indent=2, ensure_ascii=False) + "\n"
    with locked(store):
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, text)


def holder(queue: dict[str, Any]) -> dict[str, Any] | None:
    entries = queue["entries"]
    return entries[0] if entries and entries[0]["state"] == "turn" else None


def find(queue: dict[str, Any], branch: str) -> int | None:
    for index, entry in enumerate(queue["entries"]):
        if entry["branch"] == branch:
            return index
    return None


def holding_queues(store: Path, repo: str, branch: str) -> list[dict[str, Any]]:
    queues = (load(path) for path in queue_paths(store, repo))
    return [queue for queue in queues if queue is not None and find(queue, branch) is not None]


def log(queue: dict[str, Any], now: datetime, branch: str, event: str, reason: str | None = None) -> None:
    queue["events"].append({"at": stamp(now), "branch": branch, "event": event, "reason": reason})
    del queue["events"][:-EVENTS_LIMIT]


def add(
    queue: dict[str, Any], branch: str, worktree: str | None, window: str | None, now: datetime,
) -> dict[str, Any]:
    entry = {
        "branch": branch, "window": window, "worktree": worktree, "entered": stamp(now), "seen": stamp(now),
        "state": "waiting", "turn_since": None, "lease_until": None, "phase": None, "verified": None,
    }
    queue["entries"].append(entry)
    log(queue, now, branch, "entered")
    return entry


def remove(queue: dict[str, Any], branch: str) -> dict[str, Any]:
    index = find(queue, branch)
    if index is None:
        raise MergeError(f"branch {branch} is not in the merge queue")
    return queue["entries"].pop(index)


def promote(queue: dict[str, Any], now: datetime, lease: timedelta) -> dict[str, Any] | None:
    if not queue["entries"] or holder(queue) is not None:
        return None
    head = queue["entries"][0]
    head.update(
        state="turn", turn_since=stamp(now), lease_until=stamp(now + lease), phase="testing", verified=None,
    )
    log(queue, now, head["branch"], "turn-started")
    return head


def renew(
    queue: dict[str, Any], now: datetime, lease: timedelta,
    *, branch: str | None = None, minimum_age: timedelta = timedelta(0),
) -> bool:
    head = holder(queue)
    if head is None or (branch is not None and head["branch"] != branch):
        return False
    last_sign = parse(head["lease_until"]) - lease
    if now - last_sign < minimum_age:
        return False
    head["lease_until"] = stamp(now + lease)
    return True


def _minutes(lease: timedelta) -> int:
    return int(lease.total_seconds() // 60)


def holder_problem(entry: dict[str, Any], now: datetime, lease: timedelta, probe: Probe) -> str | None:
    if probe.window_alive(entry["window"]) is False:
        return "its tmux window is gone"
    if parse(entry["lease_until"]) <= now:
        return f"no sign of life for {_minutes(lease)} minutes"
    return None


def waiter_problem(entry: dict[str, Any], now: datetime, probe: Probe) -> str | None:
    if now - parse(entry["seen"]) > DORMANT_AFTER:
        return "it did not poll for the turn for 3 minutes"
    return None


def recover(queue: dict[str, Any], now: datetime, lease: timedelta, probe: Probe) -> list[Recovery]:
    found: list[Recovery] = []
    head = holder(queue)
    if head is not None:
        if head["phase"] == "landing":
            remove(queue, head["branch"])
            if probe.landed(head["branch"]):
                log(queue, now, head["branch"], "landed", "the land finished before it was written down")
                found.append(Recovery(head["branch"], "landed", "the land finished before it was written down", None))
            else:
                reason = "the land did not finish: the branch is not on the target"
                log(queue, now, head["branch"], "failed", reason)
                found.append(Recovery(head["branch"], "failed", reason, reason))
        else:
            why = holder_problem(head, now, lease, probe)
            if why:
                remove(queue, head["branch"])
                log(queue, now, head["branch"], "lock-recovered", why)
                found.append(Recovery(head["branch"], "lock-recovered", why, LOST_PLACE.format(why)))
    for entry in list(queue["entries"]):
        if entry["state"] != "waiting":
            continue
        why = waiter_problem(entry, now, probe)
        if why:
            remove(queue, entry["branch"])
            log(queue, now, entry["branch"], "dropped-dormant", why)
            found.append(Recovery(entry["branch"], "dropped-dormant", why, LOST_PLACE.format(why)))
    promote(queue, now, lease)
    return found


def stale_map(queue: dict[str, Any], now: datetime, lease: timedelta, probe: Probe) -> dict[str, bool]:
    result: dict[str, bool] = {}
    head = holder(queue)
    for entry in queue["entries"]:
        if entry is head:
            stale = entry["phase"] == "landing" or holder_problem(entry, now, lease, probe) is not None
        else:
            stale = waiter_problem(entry, now, probe) is not None
        result[entry["branch"]] = stale
    return result


def _window_holder(store: Path, window: str) -> tuple[Path, str] | None:
    for path in queue_paths(store):
        try:
            queue = load(path)
        except MergeError:
            continue
        head = holder(queue) if queue is not None else None
        if head is not None and head["window"] == window:
            return path, head["branch"]
    return None


def touch_from_hook(store: Path, window: str | None, environ: Mapping[str, str] = os.environ) -> None:
    if not window:
        return
    found = _window_holder(store, window)
    if found is None:
        return
    path, branch = found
    lease = lease_length(environ)
    with locked(store):
        queue = load(path)
        if queue is not None and renew(queue, now_utc(), lease, branch=branch, minimum_age=TOUCH_EVERY):
            save(store, path, queue)


def _problem(data: Any) -> str | None:
    if not isinstance(data, dict):
        return "not a JSON object"
    if data.get("schema") != SCHEMA:
        return "unsupported schema"
    for name in ("repo", "target"):
        if not isinstance(data.get(name), str) or not data[name]:
            return f"{name} is missing"
    if not isinstance(data.get("entries"), list) or not isinstance(data.get("events"), list):
        return "entries or events is not a list"
    for entry in data["entries"]:
        if not isinstance(entry, dict) or set(ENTRY_KEYS) - set(entry):
            return "an entry lacks fields"
        if entry["state"] not in STATES or entry["phase"] not in (None, *PHASES):
            return "an entry has an unknown state or phase"
        if entry["window"] is not None and not isinstance(entry["window"], str):
            return "an entry has a bad window"
    if any(not isinstance(event, dict) or set(EVENT_KEYS) - set(event) for event in data["events"]):
        return "an event lacks fields"
    turns = [entry for entry in data["entries"] if entry["state"] == "turn"]
    if len(turns) > 1 or (turns and data["entries"][0] is not turns[0]):
        return "more than one turn, or a turn that is not the head"
    return None


def copy_queue(queue: dict[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(queue))
