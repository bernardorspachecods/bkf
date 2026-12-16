from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple


TMUX_MISSING = 127


class TmuxError(RuntimeError):
    pass


class Result(NamedTuple):
    returncode: int
    stdout: str
    stderr: str


Runner = Callable[[Sequence[str], str | None], Result]


@dataclass(frozen=True)
class Window:
    session: str
    window_id: str
    needs_attach: bool


SESSION_NAME_LIMIT = 48
ITERM_FOCUS_SCRIPT = """on run argv
  tell application "iTerm2"
    set focusedId to id of current window
    repeat with w in windows
      repeat with t in tabs of w
        if (variable of (current session of t) named "tmuxWindowPane") is (item 1 of argv) then
          set tabCount to count of tabs of w
          select w
          return (focusedId as text) & " " & (id of w) & " " & tabCount
        end if
      end repeat
    end repeat
  end tell
end run
"""
ITERM_RESTORE_SCRIPT = """on run argv
  tell application "iTerm2"
    repeat 30 times
      if (count of tabs of window id ((item 2 of argv) as integer)) > ((item 3 of argv) as integer) then exit repeat
      delay 0.1
    end repeat
    select window id ((item 1 of argv) as integer)
  end tell
end run
"""
ITERM_NEW_WINDOW_SCRIPT = """on run argv
  tell application "iTerm2"
    create window with default profile command (item 1 of argv)
  end tell
end run
"""
TERMINAL_DO_SCRIPT = """on run argv
  tell application "Terminal" to do script (item 1 of argv)
end run
"""


