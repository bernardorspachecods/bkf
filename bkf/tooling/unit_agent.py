from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

import check_broker
import claude_harness
from unit_errors import RunError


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


@dataclass(frozen=True)
class ToolCall:
    tool: str
    input: str


@dataclass(frozen=True)
class Refusal:
    reason: str
    call: ToolCall | None = None
    next_call: ToolCall | None = None


@dataclass(frozen=True)
class CacheState:
    context: int
    lifetime: int | None
    last_event: float | None


def _tool_call(tool, parameters) -> ToolCall:
    rest = dict(parameters) if isinstance(parameters, dict) else {}
    rest.pop("description", None)
    parts = [str(rest.pop(key)) for key in ("command", "CommandLine") if key in rest]
    if rest:
        parts.append(json.dumps(rest, ensure_ascii=False))
    return ToolCall(str(tool), "\n".join(parts))


def _refusals(calls) -> list[Refusal]:
    found = []
    for position, (turn, call, reason) in enumerate(calls):
        if reason is None:
            continue
        after = next((later for other, later, _ in calls[position + 1:] if other != turn), None)
        found.append(Refusal(reason, call, after))
    return found


class Backend:
    executable: str | None = None
    host_launch: bool = False

    def command(self, request: AgentRequest) -> tuple[list[str], bool]:
        raise NotImplementedError

    def environment(self, base) -> dict:
        return base

    def session_id(self, events_path) -> Optional[str]:
        return None

    def started(self, events_path) -> bool:
        return True

    def quota_text(self, events_path) -> Optional[str]:
        return None

    def finish(self, events_path, last_message_path):
        pass

    def compactions(self, events_path) -> list[Optional[int]]:
        return []

    def denials(self, events_path, stderr_path) -> list[Refusal]:
        return []

    def cache_state(self, events_path) -> Optional[CacheState]:
        return None


def _events(events_path, marker):
    try:
        with open(events_path, "r", encoding="utf-8", errors="replace") as events:
            for line in events:
                if marker not in line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict):
                    yield event
    except OSError:
        return


