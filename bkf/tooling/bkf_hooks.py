"""Preview, install, and report the deterministic agent hooks for Claude Code and Codex."""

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
import context_hook


SCRIPT_NAME = "mode.py"
HOOK_NAMES = ("modes", "orient", "check", "log", "rules", "task", "guard", "audit", "tabname", "sources", "context", "comments")
EDIT_TOOLS = "Edit|Write|NotebookEdit|MultiEdit|apply_patch"
TASK_OWNER = re.compile(r"(^|/)bkf hooks run task$")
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bkf hooks", description=__doc__)
    parser.add_argument("action", choices=("install", "status", "run"))
    parser.add_argument("event", nargs="?", help="with run: the hook event to handle (used by the registered hooks)")
    parser.add_argument("--write", action="store_true", help="apply the install (the default is a preview)")
    parser.add_argument("--only", choices=HOOK_NAMES, help="act on one hook group instead of all of them")
    parser.add_argument("--home", type=Path, help="home directory to act on (defaults to the real one)")
    parser.add_argument("--context-warn", type=int, metavar="PCT", help="context warning threshold (1–99)")
    parser.add_argument("--context-compact", type=int, metavar="PCT", help="context compaction threshold (1–99)")
    parser.add_argument("--context-window", type=int, metavar="TOKENS", help="context window size (at least 1000)")
    return parser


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
        Registration("guard", "PreToolUse", "Read|Bash|Monitor|Agent", f"{bkf_command(home)} hooks run guard", re.compile(r"(^|/)bkf hooks run guard$")),
        Registration("orient", "SessionStart", None, f"{bkf_command(home)} orient", orient_owner),
        Registration("rules", "SessionStart", None, f"{bkf_command(home)} hooks run rules", re.compile(r"(^|/)bkf hooks run rules$")),
        Registration("task", "SessionStart", None, f"{bkf_command(home)} hooks run task", re.compile(r"(^|/)bkf hooks run task$")),
        Registration("check", "SessionStart", None, f"{bkf_command(home)} hooks run snapshot", re.compile(r"(^|/)bkf hooks run snapshot$")),
        Registration("check", "PostToolUse", EDIT_TOOLS, f"{bkf_command(home)} hooks run record", re.compile(r"(^|/)bkf hooks run record$")),
        Registration("comments", "PostToolUse", EDIT_TOOLS, f"{bkf_command(home)} hooks run comments", re.compile(r"(^|/)bkf hooks run comments$")),
        Registration("check", "Stop", None, f"{bkf_command(home)} hooks run stop", re.compile(r"(^|/)bkf hooks run stop$"), 60),
        Registration("log", "UserPromptSubmit", None, f"{bkf_command(home)} hooks run log", re.compile(r"(^|/)bkf hooks run log$")),
        Registration("audit", "UserPromptSubmit", None, f"{bkf_command(home)} hooks run audit", re.compile(r"(^|/)bkf hooks run audit$"), 60),
        Registration("check", "UserPromptSubmit", None, f"{bkf_command(home)} hooks run warnings", re.compile(r"(^|/)bkf hooks run warnings$")),
        Registration("log", "Stop", None, f"{bkf_command(home)} hooks run last", re.compile(r"(^|/)bkf hooks run last$")),
    ]
    tabname = f"{bkf_command(home)} hooks run tabname"
    tabname_owner = re.compile(r"(^|/)bkf hooks run tabname$")
    wanted += [Registration("tabname", event, None, tabname, tabname_owner) for event in ("SessionStart", "UserPromptSubmit", "Stop")]
    task = f"{bkf_command(home)} hooks run task"
    task_owner = TASK_OWNER
    wanted += [Registration("task", event, None, task, task_owner) for event in ("UserPromptSubmit", "Stop", "PostToolUse")]
    wanted.append(Registration("task", "SessionEnd", None, task, task_owner, claude_only=True))
    sources = f"{bkf_command(home)} hooks run sources"
    sources_owner = re.compile(r"(^|/)bkf hooks run sources$")
    for event in ("PreToolUse", "PostToolUse", "PostToolUseFailure", "Stop", "SubagentStop"):
        matcher = "WebFetch|WebSearch" if event in ("PreToolUse", "PostToolUse") else None
        if event == "PostToolUseFailure":
            matcher = "WebFetch"
        timeout = 60 if event == "PostToolUse" else TIMEOUT
        wanted.append(Registration("sources", event, matcher, sources, sources_owner, timeout, claude_only=True))
    context = f"{bkf_command(home)} hooks run context"
    context_owner = re.compile(r"(^|/)bkf hooks run context$")
    for event in ("PostToolUse", "UserPromptSubmit", "SessionStart"):
        wanted.append(Registration("context", event, None, context, context_owner, claude_only=True))
    return [item for item in wanted if only in (None, item.hook)]


def load_config(path: Path) -> dict:
    if not path.exists():
        return {}
    config = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError(f"{path} does not hold a JSON object")
    return config