def default_runner(args: Sequence[str], stdin: str | None = None) -> Result:
    try:
        done = subprocess.run(list(args), input=stdin, capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return Result(127, "", f"{args[0]} is not installed or not on PATH")
    return Result(done.returncode, done.stdout, done.stderr)


def open_window(
    *,
    directory: str,
    command: str,
    window_name: str | None = None,
    environment: dict[str, str] | None = None,
    repo: str,
    size: tuple[int, int] | None = None,
    attach: bool = True,
    environ: Mapping[str, str] = os.environ,
    runner: Runner = default_runner,
) -> Window:
    environment = environment or {}
    if environ.get("TMUX") and environ.get("TMUX_PANE"):
        return _open_inside_tmux(
            directory=directory, command=command, window_name=window_name,
            environment=environment, environ=environ, runner=runner,
        )
    if environ.get("TMUX"):
        raise TmuxError("TMUX is set without TMUX_PANE")
    return _open_outside_tmux(
        directory=directory, command=command, window_name=window_name, environment=environment,
        repo=repo, size=size, attach=attach, environ=environ, runner=runner,
    )


def _open_inside_tmux(
    *, directory: str, command: str, window_name: str | None, environment: dict[str, str],
    environ: Mapping[str, str], runner: Runner,
) -> Window:
    pane = environ["TMUX_PANE"]
    caller = _display(runner, environ, pane, "#{window_id}")
    session_id = _display(runner, environ, pane, "#{session_id}")
    session = _display(runner, environ, pane, "#{session_name}")

    clients = _tmux(runner, environ, "list-clients", "list-clients", "-t", session_id,
                    "-F", "#{client_control_mode}")
    focus = ""
    if any(line.strip() == "1" for line in clients.splitlines()):
        focus = _osascript(runner, ITERM_FOCUS_SCRIPT, pane.removeprefix("%")).stdout.strip()

    pane_path = _display(runner, environ, pane, "#{pane_current_path}")
    target_key = _repo_key(directory, runner)
    if _repo_key(pane_path, runner) == target_key:
        place = ["-a", "-t", caller]
    else:
        last, last_index, end = "", -1, -1
        listing = _tmux(runner, environ, "list-panes", "list-panes", "-s", "-t", session_id,
                        "-F", "#{window_id} #{window_index} #{pane_current_path}")
        for line in listing.splitlines():
            window_id, index_text, path = (line.split(" ", 2) + ["", ""])[:3]
            index = int(index_text)
            end = max(end, index)
            if window_id == caller or index <= last_index:
                continue
            if path and _repo_key(path, runner) == target_key:
                last, last_index = window_id, index
        place = ["-a", "-t", last] if last else ["-t", f"{session_id}:{end + 1}"]

    window_id = _new_window(runner, environ, place, directory, command, window_name, environment)
    if focus:
        _osascript(runner, ITERM_RESTORE_SCRIPT, *focus.split())
    return Window(session=session, window_id=window_id, needs_attach=False)


def _open_outside_tmux(
    *, directory: str, command: str, window_name: str | None, environment: dict[str, str],
    repo: str, size: tuple[int, int] | None, attach: bool, environ: Mapping[str, str], runner: Runner,
) -> Window:
    session, after, exists = _locate_repo_session(directory, repo=repo, environ=environ, runner=runner)
    if after is not None:
        window_id = _new_window(runner, environ, ["-a", "-t", after], directory, command,
                                window_name, environment)
    elif not exists:
        created = ["new-session", "-d", "-P", "-F", "#{window_id}", "-s", session]
        if size is not None:
            created += ["-x", str(size[0]), "-y", str(size[1])]
        created += _window_arguments(directory, window_name, environment, command)
        window_id = _tmux(runner, environ, "new-session", *created).strip()
    else:
        window_id = _new_window(runner, environ, ["-t", f"={session}:"], directory, command,
                                window_name, environment)

    clients = _tmux_status(runner, environ, "list-clients", "-t", f"={session}", "-F", "#{client_name}")
    if clients.returncode == 0 and clients.stdout.strip():
        return Window(session=session, window_id=window_id, needs_attach=False)
    if not attach:
        return Window(session=session, window_id=window_id, needs_attach=True)

    attached = _attach(runner, environ, session)
    if not attached:
        print(f"bkf: no terminal shows tmux session {session}; attach with: "
              f"{_attach_command(environ, session, control=False)}", file=sys.stderr)
    return Window(session=session, window_id=window_id, needs_attach=not attached)


def _attach(runner: Runner, environ: Mapping[str, str], session: str) -> bool:
    term = environ.get("TERM_PROGRAM")
    if term == "iTerm.app":
        script, control = ITERM_NEW_WINDOW_SCRIPT, True
    elif term == "Apple_Terminal":
        script, control = TERMINAL_DO_SCRIPT, False
    else:
        return False
    command = _attach_command(environ, session, control=control)
    return _osascript(runner, script, command).returncode == 0


def _attach_command(environ: Mapping[str, str], session: str, *, control: bool) -> str:
    socket = environ.get("BKF_TMUX_SOCKET")
    parts = ["tmux"] + (["-L", socket] if socket else []) + (["-CC"] if control else [])
    return " ".join(parts + ["attach", "-t", f"={session}"])


def _new_window(
    runner: Runner, environ: Mapping[str, str], place: list[str], directory: str, command: str,
    window_name: str | None, environment: dict[str, str],
) -> str:
    args = ["new-window", "-d", "-P", "-F", "#{window_id}", *place,
            *_window_arguments(directory, window_name, environment, command)]
    return _tmux(runner, environ, "new-window", *args).strip()


def _window_arguments(directory: str, window_name: str | None, environment: dict[str, str],
                      command: str) -> list[str]:
    args = ["-n", window_name] if window_name else []
    args += ["-c", directory]
    for key in sorted(environment):
        args += ["-e", f"{key}={environment[key]}"]
    return args + [f'{command}; exec "${{SHELL:-/bin/zsh}}" -l']


def repo_key(path: str) -> str:
    return _repo_key(path, default_runner)


def repo_session_name(repo: str) -> str:
    folder = Path(repo).name
    slug = re.sub(r"[^a-z0-9]+", "-", folder.lower()).strip("-")
    slug = slug[: SESSION_NAME_LIMIT - 7].rstrip("-") or "repo"
    digest = hashlib.sha1(repo.encode()).hexdigest()[:6]
    return f"{slug}-{digest}"


SESSION_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
WINDOW_ID = re.compile(r"@[0-9]+")
PANE_FORMAT = "#{session_name}\t#{session_attached}\t#{window_id}\t#{window_index}\t#{pane_current_path}"


def resolve_repo_session(
    directory: str, *, repo: str, environ: Mapping[str, str] = os.environ, runner: Runner = default_runner,
) -> tuple[str, str | None]:
    session, after, _ = _locate_repo_session(directory, repo=repo, environ=environ, runner=runner)
    return session, after


def _locate_repo_session(
    directory: str, *, repo: str, environ: Mapping[str, str], runner: Runner,
) -> tuple[str, str | None, bool]:
    canonical = repo_session_name(repo)
    if _tmux_status(runner, environ, "has-session", "-t", f"={canonical}").returncode == 0:
        return canonical, None, True
    listing = _tmux_status(runner, environ, "list-panes", "-a", "-F", PANE_FORMAT)
    if listing.returncode != 0:
        return canonical, None, False
    target = _repo_key(directory, runner)
    keys: dict[str, str] = {}
    sessions: dict[str, tuple[int, dict[str, int]]] = {}
    for line in listing.stdout.splitlines():
        fields = line.split("\t", 4)
        if len(fields) != 5:
            continue
        name, attached, window_id, index, path = fields
        if not (SESSION_NAME.fullmatch(name) and WINDOW_ID.fullmatch(window_id)
                and attached.isdigit() and index.isdigit() and path):
            continue
        if path not in keys:
            keys[path] = _repo_key(path, runner)
        if keys[path] != target:
            continue
        clients, windows = sessions.get(name, (int(attached), {}))
        windows[window_id] = max(windows.get(window_id, -1), int(index))
        sessions[name] = (clients, windows)
    if not sessions:
        return canonical, None, False
    name = min(sessions, key=lambda candidate: (-sessions[candidate][0], candidate))
    windows = sessions[name][1]
    return name, max(windows, key=windows.__getitem__), False


def _repo_key(path: str, runner: Runner) -> str:
    result = runner(["git", "-C", path, "rev-parse", "--path-format=absolute", "--git-common-dir"], None)
    common = result.stdout.strip()
    if result.returncode == 0 and common:
        return os.path.dirname(common)
    return os.path.realpath(path)


def tmux_argv(environ: Mapping[str, str], args: Sequence[str]) -> list[str]:
    socket = environ.get("BKF_TMUX_SOCKET")
    return ["tmux", *(["-L", socket] if socket else []), *args]


def _tmux_status(runner: Runner, environ: Mapping[str, str], *args: str) -> Result:
    return runner(tmux_argv(environ, args), None)


def _tmux(runner: Runner, environ: Mapping[str, str], step: str, *args: str) -> str:
    result = _tmux_status(runner, environ, *args)
    if result.returncode != 0:
        detail = " ".join(result.stderr.split()) or "no error text"
        raise TmuxError(f"tmux {step} failed: {detail}")
    return result.stdout


def _display(runner: Runner, environ: Mapping[str, str], pane: str, fmt: str) -> str:
    return _tmux(runner, environ, "display-message", "display-message", "-p", "-t", pane, fmt).strip()


def _osascript(runner: Runner, script: str, *argv: str) -> Result:
    return runner(["osascript", "-", *argv], script)


def window_alive(
    window_id: str,
    *,
    environ: Mapping[str, str] = os.environ,
    runner: Runner | None = None,
) -> bool | None:
    result = _tmux_status(runner or default_runner, environ, "list-windows", "-a", "-F", "#{window_id}")
    if result.returncode == TMUX_MISSING:
        return None
    if result.returncode != 0:
        return False
    return window_id in result.stdout.split()


def close_pane_later(
    pane: str,
    *,
    delay: int,
    environ: Mapping[str, str] = os.environ,
    runner: Runner | None = None,
) -> None:
    _tmux(runner or default_runner, environ, "run-shell kill-pane",
          "run-shell", "-b", "-d", str(delay), "-C", f"kill-pane -t {pane}")


def pane_of_window(
    window_id: str,
    *,
    environ: Mapping[str, str] = os.environ,
    runner: Runner | None = None,
) -> str | None:
    result = _tmux_status(runner or default_runner, environ, "display-message", "-p", "-t", window_id, "#{pane_id}")
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


PANE_ENV = "TMUX_PANE"
PANE = re.compile(r"%[0-9]+")
NOT_IN_WINDOW = "not in a tmux window"


class WindowError(TmuxError):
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
    result = (runner or default_runner)(tmux_argv(environ, args), None)
    if result.returncode != 0:
        detail = " ".join(result.stderr.split()) or "no error text"
        raise WindowError(f"tmux {step} failed: {detail}")
    return result


def where(environ: Mapping[str, str], runner: Runner | None = None) -> Where:
    pane = _pane(environ)
    text = _run(environ, runner, "display-message", [
        "display-message", "-p", "-t", pane, "#{session_name}\t#{window_id}\t#{window_name}",
    ]).stdout.rstrip("\n")
    parts = text.split("\t")
    if len(parts) != 3 or not WINDOW_ID.fullmatch(parts[1]):
        raise WindowError(f"tmux did not name the window of pane {pane}")
    return Where(*parts)
