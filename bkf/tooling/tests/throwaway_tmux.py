from __future__ import annotations

import functools
import os
import shutil
import subprocess
import unittest
import uuid
from typing import Any, Callable, TypeVar


FORMAT = "#{window_id}\t#{pane_id}"
T = TypeVar("T", bound=Callable[..., Any])


def kill_server(socket: str) -> None:
    """Stop the server of a throwaway socket and delete its socket file, which the stopped server can leave behind."""
    subprocess.run(["tmux", "-L", socket, "kill-server"], capture_output=True, check=False)
    folder = os.path.join(os.environ.get("TMUX_TMPDIR") or "/tmp", f"tmux-{os.getuid()}")
    try:
        os.unlink(os.path.join(folder, socket))
    except OSError:
        pass


@functools.lru_cache(maxsize=None)
def skip_reason() -> str | None:
    if shutil.which("tmux") is None:
        return "tmux is not on PATH"
    socket = f"bkf-probe-{uuid.uuid4().hex[:10]}"
    try:
        started = subprocess.run(["tmux", "-L", socket, "new-session", "-d", "-s", "probe"],
                                 capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"tmux cannot start a server here ({error})"
    finally:
        kill_server(socket)
    if started.returncode != 0:
        detail = (started.stderr or started.stdout).strip() or f"exit {started.returncode}"
        return (f"tmux cannot start a server here ({detail}; for example a sandbox that denies Unix "
                "sockets); the gate runs these tests outside it")
    return None


def requires_tmux_server(test: T) -> T:
    reason = skip_reason()
    return unittest.skipIf(reason is not None, reason or "")(test)


class ThrowawayTmux:
    def __init__(self) -> None:
        self.socket = f"bkf-test-{uuid.uuid4().hex[:10]}"
        self.environ = {"BKF_TMUX_SOCKET": self.socket}

    def run(self, *args: str) -> str:
        return subprocess.run(["tmux", "-L", self.socket, *args], capture_output=True, text=True,
                              check=True).stdout

    def has_session(self, session: str) -> bool:
        return subprocess.run(["tmux", "-L", self.socket, "has-session", "-t", f"={session}"],
                              capture_output=True).returncode == 0

    def new_window(self, directory: str, name: str, session: str = "main") -> tuple[str, str]:
        command = ["-c", directory, "-n", name, "sleep 600"]
        if self.has_session(session):
            out = self.run("new-window", "-d", "-P", "-F", FORMAT, "-t", f"={session}:", *command)
        else:
            out = self.run("new-session", "-d", "-P", "-F", FORMAT, "-s", session, *command)
        window_id, pane = out.strip().split("\t")
        return window_id, pane

    def env_for(self, pane: str, **extra: Any) -> dict[str, str]:
        return {**self.environ, "TMUX_PANE": pane, **{key: str(value) for key, value in extra.items()}}

    def close(self) -> None:
        kill_server(self.socket)
