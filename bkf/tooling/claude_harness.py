from __future__ import annotations

import copy
import json
import os
import pathlib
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
TOOLS = ("Bash", "Read", "TaskStop")
HARNESS_ENVIRONMENT = {
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "CLAUDE_ENV_FILE": str(SHELL_PATH),
    "DISABLE_AUTOUPDATER": "1",
    "DISABLE_ERROR_REPORTING": "1",
    "DISABLE_TELEMETRY": "1",
}


def user_plugins() -> list[str]:
    directory = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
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


def arguments(cwd, extra_settings: dict | None = None) -> list[str]:
    settings = copy.deepcopy(BASE_SETTINGS)
    plugins = user_plugins()
    if plugins:
        settings["enabledPlugins"] = {name: False for name in plugins}
    _merge(settings, extra_settings or {})
    return [
        "--system-prompt", system_prompt(cwd),
        "--tools", ",".join(TOOLS),
        "--strict-mcp-config",
        "--settings", json.dumps(settings),
    ]


def environment(base) -> dict:
    return {**base, **HARNESS_ENVIRONMENT}


def main(argv: list[str] | None = None) -> int:
    extra = list(sys.argv[1:] if argv is None else argv)
    command = ["claude", *arguments(pathlib.Path.cwd()), *extra]
    try:
        os.execvpe("claude", command, environment(os.environ))
    except FileNotFoundError:
        sys.stderr.write("bkf hand: claude is not on PATH\n")
        return 127
    return 0