def _moment(event) -> Optional[float]:
    text = event.get("timestamp") or event.get("written_at")
    if not isinstance(text, str):
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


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

    def compactions(self, events_path) -> list[Optional[int]]:
        steps = set()
        for event in _events(events_path, '"checkpoint"'):
            step = event.get("step_update")
            if event.get("event") == "step_update" and isinstance(step, dict) and step.get("step_type") == "checkpoint":
                steps.add(step.get("step_index"))
        return [None] * len(steps)

    def denials(self, events_path, stderr_path) -> list[Refusal]:
        turn = 0
        steps = {}
        for event in _events(events_path, '"step_update"'):
            step = event.get("step_update")
            if event.get("event") != "step_update" or not isinstance(step, dict):
                continue
            if step.get("step_type") == "agent_response":
                turn = step.get("step_index")
            elif step.get("step_type") == "tool":
                index = step.get("step_index")
                issued_in = steps[index][0] if index in steps else turn
                info = step.get("tool_info") or {}
                reason = (info.get("error") or {}).get("message", "")
                steps[index] = (
                    issued_in,
                    _tool_call(step.get("tool_name"), info.get("parameters")),
                    reason if reason.startswith("tool call denied by") else None,
                )
        return _refusals(list(steps.values()))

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

    def denials(self, events_path, stderr_path) -> list[Refusal]:
        try:
            log = Path(stderr_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        return [Refusal(match.group(1).strip()) for match in _CODEX_REFUSAL.finditer(log)]


_CODEX_REFUSAL = re.compile(
    r"^\d{4}-\d\d-\d\dT\S+ +ERROR codex_core::tools::router: error=(Command blocked by PreToolUse hook:.*?)"
    r"(?=^\d{4}-\d\d-\d\dT|\Z)",
    re.MULTILINE | re.DOTALL,
)
_CLAUDE_REFUSED_KINDS = ("permission-rule", "user-rejected")
_CLAUDE_HOOK_ERROR = re.compile(r"PreToolUse:\S+ hook error:")


# ext: git's own layout fixes these names (`git help gitrepository-layout` and the files of an operation in progress)
GIT_STATE_NAMES = (
    "HEAD", "index", "packed-refs", "config", "config.worktree", "shallow", "commondir", "description",
    "refs", "logs", "hooks", "info", "branches", "remotes", "modules", "worktrees", "common", "reftable", "rr-cache",
    "ORIG_HEAD", "FETCH_HEAD", "MERGE_HEAD", "AUTO_MERGE", "CHERRY_PICK_HEAD", "REVERT_HEAD", "REBASE_HEAD",
    "BISECT_HEAD", "MERGE_MSG", "MERGE_MODE", "MERGE_RR", "MERGE_AUTOSTASH", "SQUASH_MSG", "COMMIT_EDITMSG",
    "TAG_EDITMSG", "BISECT_LOG", "BISECT_START", "BISECT_TERMS", "BISECT_NAMES", "BISECT_EXPECTED_REV",
    "BISECT_ANCESTORS_OK", "BISECT_RUN", "NOTES_MERGE_REF", "NOTES_MERGE_PARTIAL", "NOTES_MERGE_WORKTREE",
    "sequencer", "rebase-merge", "rebase-apply", "gc.pid", "gc.log",
)
GIT_OBJECTS = "objects"


def git_dirs(checkout) -> tuple[str, str]:
    result = subprocess.run(
        ["git", "-C", os.fspath(checkout), "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"],
        capture_output=True, text=True, check=False,
    )
    lines = result.stdout.splitlines()
    if result.returncode != 0 or len(lines) != 2:
        raise RunError(
            f"cannot find the git directories of {checkout} (git rev-parse: {result.stderr.strip() or 'no answer'}): "
            "a unit is launched in a git checkout, so start it in one"
        )
    return os.path.realpath(lines[0]), os.path.realpath(lines[1])


def git_state_paths(checkout) -> list[str]:
    git_dir, common = git_dirs(checkout)
    names = set(GIT_STATE_NAMES) | set(os.listdir(common))
    names |= {name + ".lock" for name in names}
    names.discard(GIT_OBJECTS)
    paths = [os.path.join(common, name) for name in sorted(names)]
    if git_dir != common:
        paths.append(git_dir)
    return paths


def broker_queue_paths() -> list[str]:
    name = check_broker.program_name(os.environ)
    own = os.path.join(os.path.expanduser("~"), f".{name}")
    if name is None or not os.path.exists(os.path.join(own, "machine")):
        return []
    return [os.path.realpath(os.path.join(own, "queue"))]


def claude_sandbox(checkout) -> dict:
    return {"sandbox": {
        "enabled": True,
        "autoAllowBashIfSandboxed": True,
        "allowUnsandboxedCommands": False,
        "filesystem": {"denyWrite": git_state_paths(checkout), "allowWrite": broker_queue_paths()},
    }}


class ClaudeBackend(Backend):
    executable = "claude"
    host_launch = True

    def command(self, request: AgentRequest) -> tuple[list[str], bool]:
        argv = [self.executable, "-p", "--output-format", "stream-json", "--verbose"]
        if request.resume_id:
            argv.extend(["--resume", request.resume_id])
        argv.extend([
            "--model", request.model,
            "--effort", request.effort,
            "--permission-mode", "dontAsk",
            "--allowedTools", ",".join(claude_harness.UNIT_TOOLS),
        ])
        argv.extend(claude_harness.arguments(
            request.directory, extra_settings=claude_sandbox(request.directory), unit=True))
        return argv, True

    def environment(self, base) -> dict:
        return {**claude_harness.environment(base), "CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR": "1"}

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

    def compactions(self, events_path) -> list[Optional[int]]:
        found = []
        for event in _events(events_path, '"compact_boundary"'):
            if event.get("type") != "system" or event.get("subtype") != "compact_boundary":
                continue
            metadata = event.get("compact_metadata")
            before = metadata.get("pre_tokens") if isinstance(metadata, dict) else None
            found.append(before if type(before) is int else None)
        return found

    def cache_state(self, events_path) -> Optional[CacheState]:
        context = lifetime = last_event = None
        for event in _events(events_path, '"type"'):
            moment = _moment(event)
            if moment is not None:
                last_event = moment if last_event is None else max(last_event, moment)
            message = event.get("message")
            if event.get("type") != "assistant" or event.get("parent_tool_use_id") or not isinstance(message, dict):
                continue
            usage = message.get("usage")
            if not isinstance(usage, dict):
                continue
            size = sum(usage.get(key) or 0 for key in
                       ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            if not size:
                continue
            context = size
            created = usage.get("cache_creation") or {}
            if created.get("ephemeral_1h_input_tokens"):
                lifetime = 3600
            elif created.get("ephemeral_5m_input_tokens") and lifetime is None:
                lifetime = 300
        return None if context is None else CacheState(context, lifetime, last_event)

    def denials(self, events_path, stderr_path) -> list[Refusal]:
        calls = {}
        errors = {}
        listed = []
        for event in _events(events_path, '"tool_use'):
            if event.get("type") == "result":
                listed.extend(event.get("permission_denials") or [])
                continue
            message = event.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, list):
                continue
            marked = {
                meta.get("id") for meta in event.get("tool_result_meta") or []
                if meta.get("non_execution_kind") in _CLAUDE_REFUSED_KINDS
            }
            for block in content:
                if block.get("type") == "tool_use":
                    call = _tool_call(block.get("name"), block.get("input"))
                    calls[block.get("id")] = [message.get("id"), call, None]
                elif block.get("type") == "tool_result" and block.get("is_error"):
                    identifier = block.get("tool_use_id")
                    text = block.get("content")
                    if not isinstance(text, str):
                        text = json.dumps(text, ensure_ascii=False)
                    errors[identifier] = text
                    if identifier in calls and (identifier in marked or _CLAUDE_HOOK_ERROR.match(text)):
                        calls[identifier][2] = text
        for entry in listed:
            identifier = entry.get("tool_use_id")
            record = calls.setdefault(
                identifier, [None, _tool_call(entry.get("tool_name"), entry.get("tool_input")), None])
            record[2] = errors.get(identifier, "listed in permission_denials, with no refusal text in the events")
        return _refusals(list(calls.values()))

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


def get_backend(name):
    return BACKENDS.get(name)
