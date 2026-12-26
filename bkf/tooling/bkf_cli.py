from __future__ import annotations

import importlib
import os
import sys

import git_path


HELP_GROUPS = (
    "after editing documents",
    "after editing code",
    "show the user",
    "close the work",
    "talk to other sessions",
    "delegated work",
    "look up",
    "install and repository setup",
)

OFF_SECTIONS = {
    "check": "check",
    "test": "check",
    "security": "security",
    "comments": "comments",
    "visual": "visual",
    "release": "release",
    "open": "open",
    "prepare": "worktree",
}

PASSTHROUGH = frozenset({"hand"})

RUN_BY_A_PERSON = ("context", "hand", "release", "vault")

COMMANDS = {
    "insights": (
        "bkf_insights",
        "archive Claude Code sessions and typed prompts, and report what repeats",
        "look up",
    ),
    "inventory": (
        "generate_inventory",
        "refresh or check map inventories after adding, removing or re-describing a document",
        "after editing documents",
    ),
    "mv": (
        "bkf_mv",
        "move a tracked file or folder and fix every link to it",
        "after editing documents",
    ),
    "relink": (
        "bkf_relink",
        "fix links after files were moved by hand, as bkf validate reports",
        "after editing documents",
    ),
    "skills": (
        "skills",
        "check the skill packages after changing a skill",
        "after editing documents",
    ),
    "validate": (
        "validate_bundle",
        "check a bundle after editing its documents, maps or links",
        "after editing documents",
    ),
    "comments": (
        "bkf_comments",
        "find the code comments that are not allowed, or delete them with --fix",
        "after editing code",
    ),
    "check": (
        "bkf_check",
        "run the tests and checks the finished work needs (--fast midway)",
        "after editing code",
    ),
    "test": (
        "bkf_test_files",
        "run the test files or named cases you are writing: 'bkf test FILE...' or 'bkf test KIND:CASE...', never a whole suite",
        "after editing code",
    ),
    "security": (
        "bkf_security",
        "look for secrets on disk and unsafe dependencies or workflows (bkf check runs it)",
        "after editing code",
    ),
    "ci": (
        "bkf_ci",
        "choose which machine runs self-hosted CI, in every repository with ci",
        "install and repository setup",
    ),
    "release": (
        "bkf_release",
        "sign and push the release tag of an environment, from your own terminal",
        "install and repository setup",
    ),
    "prod": (
        "bkf_prod",
        "check that an agent cannot reach Production from this Mac",
        "install and repository setup",
    ),
    "vault": (
        "bkf_vault",
        "seal a secret for this repository's vault, see how old its secrets are, or print what sets it up",
        "install and repository setup",
    ),
    "visual": (
        "bkf_visual",
        "screenshot a visible change before (ahead of the first edit) and after, and report it",
        "after editing code",
    ),
    "open": (
        "bkf_open",
        "show or install the app when the user asks; 'bkf open' lists the targets",
        "show the user",
    ),
    "diagram": (
        "bkf_diagram",
        "draw the app's features and how they connect, from features.json; its help says how to write the file",
        "show the user",
    ),
    "orient": (
        "orient",
        "print the session-start orientation again, to re-read the map chain",
        "look up",
    ),
    "search": (
        "search",
        "find where a rule already lives, before writing or moving it",
        "look up",
    ),
    "search-eval": (
        "search_eval",
        "score search modes or heading weights against labeled questions",
        "look up",
    ),
    "log": (
        "log_entry",
        "record an idea or a problem without acting on it now",
        "look up",
    ),
    "upgrade": (
        "bkf_upgrade",
        "migrate bundles when bkf validate says one is behind",
        "install and repository setup",
    ),
    "prune": (
        "bkf_git:prune_main",
        "delete merged branches and their clean worktrees (preview, then --write)",
        "close the work",
    ),
    "context": (
        "context_hook:cli",
        "delay this session's automatic compaction: '! bkf context hold'",
        "install and repository setup",
    ),
    "hooks": (
        "bkf_hooks",
        "install or check the agent hooks, on a new machine or when one seems stale",
        "install and repository setup",
    ),
    "merge": (
        "bkf_merge",
        "land committed work on the target; --close also removes the worktree and branch",
        "close the work",
    ),
    "prepare": (
        "session_prepare",
        "prepare a folder as bkf.json declares, after a failed preparation notice",
        "install and repository setup",
    ),
    "launch": (
        "bkf_launch",
        "open another agent session in tmux, when work moves to a new session",
        "talk to other sessions",
    ),
    "hand": (
        "claude_harness",
        "start an interactive Claude session with the bkfhand harness",
        "talk to other sessions",
    ),
    "plan": (
        "bkf_plan",
        "create, approve and report agentic-work plans, and record their decisions",
        "delegated work",
    ),
    "models": (
        "bkf_models",
        "see or change which models agents use, when choosing one",
        "delegated work",
    ),
    "pace": (
        "bkf_pace",
        "see or change whether delegated work goes ahead of the gates (fast) or waits for each (steady)",
        "delegated work",
    ),
    "send": (
        "bkf_send",
        "send a message to another agent session, to tell or ask it something",
        "talk to other sessions",
    ),
    "unit": (
        "bkf_unit",
        "launch, check and record the units of an agentic-work run, and integrate a wave",
        "delegated work",
    ),
}

