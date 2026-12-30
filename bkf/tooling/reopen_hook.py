from __future__ import annotations

import os
import pathlib
import signal
import subprocess

import claude_harness

REQUEST_ENV = "BKFHAND_REOPEN_FILE"
SHELL_ENV = "BKFHAND_REOPEN_SHELL"


def _parent(pid: int) -> str:
    return subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()


def handle(data: dict, environ=os.environ) -> dict | None:
    claude = environ.get("CLAUDE_PID", "")
    if (data.get("source") != "resume" or environ.get("CLAUDE_CODE_ENTRYPOINT") != "cli"
            or not claude.isdigit() or environ.get(claude_harness.PROCESS_ENV) == claude):
        return None
    if not claude_harness.is_bkfhand(pathlib.Path(data["transcript_path"])):
        return None
    session_id = data["session_id"]
    request, shell = environ.get(REQUEST_ENV), environ.get(SHELL_ENV)
    if request and shell and _parent(int(claude)) == shell:
        pathlib.Path(request).write_bytes(f"{session_id}\0{data['cwd']}\0".encode())
        os.kill(int(claude), signal.SIGTERM)
        return None
    return {"systemMessage": "This is a bkfhand session, opened here as plain Claude Code. "
                             f"To have it as bkfhand, exit and run: bkfhand --resume {session_id}"}
