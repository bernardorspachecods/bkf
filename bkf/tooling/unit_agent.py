from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from claude_harness import user_plugins


STALLED_EXIT = 124
_DEFAULT_STALL_SECONDS = 1200.0


def stall_seconds(environ=None):
    environment = os.environ if environ is None else environ
    try:
        value = float(environment.get("BKF_AGENT_STALL_TIMEOUT", _DEFAULT_STALL_SECONDS))
    except ValueError:
        return _DEFAULT_STALL_SECONDS
    return value if value >= 0 else _DEFAULT_STALL_SECONDS


@dataclass(frozen=True)
class AgentRequest:
    directory: str
    model: str
    effort: str
    sandbox: str
    tier: str | None
    last_message: str
    prompt_text: str
    resume_id: str | None = None
    persist: bool = False


class Backend:
    executable: str | None = None
    default_model: str = ""
    default_effort: str = ""
    host_launch: bool = False

    def command(self, request: AgentRequest) -> tuple[list[str], bool]:
        raise NotImplementedError

    def session_id(self, events_path) -> Optional[str]:
        return None

    def started(self, events_path) -> bool:
        return True

    def quota_text(self, events_path) -> Optional[str]:
        return None

    def finish(self, events_path, last_message_path):
        pass


def _is_error_event(line):
    try:
        event = json.loads(line)
    except ValueError:
        return True
    if not isinstance(event, dict) or "type" not in event:
        return True
    return event["type"] in ("turn.failed", "error")


class AgyBackend(Backend):
    executable = "agy"
    default_model = "gemini-4-hydrogen-medium"
    default_effort = "medium"
    host_launch = True

    def command(self, request: AgentRequest) -> tuple[list[str], bool]:
        argv = [
            self.executable,
            "--output-format",
            "stream-json",
            "--disable-slash-commands",
            "--model",
            request.model,
            "--effort",
            request.effort,
            "--sandbox",
            "--dangerously-skip-permissions",
        ]
        if request.resume_id:
            argv.extend(["--conversation", request.resume_id])
        argv.append(f"--print={request.prompt_text}")
        return argv, False

    def session_id(self, events_path) -> Optional[str]:
        try:
            with open(events_path, "r", encoding="utf-8") as events:
                for line in events:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(event, dict) and event.get("event") == "init":
                        identifier = event.get("conversation_id")
                        return identifier if isinstance(identifier, str) and identifier else None
        except (OSError, UnicodeError):
            return None
        return None

    def started(self, events_path) -> bool:
        return self.session_id(events_path) is not None

    def finish(self, events_path, last_message_path):
        events_file = Path(events_path)
        if not events_file.is_file():
            return
        last_response = None
        for line in events_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if (
                isinstance(event, dict)
                and event.get("event") == "result"
                and isinstance(event.get("result"), dict)
                and event["result"].get("status") == "SUCCESS"
                and isinstance(event["result"].get("response"), str)
            ):
                last_response = event["result"]["response"]
        if last_response is not None:
            Path(last_message_path).write_text(last_response, encoding="utf-8")


class CodexBackend(Backend):
    executable = "codex"
    default_model = "gpt-6-luna"
    default_effort = "high"
    host_launch = True

    def command(self, request: AgentRequest) -> tuple[list[str], bool]:
        argv = [self.executable, "exec"]
        if request.tier:
            argv.extend(["-c", 'service_tier="{0}"'.format(request.tier)])
        if request.resume_id:
            argv.extend(
                [
                    "resume",
                    "--skip-git-repo-check",
                    "-m",
                    request.model,
                    "-c",
                    'model_reasoning_effort="{0}"'.format(request.effort),
                    "-c",
                    'sandbox_mode="{0}"'.format(request.sandbox),
                    "--json",
                    "-o",
                    request.last_message,
                    request.resume_id,
                    "-",
                ]
            )
            return argv, True
        argv.extend(
            [
                "--skip-git-repo-check",
                "-C",
                request.directory,
                "-m",
                request.model,
                "-c",
                'model_reasoning_effort="{0}"'.format(request.effort),
                "-s",
                request.sandbox,
                "--json",
                "-o",
                request.last_message,
                "-",
            ]
        )
        return argv, True

    def session_id(self, events_path) -> Optional[str]:
        try:
            with open(events_path, "r", encoding="utf-8") as events:
                for line in events:
                    if '"thread.started"' not in line:
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(event, dict) and event.get("type") == "thread.started" \
                            and isinstance(event.get("thread_id"), str):
                        return event["thread_id"]
        except (OSError, UnicodeError):
            return None
        return None

    def started(self, events_path) -> bool:
        try:
            with open(events_path, "r", encoding="utf-8") as events:
                return any('"turn.started"' in line for line in events)
        except (OSError, UnicodeError):
            return False

    def quota_text(self, events_path) -> Optional[str]:
        try:
            with open(events_path, "r", encoding="utf-8") as events:
                for line in events:
                    if "hit your usage limit" not in line:
                        continue
                    if not _is_error_event(line):
                        continue
                    marker = "try again at "
                    if marker in line:
                        text = line.rsplit(marker, 1)[1]
                    else:
                        marker = '"message":"'
                        text = line.rsplit(marker, 1)[1] if marker in line else line
                    return text.rsplit('"', 1)[0]
        except (OSError, UnicodeError):
            return None
        return None


