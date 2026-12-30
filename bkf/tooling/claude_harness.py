from __future__ import annotations

import copy
import json
import os
import pathlib
import re
import sys

REPOSITORY = pathlib.Path(__file__).resolve().parents[2]
SYSTEM_PROMPT_PATH = REPOSITORY / "bkfhand" / "system.md"
SHELL_PATH = REPOSITORY / "bkfhand" / "shell.sh"
INDEX_HEADING = "<skills>\nInstructions kept for particular kinds of task, one file each. Read the file when your task matches its description."
BASE_SETTINGS = {
    "includeGitInstructions": False,
    "attribution": {"commit": "", "pr": ""},
    # ext: BASH_MAX_OUTPUT_LENGTH does not move this limit
    "bashOutputMaxChars": 50000,
}
UNIT_TOOLS = ("Bash", "Read", "TaskStop")
# ext: with ToolSearch, Claude Code loads SendMessage only when needed, about 1k tokens a session instead of 2.8k
TOOLS = (*UNIT_TOOLS, "SendMessage", "ListAgents", "ToolSearch")
SESSION_ENV = "CLAUDE_CODE_SESSION_ID"
PROCESS_ENV = "BKFHAND_PID"
# ext: transcripts on disk keep every prompt bkfhand has had
OPENINGS = (
    "You are an agent working with the user toward their goals",
    "You are a coding agent. You run inside a minimal framework",
)
# ext: Claude Code's own prompt can open with the same words, after a newline
TOOLS_PARAGRAPH = re.compile(r"\n\nTools?: Bash, from which you build")
HARNESS_ENVIRONMENT = {
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "CLAUDE_ENV_FILE": str(SHELL_PATH),
    "DISABLE_AUTOUPDATER": "1",
    "DISABLE_ERROR_REPORTING": "1",
    "DISABLE_TELEMETRY": "1",
}


class SessionError(Exception):
    pass


def config_directory(environ) -> pathlib.Path:
    configured = environ.get("CLAUDE_CONFIG_DIR")
    return pathlib.Path(configured) if configured else pathlib.Path(environ.get("HOME") or pathlib.Path.home()) / ".claude"


def transcript(session_id: str, directory: pathlib.Path) -> pathlib.Path | None:
    found = directory.glob(f"projects/*/{session_id}.jsonl")
    return max(found, key=lambda path: path.stat().st_mtime, default=None)


def _main_thread_answer(line: bytes) -> dict | None:
    if b'"assistant"' not in line:
        return None
    try:
        entry = json.loads(line)
    except ValueError:
        return None
    if not isinstance(entry, dict) or entry.get("type") != "assistant" or entry.get("isSidechain") is True:
        return None
    message = entry.get("message")
    model = message.get("model") if isinstance(message, dict) else None
    if not isinstance(model, str) or model == "<synthetic>":
        return None
    return {"model": model, "effort": entry.get("effort")}


def session_choice(environ) -> tuple[str, str | None] | None:
    session_id = environ.get(SESSION_ENV)
    if not session_id:
        return None
    directory = config_directory(environ)
    try:
        path = transcript(session_id, directory)
        if path is None:
            raise SessionError(f"session {session_id} has no transcript under {directory / 'projects'}")
        lines = path.read_bytes().splitlines()
    except OSError as error:
        raise SessionError(f"cannot read the transcript of session {session_id}: {error}") from error
    for line in reversed(lines):
        answer = _main_thread_answer(line)
        if answer is not None:
            return answer["model"], answer["effort"]
    raise SessionError(f"the transcript {path} names no model")


def _bkfhand_snapshot(line: bytes) -> bool:
    if b'"prompt_snapshot"' not in line:
        return False
    try:
        entry = json.loads(line)
    except ValueError:
        return False
    attachment = entry.get("attachment") if isinstance(entry, dict) else None
    if not isinstance(attachment, dict) or attachment.get("type") != "prompt_snapshot":
        return False
    blocks = attachment.get("systemPrompt")
    first = blocks[0] if isinstance(blocks, list) and blocks else None
    return isinstance(first, str) and first.startswith(OPENINGS) and TOOLS_PARAGRAPH.search(first) is not None


def is_bkfhand(path: pathlib.Path) -> bool:
    with path.open("rb") as lines:
        return any(_bkfhand_snapshot(line) for line in lines)


def user_plugins() -> list[str]:
    directory = config_directory(os.environ)
    try:
        with open(os.path.join(directory, "settings.json"), "r", encoding="utf-8") as source:
            enabled = json.load(source).get("enabledPlugins")
    except (OSError, ValueError, UnicodeError, AttributeError):
        return []
    return sorted(name for name, on in enabled.items() if on) if isinstance(enabled, dict) else []


def _frontmatter(path: pathlib.Path) -> dict[str, str] | None:
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return None
    meta: dict[str, str] = {}
    if lines and lines[0].strip() == "---":
        for line in lines[1:]:
            if line.strip() == "---":
                break
            key, _, value = line.partition(":")
            meta[key.strip()] = value.strip().strip("\"'")
    return meta


def _skill_paths(root: pathlib.Path) -> list[pathlib.Path]:
    try:
        return sorted(root.glob("*/SKILL.md"))
    except OSError:
        return []


def _skill_index(cwd: pathlib.Path) -> str:
    rows = []
    roots = [pathlib.Path.home() / ".claude" / "skills", cwd / ".claude" / "skills"]
    for root in roots:
        for path in _skill_paths(root):
            meta = _frontmatter(path)
            if meta is None or meta.get("disable-model-invocation", "").lower() == "true":
                continue
            rows.append(f"- {meta.get('name') or path.parent.name}: {meta.get('description', '')} ({path})")
    if not rows:
        return ""
    return f"{INDEX_HEADING}\n" + "\n".join(rows) + "\n</skills>"


def system_prompt(cwd) -> str:
    text = SYSTEM_PROMPT_PATH.read_text(encoding="utf-8").rstrip("\n")
    return f"{text}\n\n{_skill_index(pathlib.Path(cwd))}"


def _merge(base: dict, extra: dict) -> dict:
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


def arguments(cwd, extra_settings: dict | None = None, *, unit: bool = False) -> list[str]:
    settings = copy.deepcopy(BASE_SETTINGS)
    plugins = user_plugins()
    if plugins:
        settings["enabledPlugins"] = {name: False for name in plugins}
    if unit:
        settings["crossSessionInbound"] = "refuse"
    _merge(settings, extra_settings or {})
    return [
        "--system-prompt", system_prompt(cwd),
        "--tools", ",".join(UNIT_TOOLS if unit else TOOLS),
        "--strict-mcp-config",
        "--settings", json.dumps(settings),
    ]


def environment(base) -> dict:
    return {**base, **HARNESS_ENVIRONMENT}


def main(argv: list[str] | None = None) -> int:
    extra = list(sys.argv[1:] if argv is None else argv)
    command = ["claude", *arguments(pathlib.Path.cwd()), *extra]
    try:
        os.execvpe("claude", command, {**environment(os.environ), PROCESS_ENV: str(os.getpid())})
    except FileNotFoundError:
        sys.stderr.write("bkf hand: claude is not on PATH\n")
        return 127
    return 0
