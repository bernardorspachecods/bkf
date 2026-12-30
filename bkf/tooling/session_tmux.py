from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

import claude_harness
import pane_state


TMUX_MISSING = 127
AGENT_ENV = "CLAUDECODE"
ENTRYPOINT_ENV = "CLAUDE_CODE_ENTRYPOINT"
CALLER_CLOSE_DELAY = 3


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
ITERM_ID = "com.googlecode.iterm2"
ITERM_PLACEMENT_KEY = "AnonymousTmuxWindowsOpenInCurrentWindow"
ITERM_TOPMOST_SESSION_WINDOW = "2"
ITERM_AIM_SCRIPT = f"""on run argv
  set callerPane to item 1 of argv
  tell application id "{ITERM_ID}"
    set frontId to 0
    set frontShowsSession to false
    set siblingAbove to false
    repeat with w in windows
      if not (miniaturized of w) then
        set windowId to id of w
        if frontId is 0 then set frontId to windowId
        set shown to {{}}
        repeat with t in tabs of w
          repeat with s in sessions of t
            set end of shown to (variable of s named "tmuxWindowPane")
          end repeat
        end repeat
        if shown contains callerPane then
          if not siblingAbove then return ""
          if not frontShowsSession then
            set index of window id windowId to 2
            return ""
          end if
          set tabCount to count of tabs of window id windowId
          select window id windowId
          return (frontId as text) & " " & windowId & " " & tabCount
        end if
        repeat with p in shown
          if argv contains (p as text) then
            set siblingAbove to true
            if windowId is frontId then set frontShowsSession to true
          end if
        end repeat
      end if
    end repeat
  end tell
  return ""
end run
"""
ITERM_RESTORE_SCRIPT = f"""on run argv
  set callerId to (item 2 of argv) as integer
  tell application id "{ITERM_ID}"
    repeat 30 times
      if (count of tabs of window id callerId) > ((item 3 of argv) as integer) then exit repeat
      delay 0.1
    end repeat
    if id of current window is callerId then select window id ((item 1 of argv) as integer)
  end tell
end run
"""
ITERM_NEW_WINDOW_SCRIPT = f"""on run argv
  tell application id "{ITERM_ID}"
    create window with default profile command (item 1 of argv)
  end tell
end run
"""
TERMINAL_DO_SCRIPT = """on run argv
  tell application "Terminal" to do script (item 1 of argv)
end run
"""


def default_runner(args: Sequence[str], stdin: str | None = None) -> Result:
    # ext: a tmux server keeps the environment of the call that started it, for every later pane.
    environment = {name: value for name, value in os.environ.items()
                   if name not in (AGENT_ENV, ENTRYPOINT_ENV, claude_harness.SESSION_ENV)}
    try:
        done = subprocess.run(list(args), input=stdin, capture_output=True, text=True, check=False, env=environment)
    except FileNotFoundError:
        return Result(127, "", f"{args[0]} is not installed or not on PATH")
    return Result(done.returncode, done.stdout, done.stderr)


class Caller(NamedTuple):
    pane: str
    session: str
    window_id: str
    in_iterm: bool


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
    session = repo_session_name(repo)
    caller = _caller(runner, environ)
    arguments = _window_arguments(directory, window_name, environment or {}, command)
    if _tmux_status(runner, environ, "has-session", "-t", f"={session}").returncode != 0:
        measure = ["-x", str(size[0]), "-y", str(size[1])] if size is not None else []
        window_id = _tmux(runner, environ, "new-session", "new-session", "-d", "-P", "-F", "#{window_id}",
                          "-s", session, *measure, *arguments).strip()
    else:
        beside = caller is not None and caller.session == session
        place = ["-a", "-t", caller.window_id] if beside else ["-t", f"={session}:"]
        clients = _clients(runner, environ, session)
        if "1" in clients:
            _check_iterm_placement(runner)
        aimed = _aim_iterm(runner, environ, caller) if beside and "1" in clients else []
        try:
            window_id = _tmux(runner, environ, "new-window", "new-window", "-d", "-P", "-F", "#{window_id}",
                              *place, *arguments).strip()
        finally:
            if aimed:
                _osascript(runner, ITERM_RESTORE_SCRIPT, *aimed)
        if clients:
            return Window(session=session, window_id=window_id, needs_attach=False)

    if not attach:
        return Window(session=session, window_id=window_id, needs_attach=True)
    attached = _attach(runner, environ, session, _terminal(environ, caller))
    if not attached:
        print(f"bkf: no terminal shows tmux session {session}; attach with: "
              f"{_attach_command(environ, session, control=False)}", file=sys.stderr)
    return Window(session=session, window_id=window_id, needs_attach=not attached)