_CLAUDE_SANDBOX = {"sandbox": {"enabled": True, "autoAllowBashIfSandboxed": True, "allowUnsandboxedCommands": False}}


class ClaudeBackend(Backend):
    executable = "claude"

    def command(self, request: AgentRequest) -> tuple[list[str], bool]:
        argv = [self.executable, "-p", "--output-format", "stream-json", "--verbose"]
        if request.resume_id:
            argv.extend(["--resume", request.resume_id])
        elif not request.persist:
            argv.append("--no-session-persistence")
        argv.extend(["--model", request.model, "--effort", request.effort, "--permission-mode", "dontAsk", "--strict-mcp-config"])
        settings = {}
        plugins = user_plugins()
        if plugins:
            settings["enabledPlugins"] = {name: False for name in plugins}
        if request.sandbox == "workspace-write":
            settings.update(_CLAUDE_SANDBOX)
            tools = "Read,Glob,Grep,Write(./**),Edit(./**),Bash"
        else:
            tools = "Read,Glob,Grep"
        if settings:
            argv.extend(["--settings", json.dumps(settings)])
        argv.extend(["--allowedTools", tools])
        return argv, True

    def session_id(self, events_path) -> Optional[str]:
        try:
            with open(events_path, "r", encoding="utf-8") as events:
                for line in events:
                    if '"session_id"' not in line:
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(event, dict) and isinstance(event.get("session_id"), str):
                        return event["session_id"]
        except (OSError, UnicodeError):
            return None
        return None

    def started(self, events_path) -> bool:
        try:
            with open(events_path, "r", encoding="utf-8") as events:
                return any('"subtype":"init"' in line.replace(" ", "") for line in events)
        except (OSError, UnicodeError):
            return False

    def finish(self, events_path, last_message_path):
        text = None
        try:
            with open(events_path, "r", encoding="utf-8") as events:
                for line in events:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(event, dict) and event.get("type") == "result" and isinstance(event.get("result"), str):
                        text = event["result"]
            if text is not None:
                with open(last_message_path, "w", encoding="utf-8", newline="") as message:
                    message.write(text)
        except (OSError, UnicodeError):
            return

    def quota_text(self, events_path) -> Optional[str]:
        try:
            with open(events_path, "r", encoding="utf-8") as events:
                for line in events:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    if event.get("type") == "rate_limit_event":
                        info = event.get("rate_limit_info")
                        if isinstance(info, dict) and info.get("status") not in (None, "allowed", "allowed_warning"):
                            reset = info.get("resetsAt")
                            if isinstance(reset, (int, float)):
                                moment = time.localtime(reset)
                                return "resets at {0}".format(time.strftime("%Y-%m-%d %H:%M", moment))
                            return "the limit is reached ({0})".format(info.get("status"))
                    if event.get("type") == "result" and event.get("is_error") and isinstance(event.get("result"), str):
                        if "limit" in event["result"].lower():
                            return event["result"].strip()
        except (OSError, UnicodeError):
            return None
        return None


BACKENDS = {"agy": AgyBackend, "codex": CodexBackend, "claude": ClaudeBackend}


def resolve_backend(name):
    return name or os.environ.get("BKF_UNIT_BACKEND") or "codex"


def get_backend(name):
    return BACKENDS.get(resolve_backend(name))
