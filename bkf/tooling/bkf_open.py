from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import bkf_common
import bkf_store


VERSION = 1
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
KINDS = ("server", "task")
TOP_KEYS = frozenset({"version", "targets"})
TASK_KEYS = frozenset({"run", "shows", "kind"})
SERVER_KEYS = TASK_KEYS | {"ready", "ready_timeout"}
DEFAULT_READY_TIMEOUT = 300
TAIL_LINES = 40
STOP_WAIT = 20
POLL = 0.05
BROWSER_ENV = "BKF_OPEN_BROWSER"
DEFAULT_BROWSER = "open -g"
READY_EXAMPLE = '"ready": "listening on (?P<url>http://\\\\S+)"'
SECTION_EXAMPLE = (
    '"open": {"version": 1, "targets": {"<name>": {"run": "<command>", "shows": "<what the user sees>", '
    '"kind": "server", ' + READY_EXAMPLE + "}}}"
)

_monotonic = time.monotonic
_sleep = time.sleep


class OpenError(Exception):
    def __init__(self, message: str, status: int = 2) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Target:
    name: str
    run: str
    shows: str
    kind: str
    ready: re.Pattern[str] | None = None
    ready_timeout: int = DEFAULT_READY_TIMEOUT


@dataclass(frozen=True)
class Server:
    target: Target
    args: tuple[str, ...]
    root: Path
    record: Path
    log: Path

    @property
    def command(self) -> str:
        return _command(self.target, self.args)


def _command(target: Target, args: tuple[str, ...] | list[str]) -> str:
    return " ".join([target.run, *(shlex.quote(argument) for argument in args)])


EPILOG = (
    "Run this when the user asks to open, see or install the app; bkf open alone lists the targets.\n"
    "A server is started once per checkout, target and arguments, and reused while it runs; its URL opens\n"
    "in the browser in the background. A task runs in the foreground and bkf exits with its status.\n"
    "Arguments that start with - go after --: bkf open web -- --flag.\n"
    "The targets are declared in the open section of bkf.json, read from the working copy."
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bkf open",
        description="Open what the user asks to see: a target this repository declares in bkf.json.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("target", nargs="?", help="the target to open (default: list the targets)")
    parser.add_argument("args", nargs="*", help="arguments appended to the target's run command")
    parser.add_argument("--stop", action="store_true", help="stop the server this checkout started for the target")
    parser.add_argument("--no-browser", action="store_true", help="start or reuse the server without opening the browser")
    return parser


def _git_root() -> Path:
    root = bkf_store.checkout_root(Path.cwd())
    if root is None:
        raise OpenError("not inside a git repository")
    return Path(root)


def _unknown(where: str, section: dict, allowed: frozenset[str]) -> None:
    extra = sorted(set(section) - allowed)
    if extra:
        raise OpenError(
            f"{bkf_common.DECLARATION_NAME}: {where} has an unknown key: {extra[0]}; "
            f"the keys are {', '.join(sorted(allowed))}"
        )


def _target(key: str, spec: object) -> Target:
    name = bkf_common.DECLARATION_NAME
    if not NAME_RE.fullmatch(key):
        raise OpenError(f"{name}: open.targets: target name {key!r} must match [a-z0-9][a-z0-9-]*")
    where = f"open.targets.{key}"
    if not isinstance(spec, dict):
        raise OpenError(f"{name}: {where} must be an object with run, shows and kind")
    kind = spec.get("kind")
    if kind not in KINDS:
        raise OpenError(f'{name}: {where}.kind must be "server" or "task"')
    if kind == "task":
        stray = sorted(set(spec) & (SERVER_KEYS - TASK_KEYS))
        if stray:
            raise OpenError(
                f'{name}: {where} is a task, so it takes no {stray[0]}; remove it, or write "kind": "server"'
            )
    _unknown(where, spec, SERVER_KEYS if kind == "server" else TASK_KEYS)
    for field in ("run", "shows"):
        value = spec.get(field)
        if not isinstance(value, str) or not value.strip():
            raise OpenError(f"{name}: {where}.{field} must be a non-empty string")
    if kind == "task":
        return Target(key, spec["run"], spec["shows"], kind)
    return Target(key, spec["run"], spec["shows"], kind, _ready(where, spec), _ready_timeout(where, spec))


def _ready(where: str, spec: dict) -> re.Pattern[str]:
    name = bkf_common.DECLARATION_NAME
    ready = spec.get("ready")
    if not isinstance(ready, str) or not ready.strip():
        raise OpenError(
            f"{name}: {where} is a server and needs ready, a regular expression that matches the line "
            f"the server prints when it is ready, with a group named url around the URL to open when it has one, "
            f"for example {READY_EXAMPLE}"
        )
    try:
        return re.compile(ready)
    except re.error as exc:
        raise OpenError(
            f"{name}: {where}.ready is not a valid regular expression: {exc}; for example {READY_EXAMPLE}"
        ) from None


def _ready_timeout(where: str, spec: dict) -> int:
    timeout = spec.get("ready_timeout", DEFAULT_READY_TIMEOUT)
    if type(timeout) is not int or timeout <= 0:
        raise OpenError(f"{bkf_common.DECLARATION_NAME}: {where}.ready_timeout must be a positive whole number of seconds")
    return timeout


def declared(root: Path) -> dict[str, Target]:
    name = bkf_common.DECLARATION_NAME
    path = root / name
    if not os.path.lexists(path):
        raise OpenError(f"no {name} in {root}, so no open targets; declare {SECTION_EXAMPLE}")
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OpenError(f"{name} cannot be read as JSON: {exc}") from None
    if not isinstance(settings, dict):
        raise OpenError(f"{name} must hold a JSON object")
    if "open" not in settings:
        raise OpenError(f'{name}: no open section; declare {SECTION_EXAMPLE}, or turn it off with {{"off": "<reason>"}}')
    try:
        reason = bkf_common.off_reason(settings, "open")
    except ValueError as exc:
        raise OpenError(str(exc)) from None
    if reason is not None:
        raise OpenError(f"open is off here: {reason}")
    section = settings["open"]
    if not isinstance(section, dict):
        raise OpenError(f"{name}: open must be an object: {SECTION_EXAMPLE}")
    _unknown("open", section, TOP_KEYS)
    version = section.get("version")
    if type(version) is not int or version != VERSION:
        raise OpenError(f'{name}: open.version must be {VERSION}; write "version": {VERSION}')
    targets = section.get("targets")
    if not isinstance(targets, dict) or not targets:
        raise OpenError(f"{name}: open.targets must be a non-empty object, for example {SECTION_EXAMPLE}")
    return {key: _target(key, spec) for key, spec in targets.items()}


def _folder(root: Path) -> Path:
    return bkf_store.store_dir(os.environ) / "open" / bkf_store.repo_key(str(root))


def _server(root: Path, target: Target, args: list[str]) -> Server:
    stem = target.name
    if args:
        stem += "-" + hashlib.sha256(json.dumps(args).encode("utf-8")).hexdigest()[:12]
    folder = _folder(root)
    return Server(target, tuple(args), root, folder / f"{stem}.json", folder / f"{stem}.log")


def _start_time(pid: int) -> str | None:
    try:
        result = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, check=False)
    except OSError as exc:
        raise OpenError(f"cannot run ps to see whether process {pid} runs: {exc}; run bkf open outside the sandbox", 1) from None
    started = result.stdout.strip()
    return started if result.returncode == 0 and started else None


