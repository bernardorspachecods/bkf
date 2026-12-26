"""Preview, install, and report the deterministic agent hooks for Claude Code, Codex, and Antigravity."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import agent_modes
import bkf_help
import context_hook


SCRIPT_NAME = "mode.py"
HOOK_GROUPS = {
    "modes": "the prompt prefixes w: (implement) and t: (talk only); refuses git stash and rebase",
    "orient": "gives agents the documentation map at session start",
    "check": "validates the documents changed in the session before it ends",
    "log": "records an idea (i:) or feedback (f:) prompt",
    "rules": "gives agents your standing instructions, ~/.agent-hooks/rules.md",
    "guard": "stops costly reads, reads of the user's private files and unsafe commands; saves work that a git command would discard",
    "tabname": "names the tmux window after the session",
    "context": "asks for a continuation note before compaction; applies bkf context hold",
    "comments": "tells the agent about disallowed code comments after an edit",
    "merge": "keeps the session's turn in the merge queue while it works",
    "pane": "records the pane state that bkf send checks",
    "prod": "warns when a login or token that an agent could use is open on this Mac",
}
HOOK_NAMES = tuple(HOOK_GROUPS)
HELP_NOTES = """to remove the hooks, delete their entries by hand; there is no uninstall.

to recover work that the guard group saved before a git command discarded it
(saved refs are dropped after 30 days; files git ignores are not saved):
  git for-each-ref refs/bkf/trash
  git log -1 --format=%B <ref>           what each parent of the saved commit is
  git branch <name> <sha>                a branch or a detached HEAD
  git restore --source=<sha> -- <path>   uncommitted files; <sha>^2 is what was staged
                                         (a worktree in conflict has no ^2)"""
EDIT_TOOLS = "Edit|Write|NotebookEdit|MultiEdit|apply_patch"
AGY_HOOK_NAME = "bkf"
AGY_GROUPED_EVENTS = frozenset({"PreToolUse", "PostToolUse"})
AGY_EDIT_TOOLS = "edit_file|write_file|write_to_file|replace_file_content|multi_replace_file_content"
AGY_GUARD_TOOLS = "read_file|view_file|run_command|grep_search"
RETIRED_TASK = re.compile(r"(^|/)bkf hooks run task$")
RETIRED_PLACE = re.compile(r"(^|/)bkf hooks run place$")
RETIRED_AUDIT = re.compile(r"(^|/)bkf hooks run audit$")
TIMEOUT = 10
RULES_LIMIT = 4000
INTERACTIVE_PREFIX = "[interactive] "
DELEGATED_VARIABLE = "BKF_DELEGATED"


@dataclass(frozen=True)
class Target:
    name: str
    directory: str
    file: str

    def config_path(self, home: Path) -> Path:
        return home / self.directory / self.file


TARGETS = (
    Target("claude", ".claude", "settings.json"),
    Target("codex", ".codex", "hooks.json"),
    Target("agy", ".gemini", "config/hooks.json"),
)


@dataclass(frozen=True)
class Registration:
    hook: str
    event: str
    matcher: str | None
    command: str
    owns: re.Pattern[str]
    timeout: int = TIMEOUT
    claude_only: bool = False
    targets: tuple[str, ...] | None = None

    def for_target(self, target_name: str) -> bool:
        if self.targets is not None:
            return target_name in self.targets
        if self.claude_only:
            return target_name == "claude"
        return target_name in ("claude", "codex")


ARGUMENTS = {
    "event": {"nargs": "?", "help": "with run: the hook event to handle (used by the registered hooks)"},
    "--write": {"action": "store_true", "help": "apply the install (the default is a preview)"},
    "--only": {"choices": HOOK_NAMES, "help": "act on one hook group instead of all of them"},
    "--home": {"type": Path, "help": "home directory to act on (defaults to the real one)"},
    "--context-warn": {"type": int, "metavar": "PCT", "help": "context warning threshold (1–99)"},
    "--context-compact": {"type": int, "metavar": "PCT", "help": "context compaction threshold (1–99)"},
    "--context-window": {"type": int, "metavar": "TOKENS", "help": "context window size (at least 1000)"},
}
CONTEXT_ARGUMENTS = ("--context-warn", "--context-compact", "--context-window")
ACTIONS = {
    "install": ("preview the hook changes, or apply them with --write",
                ("--write", "--only", "--home", *CONTEXT_ARGUMENTS)),
    "status": ("report each hook's state; exit 1 when one is not current", ("--only", "--home", *CONTEXT_ARGUMENTS)),
    "run": ("handle one hook event; the registered hooks call it", ("event", "--home")),
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bkf hooks", description=__doc__)
    parser.add_argument("action", choices=tuple(ACTIONS))
    for flag, spec in ARGUMENTS.items():
        parser.add_argument(flag, **spec)
    return parser


def build_group_parser() -> argparse.ArgumentParser:
    width = max(map(len, HOOK_GROUPS))
    purposes = "\n".join(f"  {name.ljust(width)}  {purpose}" for name, purpose in HOOK_GROUPS.items())
    group = bkf_help.GroupParser(prog="bkf hooks", description=__doc__,
                                 epilog=f"hook groups:\n{purposes}\n\n{HELP_NOTES}")
    commands = group.add_subparsers(dest="action", required=True)
    for name, (summary, flags) in ACTIONS.items():
        command = commands.add_parser(name, help=summary)
        for flag in flags:
            command.add_argument(flag, **ARGUMENTS[flag])
    return group


def installed_script(home: Path) -> Path:
    return home / ".agent-hooks" / SCRIPT_NAME


def bkf_command(home: Path) -> str:
    found = shutil.which("bkf")
    if found:
        return found
    local = home / ".local" / "bin" / "bkf"
    return str(local) if local.exists() else "bkf"


def registrations(home: Path, only: str | None) -> list[Registration]:
    modes_command = f"python3 {installed_script(home)}"
    modes_owner = re.compile(r"\.agent-hooks/mode\.py$")
    orient_owner = re.compile(r"(^|/)bkf orient$")
    wanted = [
        Registration("modes", "UserPromptSubmit", None, modes_command, modes_owner),
        Registration("modes", "PreToolUse", "*", modes_command, modes_owner),
        Registration("guard", "PreToolUse", "Read|Bash|Grep", f"{bkf_command(home)} hooks run guard", re.compile(r"(^|/)bkf hooks run guard$")),
        Registration("orient", "SessionStart", None, f"{bkf_command(home)} orient", orient_owner),
        Registration("orient", "SubagentStart", None, f"{bkf_command(home)} hooks run orient", re.compile(r"(^|/)bkf hooks run orient$")),
        Registration("rules", "SessionStart", None, f"{bkf_command(home)} hooks run rules", re.compile(r"(^|/)bkf hooks run rules$")),
        Registration("prod", "SessionStart", None, f"{bkf_command(home)} hooks run prod", re.compile(r"(^|/)bkf hooks run prod$"), 60),
        Registration("check", "SessionStart", None, f"{bkf_command(home)} hooks run snapshot", re.compile(r"(^|/)bkf hooks run snapshot$")),
        Registration("check", "PostToolUse", EDIT_TOOLS, f"{bkf_command(home)} hooks run record", re.compile(r"(^|/)bkf hooks run record$")),
        Registration("comments", "PostToolUse", EDIT_TOOLS, f"{bkf_command(home)} hooks run comments", re.compile(r"(^|/)bkf hooks run comments$")),
        Registration("check", "Stop", None, f"{bkf_command(home)} hooks run stop", re.compile(r"(^|/)bkf hooks run stop$"), 60),
        Registration("log", "UserPromptSubmit", None, f"{bkf_command(home)} hooks run log", re.compile(r"(^|/)bkf hooks run log$")),
        Registration("check", "UserPromptSubmit", None, f"{bkf_command(home)} hooks run warnings", re.compile(r"(^|/)bkf hooks run warnings$")),
        Registration("log", "Stop", None, f"{bkf_command(home)} hooks run last", re.compile(r"(^|/)bkf hooks run last$")),
    ]
    tabname = f"{bkf_command(home)} hooks run tabname"
    tabname_owner = re.compile(r"(^|/)bkf hooks run tabname$")
    wanted += [Registration("tabname", event, None, tabname, tabname_owner) for event in ("SessionStart", "UserPromptSubmit", "Stop")]
    merge = f"{bkf_command(home)} hooks run merge"
    merge_owner = re.compile(r"(^|/)bkf hooks run merge$")
    wanted += [Registration("merge", event, None, merge, merge_owner) for event in ("UserPromptSubmit", "Stop", "PostToolUse")]
    context = f"{bkf_command(home)} hooks run context"
    context_owner = re.compile(r"(^|/)bkf hooks run context$")
    for event in ("PostToolUse", "UserPromptSubmit", "SessionStart", "PreCompact"):
        wanted.append(Registration("context", event, None, context, context_owner, claude_only=True))
    pane = f"{bkf_command(home)} hooks run pane"
    pane_owner = re.compile(r"(^|/)bkf hooks run pane$")
    for event in ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "Notification", "SessionEnd"):
        wanted.append(Registration("pane", event, None, pane, pane_owner, claude_only=True))

    bkf = bkf_command(home)
    wanted += [
        Registration("modes", "PreInvocation", None, modes_command, modes_owner, targets=("agy",)),
        Registration("modes", "PreToolUse", "*", modes_command, modes_owner, targets=("agy",)),
        Registration("guard", "PreToolUse", AGY_GUARD_TOOLS, f"{bkf} hooks run guard", re.compile(r"(^|/)bkf hooks run guard$"), targets=("agy",)),
        Registration("orient", "SessionStart", None, f"{bkf} hooks run orient", re.compile(r"(^|/)bkf hooks run orient$"), targets=("agy",)),
        Registration("rules", "SessionStart", None, f"{bkf} hooks run rules", re.compile(r"(^|/)bkf hooks run rules$"), targets=("agy",)),
        Registration("prod", "SessionStart", None, f"{bkf} hooks run prod", re.compile(r"(^|/)bkf hooks run prod$"), 60, targets=("agy",)),
        Registration("check", "SessionStart", None, f"{bkf} hooks run snapshot", re.compile(r"(^|/)bkf hooks run snapshot$"), targets=("agy",)),
        Registration("check", "PostToolUse", AGY_EDIT_TOOLS, f"{bkf} hooks run record", re.compile(r"(^|/)bkf hooks run record$"), targets=("agy",)),
        Registration("check", "Stop", None, f"{bkf} hooks run stop", re.compile(r"(^|/)bkf hooks run stop$"), 60, targets=("agy",)),
        Registration("check", "PreInvocation", None, f"{bkf} hooks run warnings", re.compile(r"(^|/)bkf hooks run warnings$"), targets=("agy",)),
        Registration("comments", "PostToolUse", AGY_EDIT_TOOLS, f"{bkf} hooks run comments", re.compile(r"(^|/)bkf hooks run comments$"), targets=("agy",)),
        Registration("log", "PreInvocation", None, f"{bkf} hooks run log", re.compile(r"(^|/)bkf hooks run log$"), targets=("agy",)),
        Registration("log", "Stop", None, f"{bkf} hooks run last", re.compile(r"(^|/)bkf hooks run last$"), targets=("agy",)),
        Registration("merge", "PreInvocation", None, merge, merge_owner, targets=("agy",)),
        Registration("merge", "Stop", None, merge, merge_owner, targets=("agy",)),
        Registration("merge", "PostToolUse", "*", merge, merge_owner, targets=("agy",)),
        Registration("context", "PreInvocation", None, context, context_owner, targets=("agy",)),
        Registration("pane", "SessionStart", None, f"{bkf} hooks run pane", pane_owner, targets=("agy",)),
        Registration("pane", "PreInvocation", None, f"{bkf} hooks run pane", pane_owner, targets=("agy",)),
        Registration("pane", "PostToolUse", "*", f"{bkf} hooks run pane", pane_owner, targets=("agy",)),
        Registration("pane", "Stop", None, f"{bkf} hooks run pane", pane_owner, targets=("agy",)),
    ]
    return [item for item in wanted if only in (None, item.hook)]


def load_config(path: Path) -> dict:
    if not path.exists():
        return {}
    config = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError(f"{path} does not hold a JSON object")
    return config


def _target_root_key(target_name: str) -> str:
    return AGY_HOOK_NAME if target_name == "agy" else "hooks"


def _is_grouped_event(target_name: str, event: str) -> bool:
    return target_name != "agy" or event in AGY_GROUPED_EVENTS


def find_group(config: dict, registration: Registration, target_name: str = "claude") -> tuple[dict | None, dict] | None:
    root = config.get(_target_root_key(target_name), {})
    if not isinstance(root, dict):
        return None
    items = root.get(registration.event, [])
    if not isinstance(items, list):
        return None
    if not _is_grouped_event(target_name, registration.event):
        for entry in items:
            if isinstance(entry, dict) and entry.get("type") == "command" and registration.owns.search(entry.get("command", "")):
                return None, entry
        return None
    for group in items:
        if not isinstance(group, dict):
            continue
        for entry in group.get("hooks", []):
            if isinstance(entry, dict) and entry.get("type") == "command" and registration.owns.search(entry.get("command", "")):
                return group, entry
    return None


def find_hook(config: dict, registration: Registration, target_name: str = "claude") -> dict | None:
    found = find_group(config, registration, target_name)
    return found[1] if found else None


def state_of(config: dict, registration: Registration, target_name: str = "claude") -> str:
    found = find_group(config, registration, target_name)
    if found is None:
        return "missing"
    group, entry = found
    if group is None:
        return "ok" if entry.get("command") == registration.command else "differs"
    same = entry.get("command") == registration.command and group.get("matcher") == registration.matcher
    return "ok" if same else "differs"


def apply_registration(config: dict, registration: Registration, target_name: str = "claude") -> None:
    found = find_group(config, registration, target_name)
    if found is not None:
        group, entry = found
        entry["command"] = registration.command
        if group is None or group.get("matcher") == registration.matcher:
            return
        if len(group["hooks"]) == 1:
            if registration.matcher is None:
                group.pop("matcher", None)
            else:
                group["matcher"] = registration.matcher
            return
        group["hooks"].remove(entry)
        _append_group(config, registration, entry, target_name)
        return
    entry = {"type": "command", "command": registration.command, "timeout": registration.timeout}
    _append_group(config, registration, entry, target_name)


def _remove_stale_entries(config: dict, target: Target, wanted: list[Registration], only: str | None, lines: list[str]) -> bool:
    hooks = config.get(_target_root_key(target.name))
    if not isinstance(hooks, dict):
        return False
    owners = [item.owns for item in wanted]
    if only is None:
        owners += [RETIRED_TASK, RETIRED_PLACE, RETIRED_AUDIT]
    kept = [item for item in wanted if item.for_target(target.name)]

    def stale(event: str, entry: object) -> bool:
        if not isinstance(entry, dict) or entry.get("type") != "command":
            return False
        command = entry.get("command", "")
        if not isinstance(command, str) or not any(owner.search(command) for owner in owners):
            return False
        return not any(item.event == event and item.owns.search(command) for item in kept)

    removed = False
    for event in list(hooks):
        items = hooks[event]
        if not isinstance(items, list):
            continue
        event_removed = False
        if not _is_grouped_event(target.name, event):
            for entry in list(items):
                if stale(event, entry):
                    items.remove(entry)
                    lines.append(f"{'remove':<8} {target.name:<7} {event:<17} {entry['command']}")
                    event_removed = True
        else:
            for group in list(items):
                entries = group.get("hooks") if isinstance(group, dict) else None
                if not isinstance(entries, list):
                    continue
                group_removed = False
                for entry in list(entries):
                    if stale(event, entry):
                        entries.remove(entry)
                        lines.append(f"{'remove':<8} {target.name:<7} {event:<17} {entry['command']}")
                        group_removed = True
                if group_removed and not entries:
                    items.remove(group)
                event_removed |= group_removed
        if event_removed and not items:
            del hooks[event]
        removed |= event_removed
    return removed


def _append_group(config: dict, registration: Registration, entry: dict, target_name: str = "claude") -> None:
    root_key = _target_root_key(target_name)
    if not _is_grouped_event(target_name, registration.event):
        config.setdefault(root_key, {}).setdefault(registration.event, []).append(entry)
        return
    group: dict = {"hooks": [entry]}
    if registration.matcher is not None:
        group = {"matcher": registration.matcher, **group}
    config.setdefault(root_key, {}).setdefault(registration.event, []).append(group)


def script_state(home: Path) -> str:
    destination = installed_script(home)
    if not destination.exists():
        return "missing"
    source = Path(agent_modes.__file__).read_bytes()
    return "ok" if destination.read_bytes() == source else "differs"


def rules_file(home: Path) -> Path:
    return home / ".agent-hooks" / "rules.md"


def default_rules() -> Path:
    return Path(__file__).with_name("default_rules.txt")


def select_rules(content: str, delegated: bool) -> str:
    lines = []
    for line in content.splitlines(keepends=True):
        if line.startswith(INTERACTIVE_PREFIX):
            if delegated:
                continue
            line = line[len(INTERACTIVE_PREFIX):]
        lines.append(line)
    return "".join(lines)


def _is_antigravity_stdin() -> bool:
    if sys.stdin.isatty():
        return False
    raw = sys.stdin.read().strip()
    if not raw:
        return False
    try:
        payload = json.loads(raw)
    except ValueError:
        return False
    return isinstance(payload, dict) and ("hookEventName" in payload or "conversationId" in payload)


def run_rules(home: Path) -> int:
    agy = _is_antigravity_stdin()
    try:
        content = rules_file(home).read_text(encoding="utf-8")
    except FileNotFoundError:
        if agy:
            print("{}")
        return 0
    content = select_rules(content, bool(os.environ.get(DELEGATED_VARIABLE)))
    if not content:
        if agy:
            print("{}")
        return 0
    if len(content) <= RULES_LIMIT:
        text = content
    else:
        boundary = content.rfind("\n", 0, RULES_LIMIT)
        prefix = content[:boundary + 1] if boundary >= 0 else ""
        if prefix and not prefix.endswith(("\n", "\r")):
            prefix += "\n"
        text = prefix + "... rules.md truncated\n"
    if agy:
        print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": text}}]}, ensure_ascii=False))
    else:
        sys.stdout.write(text)
    return 0


def rules_file_status(home: Path) -> str:
    path = rules_file(home)
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return f"missing  rules   file              {path}"
    except (OSError, UnicodeError):
        return f"exists   rules   file              {path} (size unreadable)"
    return f"exists   rules   file              {path} ({len(content)} characters)"


def write_json(path: Path, config: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".bkf-tmp")
    temporary.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _probe_command(command: str, registration: Registration, home: Path) -> str | None:
    is_agy = registration.targets == ("agy",)
    prints_maps = registration.hook == "orient" and registration.event == "SessionStart" and not is_agy
    if registration.hook == "modes":
        if is_agy:
            probe_input = json.dumps({
                "hookEventName": "PreInvocation",
                "conversationId": "bkf-probe",
                "lastUserInput": "probe",
                "initialNumSteps": 0,
            })
        else:
            probe_input = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "bkf-probe", "prompt": "probe"})
    elif registration.hook in ("rules", "merge") or prints_maps:
        probe_input = ""
    else:
        probe_input = json.dumps({"hook_event_name": "BKFProbe", "probe": True})

    try:
        with tempfile.TemporaryDirectory() as directory:
            env = os.environ.copy()
            env["HOME"] = directory
            env["USERPROFILE"] = directory
            result = subprocess.run(
                command,
                shell=True,
                text=True,
                input=probe_input,
                capture_output=True,
                timeout=TIMEOUT,
                cwd=directory,
                env=env,
            )
    except subprocess.TimeoutExpired:
        return "timed out"
    except OSError as exc:
        return str(exc) or type(exc).__name__

    combined = result.stdout + result.stderr
    if result.returncode != 0:
        return f"exit code {result.returncode}"
    if "Traceback (most recent call last)" in combined:
        return "traceback"
    if "systemMessage" in combined:
        try:
            message = json.loads(result.stdout).get("systemMessage")
        except (ValueError, AttributeError):
            message = None
        return str(message or "systemMessage")

    expect_probe_ok = registration.hook in {"check", "log", "guard", "tabname", "context", "comments", "pane", "prod"} or (
        registration.hook == "orient" and not prints_maps
    )
    if expect_probe_ok:
        if result.stdout.strip() != '{"probe":"ok"}':
            return "no probe answer (stale install?)" if not result.stdout.strip() else "unexpected probe answer"
        if result.stderr:
            return result.stderr.strip().splitlines()[-1]
    elif is_agy and registration.hook == "modes":
        if result.stdout.strip() != "{}":
            return "no probe answer (stale install?)" if not result.stdout.strip() else "unexpected probe answer"
        if result.stderr:
            return result.stderr.strip().splitlines()[-1]
    elif result.stdout or result.stderr:
        return (result.stderr or result.stdout).strip().splitlines()[-1]
    return None


def report(
    home: Path,
    only: str | None,
    *,
    probe: bool = False,
    context_values: dict[str, int] | None = None,
) -> tuple[list[str], list[tuple[Target, Path, dict]], bool]:
    lines: list[str] = []
    pending: list[tuple[Target, Path, dict]] = []
    current = True

    if only in (None, "modes"):
        state = script_state(home)
        current &= state == "ok"
        lines.append(f"{state:<8} script  {installed_script(home)}")

    wanted = registrations(home, only)
    for target in TARGETS:
        registrations_for_target = [item for item in wanted if item.for_target(target.name)]
        if not registrations_for_target:
            continue
        path = target.config_path(home)
        if not (home / target.directory).is_dir():
            lines.append(f"skipped  {target.name}  {home / target.directory} not found")
            continue
        config = load_config(path)
        changed = False
        for registration in registrations_for_target:
            state = state_of(config, registration, target.name)
            entry = find_hook(config, registration, target.name)
            reason = _probe_command(entry["command"], registration, home) if probe and entry is not None else None
            if reason is not None:
                state = "broken"
            current &= state == "ok"
            line_command = entry["command"] if entry is not None else registration.command
            suffix = f" ({reason})" if reason is not None else ""
            lines.append(f"{state:<8} {target.name:<7} {registration.event:<17} {line_command}{suffix}")
            if state != "ok":
                apply_registration(config, registration, target.name)
                changed = True
        stale = _remove_stale_entries(config, target, wanted, only, lines)
        current &= not stale
        changed |= stale
        if target.name == "claude" and context_values is not None:
            expected = {
                "autoCompactEnabled": True,
                "env.CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": str(context_values["compact_percent"]),
                "env.CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(context_values["window_tokens"]),
            }
            for key, value in expected.items():
                if key.startswith("env."):
                    env_key = key[4:]
                    env = config.setdefault("env", {})
                    actual = env.get(env_key)
                    if actual != value:
                        state = "differs"
                        env[env_key] = value
                        changed = True
                    else:
                        state = "ok"
                else:
                    actual = config.get(key)
                    if actual != value:
                        state = "differs"
                        config[key] = value
                        changed = True
                    else:
                        state = "ok"
                current &= state == "ok"
                lines.append(f"{state:<8} claude  setting           {key} = {value}")

        if target.name == "claude" and context_values is not None:
            permissions = config.setdefault("permissions", {})
            allow = permissions.setdefault("allow", [])
            for rule in ("Write(~/.agent-hooks/continue/**)", "Edit(~/.agent-hooks/continue/**)"):
                state = "ok" if rule in allow else "missing"
                if state != "ok":
                    allow.append(rule)
                    changed = True
                current &= state == "ok"
                lines.append(f"{state:<8} claude  permission        {rule}")
        if changed:
            pending.append((target, path, config))
    return lines, pending, current


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else list(argv)
    if arguments in (["-h"], ["--help"]):
        build_group_parser().print_help()
        return 0
    args = build_parser().parse_args(arguments)
    if args.action == "run":
        handler = None
        try:
            if args.event == "rules":
                home = (args.home or Path.home()).expanduser().resolve()
                return run_rules(home)
            if args.event in ("task", "place", "audit"):
                return 0
            import hook_events as handler

            return handler.main([args.event or ""])
        except Exception as exc:
            if handler is not None:
                handler.report_failure(args.event or "unknown", exc)
            else:
                message = " ".join(str(exc).split()) or "no details"
                text = f"bkf hook {args.event or 'unknown'} failed: {type(exc).__name__}: {message}"
                if len(text) > 300:
                    text = text[:299] + "…"
                print(json.dumps({"systemMessage": text}, ensure_ascii=False))
                print(text, file=sys.stderr)
            return 0
    home = (args.home or Path.home()).expanduser().resolve()
    supplied_context = {
        key: value
        for key, value in (
            ("warn_percent", args.context_warn),
            ("compact_percent", args.context_compact),
            ("window_tokens", args.context_window),
        )
        if value is not None
    }
    if supplied_context and args.only not in (None, "context"):
        print("bkf hooks: --context-* options require --only context or all groups", file=sys.stderr)
        return 2
    context_values = context_hook.load_config(home)
    context_values.update(supplied_context)
    if not 1 <= context_values["warn_percent"] <= 99:
        print("bkf hooks: context warn percentage must be between 1 and 99", file=sys.stderr)
        return 2
    if not 1 <= context_values["compact_percent"] <= 99:
        print("bkf hooks: context compact percentage must be between 1 and 99", file=sys.stderr)
        return 2
    if context_values["warn_percent"] >= context_values["compact_percent"]:
        print("bkf hooks: context warn percentage must be below compact percentage", file=sys.stderr)
        return 2
    if context_values["window_tokens"] < 1000:
        print("bkf hooks: context window must be at least 1000 tokens", file=sys.stderr)
        return 2
    try:
        context_installed = args.only in (None, "context")
        lines, pending, current = report(
            home, args.only, probe=args.action == "status",
            context_values=context_values if context_installed else None,
        )
        if args.only in (None, "rules"):
            lines.append(rules_file_status(home))
    except (OSError, ValueError) as exc:
        print(f"bkf hooks: {exc}", file=sys.stderr)
        return 1

    if args.action == "status":
        print("\n".join(lines))
        return 0 if current else 1

    context_path = home / ".agent-hooks" / "context.json"
    context_config_pending = False
    if supplied_context:
        try:
            existing_context = json.loads(context_path.read_text(encoding="utf-8")) if context_path.exists() else {}
            if not isinstance(existing_context, dict):
                existing_context = {}
        except (OSError, UnicodeError, ValueError):
            existing_context = {}
        new_context = dict(existing_context)
        new_context.update(supplied_context)
        context_config_pending = new_context != existing_context
    copy_script = args.only in (None, "modes") and script_state(home) != "ok"
    copy_rules = args.only in (None, "rules") and not rules_file(home).exists()
    changes = bool(pending) or copy_script or copy_rules or context_config_pending
    print("\n".join(lines))
    if not changes:
        print("\nnothing to do")
        if args.action == "install" and args.write:
            try:
                probe_lines, _, _ = report(home, args.only, probe=True, context_values=context_values if context_installed else None)
            except (OSError, ValueError) as exc:
                print(f"bkf hooks: {exc}", file=sys.stderr)
                return 1
            broken = [line for line in probe_lines if line.startswith("broken")]
            if broken:
                print("\n".join(broken))
                return 1
        return 0
    if not args.write:
        print("\npreview only; run with --write to apply")
        return 0

    if copy_script:
        installed_script(home).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(agent_modes.__file__, installed_script(home))
    if copy_rules:
        rules_file(home).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(default_rules(), rules_file(home))
    if context_config_pending:
        write_json(context_path, new_context)
    for _, path, config in pending:
        write_json(path, config)
    print("\napplied")
    try:
        probe_lines, _, _ = report(home, args.only, probe=True, context_values=context_values if context_installed else None)
    except (OSError, ValueError) as exc:
        print(f"bkf hooks: {exc}", file=sys.stderr)
        return 1
    broken = [line for line in probe_lines if line.startswith("broken")]
    if broken:
        print("\n".join(broken))
    if any(target.name == "codex" for target, _, _ in pending):
        print("Codex: run /hooks once to review and trust the new hooks")
    if context_installed and any(target.name == "agy" for target, _, _ in pending):
        expected_override = f"{context_values['compact_percent']}%"
        if os.environ.get("AGY_CLI_AUTO_COMPACT_OVERRIDE") != expected_override:
            print(
                f"Antigravity: set `export AGY_CLI_AUTO_COMPACT_OVERRIDE={expected_override}` "
                "in your shell profile for manual agy sessions (`bkf launch agy` sets it automatically)"
            )
    return 1 if broken else 0


if __name__ == "__main__":
    raise SystemExit(main())
