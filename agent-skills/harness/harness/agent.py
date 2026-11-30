"""Run an agent backend with a prepared prompt and captured output files."""

import json
import os
import signal
import subprocess
import sys
import threading
import time
from contextlib import nullcontext
from typing import Optional

from .engine.bridge import porteiro
from .gate import gate_commands
from .inject import InjectionError, inject_rules


_LIVE_PROCESSES = set()

# Set in the environment of every agent the harness starts, so a session-start hook can tell a delegated agent from a chat.
DELEGATED_VARIABLE = "BKF_DELEGATED"

# Removed from the environment of every agent: a delegated agent is never the session of the caller's window, so
# its hooks and its bkf merge calls cannot reach the caller's task (the tmux window names the task).
TMUX_VARIABLES = ("TMUX", "TMUX_PANE")

# Returned by run_agent for an agent that wrote nothing for the stall timeout and was ended (the exit code of a timeout).
STALLED_EXIT = 124
_DEFAULT_STALL_SECONDS = 1200.0

# Set while a handled signal is cleaning up, so an agent that was starting in a worker thread ends too.
stopping = threading.Event()


def terminate_children(grace=2.0):
    """Terminate and reap every agent process currently owned by this module."""
    processes = list(_LIVE_PROCESSES)
    for process in processes:
        if process.poll() is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
    deadline = time.monotonic() + grace
    for process in processes:
        remaining = max(0.0, deadline - time.monotonic())
        try:
            process.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            process.wait()
        finally:
            _LIVE_PROCESSES.discard(process)


def stall_seconds(environ=None):
    """The silence that ends an agent, from HARNESS_AGENT_STALL_TIMEOUT in seconds; 0 turns it off."""
    environment = os.environ if environ is None else environ
    try:
        value = float(environment.get("HARNESS_AGENT_STALL_TIMEOUT", _DEFAULT_STALL_SECONDS))
    except ValueError:
        return _DEFAULT_STALL_SECONDS
    return value if value >= 0 else _DEFAULT_STALL_SECONDS


def _activity(paths):
    total = 0
    for path in paths:
        try:
            total += os.path.getsize(path)
        except OSError:
            pass
    return total


def _wait(process, watched, stall):
    """Wait for the agent; end it when the files it writes stay the same size for `stall` seconds.

    Returns (status, stalled). The size of the events and stderr files is the sign of life: both backends
    write an event per message or tool call, so a stretch with none is an agent waiting on something that
    will not come (a login, a dead connection), not one that is slow. A tool the agent started keeps running
    only until the process ends.
    """
    if stall <= 0:
        return process.wait(), False
    poll = min(5.0, stall / 2)
    seen = _activity(watched)
    moved = time.monotonic()
    while True:
        try:
            return process.wait(timeout=poll), False
        except subprocess.TimeoutExpired:
            pass
        now = _activity(watched)
        if now != seen:
            seen, moved = now, time.monotonic()
        elif time.monotonic() - moved >= stall:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            return STALLED_EXIT, True


class Backend:
    """Base class for agent command argument builders."""

    executable = None

    def arguments(self, directory, model, effort, sandbox, tier, last_message, web=False,
                  resume_id=None, track=False):
        raise NotImplementedError

    def session_id(self, events_path) -> Optional[str]:
        """The id a later run can resume this agent's conversation by, read from its events; None when it has none."""
        return None

    def started(self, events_path) -> bool:
        """Whether the agent began a conversation turn: a resume of a session that does not exist never does."""
        return True

    def quota_text(self, events_path) -> Optional[str]:
        return None

    def finish(self, events_path, last_message_path):
        """Called after the agent exits; a backend that does not write the last message itself does it here."""


def _is_error_event(line):
    """False for a typed event that is not a failure: the phrase there is quoted text, such as a file the agent printed."""
    try:
        event = json.loads(line)
    except ValueError:
        return True
    if not isinstance(event, dict) or "type" not in event:
        return True
    return event["type"] in ("turn.failed", "error")