def _caller(runner: Runner, environ: Mapping[str, str]) -> Caller | None:
    pane = pane_of(environ)
    if pane is None:
        return None
    here = where(environ, runner)
    return Caller(pane=pane, session=here.session, window_id=here.window_id,
                  in_iterm="1" in _clients(runner, environ, here.session))


def _clients(runner: Runner, environ: Mapping[str, str], session: str) -> list[str]:
    return _tmux(runner, environ, "list-clients", "list-clients", "-t", f"={session}",
                 "-F", "#{client_control_mode}").split()


def _check_iterm_placement(runner: Runner) -> None:
    setting = runner(["defaults", "read", ITERM_ID, ITERM_PLACEMENT_KEY], None)
    if setting.stdout.strip() != ITERM_TOPMOST_SESSION_WINDOW:
        print("bkf: iTerm opens this tab in whichever window has the focus; to keep it with its repository run: "
              f"defaults write {ITERM_ID} {ITERM_PLACEMENT_KEY} -int {ITERM_TOPMOST_SESSION_WINDOW}",
              file=sys.stderr)


def _aim_iterm(runner: Runner, environ: Mapping[str, str], caller: Caller) -> list[str]:
    panes = _tmux(runner, environ, "list-panes", "list-panes", "-s", "-t", f"={caller.session}",
                  "-F", "#{pane_id}").split()
    aimed = _osascript(runner, ITERM_AIM_SCRIPT,
                       *(pane.removeprefix("%") for pane in (caller.pane, *panes)))
    if aimed.returncode != 0:
        print("bkf: the tab may open in another window of this repository, iTerm did not raise the caller's: "
              + " ".join(aimed.stderr.split()), file=sys.stderr)
    return aimed.stdout.split()


def _terminal(environ: Mapping[str, str], caller: Caller | None) -> str | None:
    if caller is None:
        return environ.get("TERM_PROGRAM")
    return "iTerm.app" if caller.in_iterm else None


def _attach(runner: Runner, environ: Mapping[str, str], session: str, terminal: str | None) -> bool:
    if terminal == "iTerm.app":
        script, control = ITERM_NEW_WINDOW_SCRIPT, True
    elif terminal == "Apple_Terminal":
        script, control = TERMINAL_DO_SCRIPT, False
    else:
        return False
    command = _attach_command(environ, session, control=control)
    return _osascript(runner, script, command).returncode == 0


def _attach_command(environ: Mapping[str, str], session: str, *, control: bool) -> str:
    socket = environ.get("BKF_TMUX_SOCKET")
    parts = [shutil.which("tmux") or "tmux"] if control else ["tmux"]
    parts += (["-L", socket] if socket else []) + (["-CC"] if control else [])
    return " ".join(parts + ["attach", "-t", f"={session}"])


def _window_arguments(directory: str, window_name: str | None, environment: dict[str, str],
                      command: str) -> list[str]:
    args = ["-n", window_name] if window_name else []
    args += ["-c", directory]
    for key in sorted(environment):
        args += ["-e", f"{key}={environment[key]}"]
    return args + [f'{command}; exec "${{SHELL:-/bin/zsh}}" -l']


def repo_session_name(repo: str) -> str:
    folder = Path(repo).name
    slug = re.sub(r"[^a-z0-9]+", "-", folder.lower()).strip("-")
    slug = slug[: SESSION_NAME_LIMIT - 7].rstrip("-") or "repo"
    digest = hashlib.sha1(repo.encode()).hexdigest()[:6]
    return f"{slug}-{digest}"


WINDOW_ID = re.compile(r"@[0-9]+")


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


def close_caller_later(environ: Mapping[str, str]) -> bool:
    pane = pane_state.current_pane(environ)
    if pane is None or not environ.get(AGENT_ENV):
        return False
    # ext: pane ids repeat between servers, so only the one $TMUX names may be asked, never BKF_TMUX_SOCKET's.
    own_server = {name: value for name, value in environ.items() if name != "BKF_TMUX_SOCKET"}
    try:
        close_pane_later(pane[2], delay=CALLER_CLOSE_DELAY, environ=own_server)
    except TmuxError:
        return False
    return True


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
