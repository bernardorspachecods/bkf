"""A throwaway tmux server for the tests that need tmux's own behavior, never the user's server.

Its socket name is unique to the test, every call goes through it, and the server is killed by close().
"""

from __future__ import annotations

import subprocess
import uuid
from typing import Any


FORMAT = "#{window_id}\t#{pane_id}"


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
        """Open a window running a sleep in directory; return (window id, pane id)."""
        command = ["-c", directory, "-n", name, "sleep 600"]
        if self.has_session(session):
            out = self.run("new-window", "-d", "-P", "-F", FORMAT, "-t", f"={session}:", *command)
        else:
            out = self.run("new-session", "-d", "-P", "-F", FORMAT, "-s", session, *command)
        window_id, pane = out.strip().split("\t")
        return window_id, pane

    def env_for(self, pane: str, **extra: Any) -> dict[str, str]:
        """The environment a process in pane runs with, as far as the tooling reads it."""
        return {**self.environ, "TMUX_PANE": pane, **{key: str(value) for key, value in extra.items()}}

    def close(self) -> None:
        subprocess.run(["tmux", "-L", self.socket, "kill-server"], capture_output=True, check=False)