def _load(record: Path) -> dict | None:
    try:
        data = json.loads(record.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _alive(data: dict) -> bool:
    pid = data.get("pid")
    if type(pid) is not int or pid <= 0:
        return False
    return _start_time(pid) == data.get("start_time")


def _running(server: Server) -> dict | None:
    data = _load(server.record)
    if data is None:
        return None
    if _alive(data):
        return data
    server.record.unlink(missing_ok=True)
    return None


def _tail(log: Path, offset: int) -> str:
    with log.open("rb") as handle:
        handle.seek(offset)
        text = handle.read().decode("utf-8", errors="replace")
    return "\n".join(text.splitlines()[-TAIL_LINES:])


def _group_gone(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except (ProcessLookupError, PermissionError):
        return True
    return False


def _end_group(pgid: int, process: subprocess.Popen | None = None) -> bool:
    if process is not None:
        process.poll()
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except PermissionError as exc:
        raise OpenError(f"cannot signal process group {pgid}: {exc.strerror}; run bkf open outside the sandbox", 1) from None
    deadline = _monotonic() + STOP_WAIT
    while _monotonic() < deadline:
        if process is not None:
            process.poll()
        if _group_gone(pgid):
            return True
        _sleep(POLL)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    if process is not None:
        process.wait()
    return False


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime(bkf_store.STAMP_FORMAT)


def open_browser(url: str, command_name: str) -> None:
    command = [*shlex.split(os.environ.get(BROWSER_ENV) or DEFAULT_BROWSER), url]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
    except OSError as exc:
        print(f"{command_name}: the browser did not open ({exc}); open {url} yourself", file=sys.stderr)
        return
    if result.returncode != 0:
        detail = " ".join((result.stderr or result.stdout).split()) or f"exit status {result.returncode}"
        print(f"{command_name}: the browser did not open ({detail}); open {url} yourself", file=sys.stderr)


def _wait_ready(server: Server, process: subprocess.Popen, offset: int) -> str | None:
    pattern = server.target.ready
    assert pattern is not None
    deadline = _monotonic() + server.target.ready_timeout
    pending = b""
    with server.log.open("rb") as log:
        log.seek(offset)
        while True:
            pending += log.read()
            *lines, pending = pending.split(b"\n")
            for line in lines:
                match = pattern.search(line.decode("utf-8", errors="replace"))
                if match:
                    return match.groupdict().get("url") or None
            status = process.poll()
            if status is not None:
                raise OpenError(f"{server.target.name}: exited with status {status} before it was ready", 1)
            if _monotonic() >= deadline:
                raise OpenError(
                    f"{server.target.name}: not ready after {server.target.ready_timeout} s, so it was stopped", 1
                )
            _sleep(POLL)


def _start(server: Server, no_browser: bool) -> int:
    server.log.parent.mkdir(parents=True, exist_ok=True)
    with server.log.open("ab") as log:
        start = log.tell()
        log.write(f"--- {_stamp()} bkf open {server.target.name}: {server.command}\n".encode("utf-8"))
        log.flush()
        offset = log.tell()
        process = subprocess.Popen(
            ["bash", "-c", server.command],
            cwd=server.root,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    try:
        started = _start_time(process.pid)
    except OpenError:
        _end_group(process.pid, process)
        raise
    try:
        url = _wait_ready(server, process, offset)
        if started is None:
            raise OpenError(f"{server.target.name}: exited before it was ready", 1)
    except OpenError as exc:
        _end_group(process.pid, process)
        print(f"bkf open: {exc}", file=sys.stderr)
        print(_tail(server.log, start), file=sys.stderr)
        print(f"log: {server.log}", file=sys.stderr)
        return exc.status
    record = {
        "pid": process.pid,
        "start_time": started,
        "url": url,
        "log": str(server.log),
        "target": server.target.name,
        "args": list(server.args),
        "started_at": _stamp(),
    }
    bkf_store.write_atomic(server.record, json.dumps(record, indent=2) + "\n")
    print(f"{server.target.name}: {url or 'ready'}")
    print(f"log: {server.log}")
    sys.stdout.flush()
    if url and not no_browser:
        open_browser(url, "bkf open")
    return 0


def _serve(server: Server, no_browser: bool) -> int:
    with bkf_store.locked(server.record.parent):
        data = _running(server)
        if data is not None:
            url = data.get("url")
            print(f"{server.target.name}: already running for this checkout" + (f": {url}" if url else ""))
            print(f"log: {data.get('log')}")
            return 0
        return _start(server, no_browser)


def _stop(server: Server) -> int:
    with bkf_store.locked(server.record.parent):
        data = _running(server)
        if data is None:
            print(f"{server.target.name}: nothing runs for this checkout")
            return 0
        pid = data["pid"]
        ended = _end_group(pid)
        server.record.unlink(missing_ok=True)
    how = "SIGTERM" if ended else f"SIGKILL, after SIGTERM did not end it in {STOP_WAIT} s"
    print(f"{server.target.name}: stopped process group {pid} with {how}")
    return 0


def _task(root: Path, target: Target, args: list[str]) -> int:
    status = subprocess.run(["bash", "-c", _command(target, args)], cwd=root, check=False).returncode
    return status if status >= 0 else 128 - status


def _list(root: Path, targets: dict[str, Target]) -> int:
    folder = _folder(root)
    records = sorted(folder.glob("*.json")) if folder.is_dir() else []
    loaded = [data for data in (_load(path) for path in records) if data]
    for target in targets.values():
        print(f"{target.name} ({target.kind}): {target.shows}")
        if target.kind != "server":
            continue
        for data in loaded:
            if data.get("target") != target.name or not _alive(data):
                continue
            args = data.get("args") or []
            label = f" with {shlex.join(args)}" if args else ""
            url = data.get("url")
            print(f"  running{label}" + (f": {url}" if url else ""))
    print("run: bkf open <target> [args...]; a server also takes --stop and --no-browser")
    return 0


def _run(args: argparse.Namespace) -> int:
    root = _git_root()
    targets = declared(root)
    if args.target is None:
        if args.stop or args.no_browser or args.args:
            raise OpenError("name a target: bkf open <target>; bkf open alone lists them")
        return _list(root, targets)
    target = targets.get(args.target)
    if target is None:
        raise OpenError(f"no target named {args.target!r} in open.targets; bkf open lists them")
    if target.kind == "task":
        if args.stop:
            raise OpenError(f"{target.name} is a task: it runs in the foreground and has nothing to stop")
        return _task(root, target, args.args)
    server = _server(root, target, args.args)
    if args.stop:
        return _stop(server)
    return _serve(server, args.no_browser)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_intermixed_args(argv)
    except SystemExit as exc:
        return int(exc.code)
    try:
        return _run(args)
    except OpenError as exc:
        print(f"bkf open: {exc}", file=sys.stderr)
        return exc.status


if __name__ == "__main__":
    raise SystemExit(main())