HELP_COMMAND = (
    "help",
    "'bkf help <command>' shows its calls and options; 'bkf help <words>' finds one by what it does",
)
HELP_GROUP = "look up"


def _everything() -> list[tuple[str, str, str]]:
    entries = [(name, line, group) for name, (_, line, group) in COMMANDS.items()]
    return [*entries, (*HELP_COMMAND, HELP_GROUP)]


def _off_here() -> dict[str, str]:
    try:
        import json
        import subprocess
        from pathlib import Path

        from bkf_common import DECLARATION_NAME, off_reason

        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=False)
        if top.returncode != 0:
            return {}
        content = json.loads((Path(top.stdout.strip()) / DECLARATION_NAME).read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(content, dict):
        return {}
    reasons: dict[str, str] = {}
    for command, section in OFF_SECTIONS.items():
        try:
            reason = off_reason(content, section)
        except Exception:
            continue
        if reason is not None:
            reasons[command] = reason
    return reasons


def _listing(names: set[str] | None = None) -> list[str]:
    entries = _everything()
    width = max(len(name) for name, *_ in entries)
    off = _off_here()
    by_name_only = [name for name in RUN_BY_A_PERSON if names is None and name not in off]
    lines: list[str] = []
    for group in HELP_GROUPS:
        members = [entry for entry in entries if entry[2] == group and (names is None or entry[0] in names)
                   and entry[0] not in by_name_only]
        if not members:
            continue
        lines.append(f"  {group}:")
        for name, line, _ in members:
            lines.append(f"    {name.ljust(width)}  {f'off here: {off[name]}' if name in off else line}")
    if by_name_only:
        lines.append(f"  run by a person at a terminal: {', '.join(by_name_only)}")
    return lines


def _usage() -> str:
    lines = ["usage: bkf <command> [arguments]", "", "commands:", *_listing()]
    return "\n".join(lines) + "\n"


def _search(words: list[str]) -> int:
    needles = [word.lower() for word in words]
    text = " ".join(words)
    matched = {
        name
        for name, line, _ in _everything()
        if all(needle in f"{name} {line}".lower() for needle in needles)
    }
    if not matched:
        print(f"bkf: no command matches {text!r}\n", file=sys.stderr)
        sys.stderr.write(_usage())
        return 2
    lines = [f"commands matching {text!r}:", "", *_listing(matched)]
    lines.extend(["", "Run 'bkf help <command>' or 'bkf <command> --help' for options."])
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments or arguments[0] in {"-h", "--help"}:
        sys.stdout.write(_usage())
        return 0

    if arguments[0] == "help":
        if len(arguments) == 1:
            sys.stdout.write(_usage())
            return 0
        if arguments[1] not in COMMANDS and arguments[1] != HELP_COMMAND[0]:
            return _search(arguments[1:])
        if len(arguments) > 2 or arguments[1] == "help":
            print(f"bkf: no help for {' '.join(arguments[1:])!r}\n", file=sys.stderr)
            sys.stderr.write(_usage())
            return 2
        if arguments[1] in PASSTHROUGH:
            line = COMMANDS[arguments[1]][1]
            sys.stdout.write(f"bkf {arguments[1]}: {line}\nEvery argument goes on unchanged, --help included.\n")
            return 0
        arguments = [arguments[1], "--help"]

    command = arguments.pop(0)
    selected = COMMANDS.get(command)
    if selected is None:
        print(f"bkf: unknown command {command!r}\n", file=sys.stderr)
        sys.stderr.write(_usage())
        return 2

    hook_run = command == "hooks" and bool(arguments) and arguments[0] == "run"
    try:
        module_name, _, function = selected[0].partition(":")
        git_path.skip_apple_shim(os.environ)
        module = importlib.import_module(module_name)
        return getattr(module, function or "main")(arguments)
    except Exception as exc:
        if not hook_run:
            raise
        event = arguments[1] if len(arguments) > 1 else "unknown"
        try:
            import hook_events
        except Exception:
            detail = " ".join(str(exc).split()) or "no details"
            message = f"bkf hook {event} failed: {type(exc).__name__}: {detail}"
            if len(message) > 300:
                message = message[:299] + "…"
            import json

            print(json.dumps({"systemMessage": message}, ensure_ascii=False))
            print(message, file=sys.stderr)
        else:
            hook_events.report_failure(event, exc)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