class CodexBackend(Backend):
    """Build the Codex CLI arguments used by scripts/lib.sh."""

    executable = "codex"

    def arguments(self, directory, model, effort, sandbox, tier, last_message, web=False,
                  resume_id=None, track=False):
        command = ["exec"]
        if tier:
            command.extend(["-c", 'service_tier="{0}"'.format(tier)])
        if resume_id:
            # `codex exec resume` takes neither -C nor -s: the folder is the process's (the caller starts the
            # agent there) and the sandbox goes through the configuration.
            command.extend(
                [
                    "resume",
                    "--skip-git-repo-check",
                    "-m",
                    model,
                    "-c",
                    'model_reasoning_effort="{0}"'.format(effort),
                    "-c",
                    'sandbox_mode="{0}"'.format(sandbox),
                    "--json",
                    "-o",
                    last_message,
                    resume_id,
                    "-",
                ]
            )
            return command
        command.extend(
            [
                "--skip-git-repo-check",
                "-C",
                directory,
                "-m",
                model,
                "-c",
                'model_reasoning_effort="{0}"'.format(effort),
                "-s",
                sandbox,
                "--json",
                "-o",
                last_message,
                "-",
            ]
        )
        return command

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


def _user_plugins():
    """The plugins the user's Claude settings enable; an unreadable settings file enables none."""
    directory = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    try:
        with open(os.path.join(directory, "settings.json"), "r", encoding="utf-8") as source:
            enabled = json.load(source).get("enabledPlugins")
    except (OSError, ValueError, UnicodeError, AttributeError):
        return []
    return sorted(name for name, on in enabled.items() if on) if isinstance(enabled, dict) else []


class ClaudeBackend(Backend):
    """Run `claude -p` with the prompt on stdin and the stream of events on stdout.

    The Codex sandbox names map to permissions: `workspace-write` allows Write and Edit only under the
    working directory (path rules) and Bash inside Claude's sandbox, which confines its writes to the
    working directory and the temporary folders (checked with a Haiku model outside /tmp: a redirect
    to ../ was refused); any other sandbox, `read-only` included, allows only Read, Glob and Grep.
    A tool outside the list is denied, never asked (`dontAsk`), so a run never waits for an answer.
    Because no plugin or MCP tool can be on that list, the agent starts without the user's plugins and MCP servers:
    their tools, skills and session-start context only cost tokens (about 15K per new agent with Vercel on).
    """

    executable = "claude"

    def arguments(self, directory, model, effort, sandbox, tier, last_message, web=False,
                  resume_id=None, track=False):
        command = ["-p", "--output-format", "stream-json", "--verbose"]
        if resume_id:
            command.extend(["--resume", resume_id])
        elif not track:
            command.append("--no-session-persistence")
        command.extend(["--model", model, "--effort", effort, "--permission-mode", "dontAsk", "--strict-mcp-config"])
        settings = {}
        plugins = _user_plugins()
        if plugins:
            settings["enabledPlugins"] = {name: False for name in plugins}
        if sandbox == "workspace-write":
            settings.update(_CLAUDE_SANDBOX)
            tools = "Read,Glob,Grep,Write(./**),Edit(./**),Bash"
        else:
            tools = "Read,Glob,Grep"
        if web:
            tools += ",WebFetch,WebSearch"
        if settings:
            command.extend(["--settings", json.dumps(settings)])
        command.extend(["--allowedTools", tools])
        return command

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
        """Write the text of the final `result` event as the last message."""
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
        """The reset time of a `rate_limit_event` that is not `allowed`, or the text of a limit error."""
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


BACKENDS = {"codex": CodexBackend, "claude": ClaudeBackend}


def resolve_backend(name):
    """The backend named, else HARNESS_BACKEND, else codex."""
    return name or os.environ.get("HARNESS_BACKEND") or "codex"


def get_backend(name):
    return BACKENDS.get(resolve_backend(name))