def find_group(config: dict, registration: Registration) -> tuple[dict, dict] | None:
    for group in config.get("hooks", {}).get(registration.event, []):
        for entry in group.get("hooks", []):
            if entry.get("type") == "command" and registration.owns.search(entry.get("command", "")):
                return group, entry
    return None


def find_hook(config: dict, registration: Registration) -> dict | None:
    found = find_group(config, registration)
    return found[1] if found else None


def state_of(config: dict, registration: Registration) -> str:
    found = find_group(config, registration)
    if found is None:
        return "missing"
    group, entry = found
    same = entry["command"] == registration.command and group.get("matcher") == registration.matcher
    return "ok" if same else "differs"


def apply_registration(config: dict, registration: Registration) -> None:
    found = find_group(config, registration)
    if found is not None:
        group, entry = found
        entry["command"] = registration.command
        if group.get("matcher") == registration.matcher:
            return
        if len(group["hooks"]) == 1:
            if registration.matcher is None:
                group.pop("matcher", None)
            else:
                group["matcher"] = registration.matcher
            return
        group["hooks"].remove(entry)
        _append_group(config, registration, entry)
        return
    entry = {"type": "command", "command": registration.command, "timeout": registration.timeout}
    _append_group(config, registration, entry)


def _remove_stale_task_entries(config: dict, target: Target, wanted_events: set[str], lines: list[str]) -> bool:
    hooks = config.get("hooks")
    if not isinstance(hooks, dict):
        return False
    removed = False
    for event in list(hooks):
        groups = hooks[event]
        if event in wanted_events or not isinstance(groups, list):
            continue
        event_removed = False
        for group in list(groups):
            entries = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(entries, list):
                continue
            group_removed = False
            for entry in list(entries):
                if not isinstance(entry, dict) or entry.get("type") != "command":
                    continue
                command = entry.get("command", "")
                if not isinstance(command, str) or not TASK_OWNER.search(command):
                    continue
                entries.remove(entry)
                lines.append(f"{'remove':<8} {target.name:<7} {event:<17} {command}")
                group_removed = True
            if group_removed and not entries:
                groups.remove(group)
            event_removed |= group_removed
        if event_removed and not groups:
            del hooks[event]
        removed |= event_removed
    return removed


def _append_group(config: dict, registration: Registration, entry: dict) -> None:
    group: dict = {"hooks": [entry]}
    if registration.matcher is not None:
        group = {"matcher": registration.matcher, **group}
    config.setdefault("hooks", {}).setdefault(registration.event, []).append(group)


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


def run_rules(home: Path) -> int:
    try:
        content = rules_file(home).read_text(encoding="utf-8")
    except FileNotFoundError:
        return 0
    content = select_rules(content, bool(os.environ.get(DELEGATED_VARIABLE)))
    if not content:
        return 0
    if len(content) <= RULES_LIMIT:
        sys.stdout.write(content)
        return 0
    boundary = content.rfind("\n", 0, RULES_LIMIT)
    prefix = content[:boundary + 1] if boundary >= 0 else ""
    sys.stdout.write(prefix)
    if prefix and not prefix.endswith(("\n", "\r")):
        sys.stdout.write("\n")
    sys.stdout.write("... rules.md truncated\n")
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
    if registration.hook == "modes":
        probe_input = json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "bkf-probe", "prompt": "probe"})
    elif registration.hook in ("orient", "rules", "task"):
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

    if registration.hook in {"check", "log", "guard", "audit", "tabname", "sources", "context", "comments"}:
        if result.stdout.strip() != '{"probe":"ok"}':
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
        registrations_for_target = [item for item in wanted if not item.claude_only or target.name == "claude"]
        if not registrations_for_target:
            continue
        path = target.config_path(home)
        if not (home / target.directory).is_dir():
            lines.append(f"skipped  {target.name}  {home / target.directory} not found")
            continue
        config = load_config(path)
        changed = False
        for registration in registrations_for_target:
            state = state_of(config, registration)
            entry = find_hook(config, registration)
            reason = _probe_command(entry["command"], registration, home) if probe and entry is not None else None
            if reason is not None:
                state = "broken"
            current &= state == "ok"
            line_command = entry["command"] if entry is not None else registration.command
            suffix = f" ({reason})" if reason is not None else ""
            lines.append(f"{state:<8} {target.name:<7} {registration.event:<17} {line_command}{suffix}")
            if state != "ok":
                apply_registration(config, registration)
                changed = True
        if only in (None, "task"):
            wanted_task_events = {item.event for item in registrations_for_target if item.hook == "task"}
            stale = _remove_stale_task_entries(config, target, wanted_task_events, lines)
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
    args = build_parser().parse_args(argv)
    if args.action == "run":
        handler = None
        try:
            if args.event == "rules":
                home = (args.home or Path.home()).expanduser().resolve()
                return run_rules(home)
            if args.event == "task":
                import task_hook

                return task_hook.run()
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
                if args.event != "sources":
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
    return 1 if broken else 0


if __name__ == "__main__":
    raise SystemExit(main())
