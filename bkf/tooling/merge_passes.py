from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from collections.abc import Iterable, Iterator
from pathlib import Path

import bkf_store
import check_plan
import merge_git
import merge_store
from check_store import Store
from unit_gate import stop_group

BRANCH = "bkf-passes"
REMOTE = "origin"
ON_ORIGIN = f"refs/remotes/{REMOTE}/{BRANCH}"
FILE = "passes.jsonl"
HOOK = f"hook.{BRANCH}"
KEPT_PER_STEP = 50
SEND_SECONDS = 20.0
KEY = re.compile(r"[0-9a-f]{64}")
NEVER_ASK = {"SSH_ASKPASS_REQUIRE": "never", "GIT_TERMINAL_PROMPT": "0"}
AUTHOR = {f"GIT_{role}_{field}": value for role in ("AUTHOR", "COMMITTER")
          for field, value in (("NAME", "bkf merge"), ("EMAIL", "merge@bkf.invalid"))}


class PassesError(Exception):
    pass


class TooLate(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class Record:
    key: str
    step: str
    machine: str
    at: int
    sent: bool = False


def may_carry(step: check_plan.Step) -> bool:
    return check_plan.runs_at(step, check_plan.Rung.MERGE) and not step.name.startswith(check_plan.OWN_PREFIX)


def _parsed(line: str) -> Record | None:
    try:
        record = Record(**json.loads(line))
    except (ValueError, TypeError, RecursionError):
        return None
    texts = all(isinstance(text, str) for text in (record.key, record.step, record.machine))
    whole = texts and KEY.fullmatch(record.key) and type(record.at) is int and record.at > 0 and type(record.sent) is bool
    return record if whole else None


def _read(text: str) -> tuple[list[Record], int]:
    lines = [_parsed(line) for line in text.split("\n") if line.strip()]
    records = [record for record in lines if record is not None]
    return records, len(lines) - len(records)


def _written(records: Iterable[Record]) -> str:
    return "".join(json.dumps({name: value for name, value in dataclasses.asdict(record).items() if name != "sent" or value})
                   + "\n" for record in records)


def _newest(records: Iterable[Record]) -> list[Record]:
    by_step: dict[str, dict[str, Record]] = {}
    for record in sorted(records, key=lambda record: (record.at, record.key, record.machine)):
        by_step.setdefault(record.step, {})[record.key] = record
    return [record for _, of_step in sorted(by_step.items())
            for record in sorted(of_step.values(), key=lambda record: (record.at, record.key))[-KEPT_PER_STEP:]]


@contextlib.contextmanager
def _kept_here(store: Store) -> Iterator[list[Record]]:
    path = store.home / FILE
    with bkf_store.locked(store.home):
        records = _read(path.read_text(encoding="utf-8", errors="replace"))[0] if path.exists() else []
        before = list(records)
        yield records
        if records != before:
            bkf_store.write_atomic(path, _written(records))


def drop_unsent(store: Store, key: str) -> None:
    with _kept_here(store) as records:
        records[:] = [record for record in records if record.sent or record.key != key]


def landed(root: Path, target: str) -> None:
    try:
        declaration = check_plan.declared(root)
        if declaration is None:
            return
        _set_hook(root)
        plan = check_plan.build(root, declaration, target)
        store = Store(bkf_store.repo_identity(root))
        with _kept_here(store) as records:
            known = {record.key for record in records}
            for step in filter(may_carry, declaration.steps):
                content, proof = check_plan.content_key_of(plan, step), check_plan.key_of(plan, step)
                age = None if content in known else store.proof_age(proof)
                if age is not None:
                    records.append(Record(content, step.name, store.proof_machine(proof), int(time.time() - age)))
            records[:] = _newest(records)
    except (check_plan.CheckError, PassesError, OSError) as error:
        print(f"What passed at this merge was not recorded, so CI runs it again: {error}")


def _set_hook(root: Path) -> None:
    program = shlex.join([sys.executable, str(Path(__file__).resolve())])
    broken = shlex.quote(f"bkf: {program} did not start, so CI runs again what passed at the merge; the next bkf merge "
                         "sets this hook again")
    script = f'{{ {program} "$@" 2>/dev/null || echo {broken}; }} >&2'
    a_hook_with_an_event_and_no_command_stops_git = (
        ("command", f"sh -c {shlex.quote(script)} {BRANCH}"), ("event", "pre-push"))
    for name, value in a_hook_with_an_event_and_no_command_stops_git:
        _git(root, "config", "--local", "--replace-all", f"{HOOK}.{name}", value)


def _git(root: Path, *arguments: str, given: str = "") -> str:
    with subprocess.Popen(
        ["git", "-C", str(root), "-c", "credential.interactive=false", *arguments], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
        start_new_session=True, env={**os.environ, **NEVER_ASK, **AUTHOR},
    ) as process:
        try:
            output, problem = process.communicate(given)
        finally:
            stop_group(process, process.pid)
    if process.returncode != 0:
        raise PassesError(f"git {arguments[0]} failed: {problem.strip()}")
    return output


def _on_origin(root: Path) -> tuple[list[Record], str | None]:
    if merge_git.ref_sha(root, ON_ORIGIN) is None:
        return [], f"{REMOTE} has no branch {BRANCH}"
    try:
        records, malformed = _read(_git(root, "cat-file", "blob", f"{ON_ORIGIN}:{FILE}"))
    except PassesError as error:
        return [], f"{FILE} of the branch {BRANCH} cannot be read ({error})"
    return records, f"{malformed} malformed in {FILE} of the branch {BRANCH}" if malformed else None


def passed_at_a_merge(root: Path) -> dict[str, Record]:
    records, problem = _on_origin(root)
    if problem is not None:
        print(f"Records of what passed at a merge: {problem}, so a step without one runs.")
    return {record.key: record for record in records}


def _targets(repo: str) -> set[str]:
    queues = map(merge_store.load, merge_store.queue_paths(bkf_store.store_dir(), repo))
    return {f"refs/heads/{queue['target']}" for queue in queues if queue is not None}


def _updated(pushed: str) -> set[str]:
    updates = [line.split(" ") for line in pushed.splitlines()]
    return {remote_ref for _, local_oid, remote_ref, _ in updates if local_oid.strip("0")}


def _send(root: Path, remote: str, pushed: str) -> None:
    repo = bkf_store.repo_identity(root)
    if remote != REMOTE or not _updated(pushed) & _targets(repo):
        return
    store = Store(repo)
    with _kept_here(store) as records:
        here = list(records)
    if all(record.sent for record in here):
        return
    _git(root, "fetch", "--quiet", "--prune", "--no-tags", "--no-write-fetch-head", "--no-auto-maintenance",
         "--no-recurse-submodules", REMOTE, f"+refs/heads/{BRANCH}*:refs/remotes/{REMOTE}/{BRANCH}*")
    there, _ = _on_origin(root)
    joined = _newest([*there, *(dataclasses.replace(record, sent=False) for record in here)])
    if joined != there:
        _push(root, _written(joined))
    with _kept_here(store) as records:
        records[:] = [dataclasses.replace(record, sent=True) if record in here else record for record in records]


def _push(root: Path, text: str) -> None:
    blob = _git(root, "hash-object", "-w", "--stdin", given=text).strip()
    tree = _git(root, "mktree", given=f"100644 blob {blob}\t{FILE}\n").strip()
    tip = merge_git.ref_sha(root, ON_ORIGIN)
    commit = _git(root, "commit-tree", *(["-p", tip] if tip else []), "-m", "What passed at a merge", tree).strip()
    _git(root, "push", "--quiet", "--no-verify", "--no-follow-tags", "--no-recurse-submodules", REMOTE,
         f"{commit}:refs/heads/{BRANCH}")


def _too_late(signum: int, frame: object) -> None:
    raise TooLate(f"{REMOTE} took over {SEND_SECONDS:g} seconds")


def main(argv: list[str]) -> int:
    previous = signal.signal(signal.SIGALRM, _too_late)
    signal.setitimer(signal.ITIMER_REAL, SEND_SECONDS)
    try:
        _send(Path.cwd(), argv[0], sys.stdin.read())
    except (Exception, KeyboardInterrupt) as error:
        signal.setitimer(signal.ITIMER_REAL, 0)
        why = " ".join(str(error).split()) or type(error).__name__
        print(f"bkf: what passed at the merge was not sent, so CI runs it again: {why}")
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
