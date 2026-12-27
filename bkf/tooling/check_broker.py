from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import shlex
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Mapping

BROKER_VARIABLE = "BKF_BROKER"
TREE_VARIABLE = "BKF_TREE"
PLACE_VARIABLE = "BKF_PLACE"
QUICK_VARIABLE = "BKF_QUICK"
HERE = "here"
THERE = "there"
CONFIG_HOME_VARIABLE = "XDG_CONFIG_HOME"
CONFIG_NAME = Path("bkf") / "broker"
INTERACTIVE = "interactive"
UNIT = "unit"
RELEASE_SECONDS = 5
STDERR_SECONDS = 1


class GrantError(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class Elsewhere:
    machine: str
    run: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class Grant:
    cores: int
    memory_gib: int
    inherited: bool
    env: dict[str, str]
    elsewhere: Elsewhere | None = None


@dataclasses.dataclass(frozen=True)
class Nowhere:
    pass


@dataclasses.dataclass(frozen=True)
class Failure:
    reason: str
    last_error: str

    def note(self, command: str) -> str:
        said = f"; it said: {self.last_error}" if self.last_error else ""
        return f"Note: the broker `{command}` {self.reason}{said}. The remaining steps use bkf's own slots."


def discover(environ: Mapping[str, str], home: Path | None = None) -> str | None:
    named = environ.get(BROKER_VARIABLE, "").strip()
    if named:
        return named
    config_home = environ.get(CONFIG_HOME_VARIABLE)
    folder = Path(config_home) if config_home else (home or Path.home()) / ".config"
    try:
        lines = (folder / CONFIG_NAME).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    return next((line.strip() for line in lines if line.strip()), None)


def program_name(environ: Mapping[str, str]) -> str | None:
    broker = discover(environ)
    return Path(shlex.split(broker)[0]).name if broker else None


def _count(value: Any, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise GrantError(f"a count of {value!r}")
    return value


def _elsewhere(value: Any) -> Elsewhere:
    machine, run = (value.get("machine"), value.get("run")) if isinstance(value, dict) else (None, None)
    if not isinstance(run, list) or not run or not all(isinstance(word, str) and word for word in (machine, *run)):
        raise GrantError("not a grant: elsewhere needs machine, a non-empty string, and run, a non-empty list of "
                         "non-empty strings")
    return Elsewhere(machine, tuple(run))


def _parsed(line: str) -> Any:
    try:
        return json.loads(line)
    except ValueError as error:
        raise GrantError(f"not JSON ({error})") from error


def parse_answer(line: str) -> Grant | Nowhere:
    data = _parsed(line)
    if isinstance(data, dict) and "elsewhere" in data and data["elsewhere"] is None:
        return Nowhere()
    return parse_grant(line)


def parse_grant(line: str) -> Grant:
    data = _parsed(line)
    if not isinstance(data, dict) or not {"cores", "memory_gib", "inherited", "env"} <= data.keys():
        raise GrantError("not a grant: it needs cores, memory_gib, inherited and env")
    env = data["env"]
    if not isinstance(data["inherited"], bool) or not isinstance(env, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in env.items()
    ):
        raise GrantError("not a grant: inherited is a boolean and env maps strings to strings")
    return Grant(_count(data["cores"], 1), _count(data["memory_gib"], 0), data["inherited"], dict(env),
                 _elsewhere(data["elsewhere"]) if "elsewhere" in data else None)


class Hold:
    def __init__(self, command: str, arguments: list[str], folder: Path, environ: Mapping[str, str]) -> None:
        self.place = environ.get(PLACE_VARIABLE)
        self._outcome: Grant | Nowhere | Failure | None = None
        self._ready = threading.Event()
        self._last_error = ""
        self._threads: list[threading.Thread] = []
        self.process: subprocess.Popen[bytes] | None = None
        try:
            self.process = subprocess.Popen(
                [*shlex.split(command), *arguments], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, start_new_session=True, cwd=folder, env=environ,
            )
        except (OSError, ValueError) as error:
            self._settle(Failure(f"cannot start ({error})", ""))
            return
        self._threads = [threading.Thread(target=self._pass_errors, daemon=True),
                         threading.Thread(target=self._read_line, daemon=True)]
        for thread in self._threads:
            thread.start()

    @property
    def outcome(self) -> Grant | Nowhere | Failure | None:
        return self._outcome if self._ready.is_set() else None

    def _settle(self, outcome: Grant | Nowhere | Failure) -> None:
        self._outcome = outcome
        self._ready.set()

    def _pass_errors(self) -> None:
        assert self.process is not None and self.process.stderr is not None
        for raw in self.process.stderr:
            text = raw.decode("utf-8", errors="replace")
            sys.stderr.write(text if text.endswith("\n") else text + "\n")
            sys.stderr.flush()
            if text.strip():
                self._last_error = text.strip()

    def _read_line(self) -> None:
        assert self.process is not None and self.process.stdout is not None
        raw = self.process.stdout.readline().decode("utf-8", errors="replace")
        if raw.strip():
            try:
                answer = parse_answer(raw) if self.place == THERE else parse_grant(raw)
                if self.place == HERE and isinstance(answer, Grant) and answer.elsewhere is not None:
                    raise GrantError(f"it places on {answer.elsewhere.machine} a step that must stay here")
                self._settle(answer)
            except GrantError as error:
                self._settle(Failure(f"printed a line that is not a grant ({error})", self._stderr_tail()))
            return
        try:
            code = self.process.wait(RELEASE_SECONDS)
            reason = f"exited with code {code} before printing its line"
        except subprocess.TimeoutExpired:
            reason = "closed its output before printing its line"
        self._settle(Failure(reason, self._stderr_tail()))

    def _stderr_tail(self) -> str:
        self._threads[0].join(STDERR_SECONDS)
        return self._last_error

    def release(self) -> None:
        process = self.process
        if process is None:
            return
        assert process.stdin is not None
        with contextlib.suppress(OSError):
            process.stdin.close()
        try:
            process.wait(RELEASE_SECONDS)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        for thread in self._threads:
            thread.join(RELEASE_SECONDS)
        if not any(thread.is_alive() for thread in self._threads):
            for pipe in (process.stdout, process.stderr):
                if pipe is not None:
                    pipe.close()
        self.process = None


def session_of(root: Path) -> Path:
    unit = root.parent
    if root.name == "worktree" and unit.parent.name == "units" and (unit / "worktree-checkout").is_file():
        return unit.parent.parent
    return root


def ask(command: str, cores: tuple[int, int], memory_gib: int, delegated: bool, root: Path, tree: str,
        quick: bool, place: str | None, name: str) -> Hold:
    arguments = ["--cores", f"{cores[0]}:{cores[1]}", "--memory", str(memory_gib),
                 "--class", UNIT if delegated else INTERACTIVE, "--session", str(session_of(root)), "--name", name]
    environ = {name: value for name, value in os.environ.items() if name not in (PLACE_VARIABLE, QUICK_VARIABLE)}
    environ[TREE_VARIABLE] = tree
    if place is not None:
        environ[PLACE_VARIABLE] = place
    if quick:
        environ[QUICK_VARIABLE] = "1"
    return Hold(command, arguments, root, environ)