def _spawn(command, directory, stdin, stdout, stderr):
    """Start the backend and register it so a handled signal can end it."""

    environment = dict(os.environ, **{DELEGATED_VARIABLE: "1"})
    for name in TMUX_VARIABLES:
        environment.pop(name, None)

    def popen(**extra):
        return subprocess.Popen(
            command, cwd=directory, stdin=stdin, stdout=stdout, stderr=stderr, env=environment, **extra
        )

    if threading.current_thread() is not threading.main_thread():
        # Python runs signal handlers only in the main thread: there is nothing to mask here,
        # and preexec_fn is not safe where other threads run.
        process = popen()
        _LIVE_PROCESSES.add(process)
        if stopping.is_set():
            process.terminate()
        return process

    # A signal between the start and the registration would leave the agent running,
    # so the handled signals wait until it is registered; the agent itself must not inherit that.
    handled_signals = {signal.SIGTERM, signal.SIGINT, signal.SIGHUP}
    previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, handled_signals)
    try:
        process = popen(
            preexec_fn=lambda: signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
        )
        _LIVE_PROCESSES.add(process)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
    return process


def run_agent(
    directory,
    prompt_file,
    out_prefix,
    model,
    effort,
    sandbox="workspace-write",
    tier=None,
    backend=None,
    web=False,
    bridge_base_file=None,
    bridge_log=None,
    bridge_unit=None,
    bridge_receipt_dir=None,
    bridge_gate_brief=None,
    resume_id=None,
    track=False,
):
    """Inject prompt rules, run a backend in the foreground, and return its status.

    ``resume_id`` continues that conversation with the prompt as its next message; ``track`` keeps the conversation
    on disk so a later run can resume it (Codex always does, Claude only when asked).

    With ``bridge_base_file``, ``bridge_receipt_dir`` lets the agent's ``ponte gate`` write the gate receipt there,
    and ``bridge_gate_brief`` names the brief whose gate fences are the commands that gate runs.
    """
    backend_class = get_backend(backend)
    if backend_class is None:
        print("backend not implemented: {0}".format(resolve_backend(backend)), file=sys.stderr)
        return 2

    try:
        inject_rules(prompt_file)
    except InjectionError as error:
        print(str(error), file=sys.stderr)
        return 1
    except OSError as error:
        print(str(error), file=sys.stderr)
        return 1

    events_path = out_prefix + ".events.jsonl"
    stderr_path = out_prefix + ".stderr.log"
    last_message_path = out_prefix + ".last-message.md"
    command = [backend_class.executable] + backend_class().arguments(
        directory, model, effort, sandbox, tier, last_message_path, web, resume_id, track
    )
    if bridge_base_file is not None:
        try:
            commands = gate_commands([bridge_gate_brief]) if bridge_gate_brief is not None else []
        except OSError as error:
            print("harness: {0}".format(error), file=sys.stderr)
            return 2
        bridge_context = porteiro(
            directory, bridge_unit, bridge_base_file, commands, bridge_log, receipt_dir=bridge_receipt_dir
        )
    else:
        bridge_context = nullcontext()
    try:
        with bridge_context:
            with open(prompt_file, "rb") as prompt, open(events_path, "wb") as events, open(
                stderr_path, "wb"
            ) as errors:
                process = _spawn(command, directory, prompt, events, errors)
                try:
                    status, stalled = _wait(process, (events_path, stderr_path), stall_seconds())
                finally:
                    _LIVE_PROCESSES.discard(process)
                if stalled:
                    print(
                        "harness: the agent wrote nothing for {0:g}s and was ended".format(stall_seconds()),
                        file=sys.stderr,
                    )
    except OSError as error:
        print("harness: {0}".format(error), file=sys.stderr)
        return 2
    backend_class().finish(events_path, last_message_path)
    if stalled:
        return STALLED_EXIT
    if status < 0:
        return 128 + -status
    return status
