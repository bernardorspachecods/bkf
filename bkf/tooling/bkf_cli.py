from __future__ import annotations

import importlib
import sys


HELP_GROUPS = (
    "after editing documents",
    "after editing code",
    "session start and lookup",
    "install",
    "called by skills and sessions",
)

PASSTHROUGH = frozenset({"hand"})

COMMANDS = {
    "inventory": (
        "generate_inventory",
        "Generate, check, or update map inventories",
        "after adding, removing, or re-describing a tracked document, to refresh its map",
        "after editing documents",
    ),
    "mv": (
        "bkf_mv",
        "Move a tracked file or folder and fix every link to it",
        "to move a document or folder inside a bundle without breaking its links",
        "after editing documents",
    ),
    "relink": (
        "bkf_relink",
        "Fix links after files were moved by hand",
        "after moving files in Finder or an editor, to repair the links bkf validate reports",
        "after editing documents",
    ),
    "skills": (
        "skills",
        "Check or regenerate shared skill lists and catalog",
        "after changing a skill or a library module a skill lists",
        "after editing documents",
    ),
    "validate": (
        "validate_bundle",
        "Validate a BKF bundle",
        "after editing a bundle's documents, maps, or links",
        "after editing documents",
    ),
    "comments": (
        "bkf_comments",
        "Report code comments that are not on the allowed list, or delete them with --fix",
        "after editing code, to find the comments to delete or to replace with code",
        "after editing code",
    ),
    "check": (
        "bkf_check",
        "Run the tests and checks this work needs, and only those",
        "when the work is finished, or with --fast in the middle of it; bkf merge verify runs it by itself",
        "after editing code",
    ),
    "security": (
        "bkf_security",
        "Prove that nothing on disk is worth stealing and that dependencies and workflows are safe",
        "to see one area or, with --all, what the target branch already had; bkf check runs it by itself",
        "after editing code",
    ),
    "release": (
        "bkf_release",
        "Approve and push the signed release tag of an environment, after a check of what it holds",
        "in your own terminal, to release an environment; an agent cannot confirm it",
        "called by skills and sessions",
    ),
    "visual": (
        "bkf_visual",
        "Capture before and after screenshots and write the visual-change report",
        "to show a visible change: capture antes before the first edit, depois after, then report",
        "after editing code",
    ),
    "orient": (
        "orient",
        "Print session-start bundle orientation",
        "at session start (the orient hook runs it) or to re-read the map chain",
        "session start and lookup",
    ),
    "search": (
        "search",
        "Search indexed bundle sections",
        "before writing or moving a rule, to see where it already lives",
        "session start and lookup",
    ),
    "search-eval": (
        "search_eval",
        "Evaluate search rankings against questions and relevance judgments",
        "to compare search modes or heading weights on a labeled question set",
        "session start and lookup",
    ),
    "log": (
        "log_entry",
        "Append an idea or feedback entry to the nearest bundle file",
        "to record an idea or a problem without acting on it now",
        "session start and lookup",
    ),
    "upgrade": (
        "bkf_upgrade",
        "Migrate bundles to the current BKF format version",
        "when bkf validate or bkf updates says a bundle is behind",
        "install",
    ),
    "updates": (
        "updates",
        "Print the BKF format updates needed by a bundle",
        "when validate reports an older bundle version, or to see what an upgrade needs",
        "session start and lookup",
    ),
    "hooks": (
        "bkf_hooks",
        "Preview, install, or check the agent prefix-mode and orientation hooks",
        "on a new machine, or when a hook seems missing or stale",
        "install",
    ),
    "merge": (
        "bkf_merge",
        "Queue a session's branch to land on the target, one at a time",
        "called by sessions when their branch is to be merged, and by skills; not by hand",
        "called by skills and sessions",
    ),
    "prepare": (
        "session_prepare",
        "Prepare a folder with what its repository declares in bkf.json",
        "after a failed preparation notice, to run it again in the folder",
        "called by skills and sessions",
    ),
    "launch": (
        "bkf_launch",
        "Open an interactive agent session in tmux",
        "called by the handoff skill and skills that start a session; not by hand",
        "called by skills and sessions",
    ),
    "hand": (
        "claude_harness",
        "Start Claude Code with the bkfhand harness, passing the arguments on to claude",
        "to open an interactive Claude session with the BKF system prompt, skill index and tool limits: 'bkf hand [claude arguments]'",
        "called by skills and sessions",
    ),
    "plan": (
        "bkf_plan",
        "Create, approve, list and report agentic-work plans, and write their decisions and Resume",
        "by the agentic-work coordinator, and to see where a plan stands",
        "called by skills and sessions",
    ),
    "send": (
        "bkf_send",
        "Send a message into another agent session's tmux pane, as if the user typed it",
        "to tell or ask another session something: 'bkf send --to %N -'",
        "called by skills and sessions",
    ),
    "unit": (
        "bkf_unit",
        "Begin, gate, check and record the units of an agentic-work run; the wave integrates them",
        "called by the agentic-work coordinator and its implementers",
        "called by skills and sessions",
    ),
}

HELP_COMMAND = (
    "help",
    "List the commands, or show one command's options",
    "to discover what bkf can do: 'bkf help' or 'bkf help <command>'",
)


def _usage() -> str:
    lines = ["usage: bkf <command> [arguments]", "", "commands:"]
    width = max(len(name) for name in (*COMMANDS, HELP_COMMAND[0]))
    groups: dict[str, list[tuple[str, str, str]]] = {group: [] for group in HELP_GROUPS}
    for name, (_, summary, when, group) in COMMANDS.items():
        groups[group].append((name, summary, when))
    for group in HELP_GROUPS:
        entries = groups[group]
        lines.append(f"  {group}:")
        for name, description, when in entries:
            lines.append(f"    {name.ljust(width)}  {description}")
            lines.append(f"    {' ' * width}  use: {when}")
    name, description, when = HELP_COMMAND
    lines.append(f"  {name.ljust(width)}  {description}")
    lines.append(f"  {' ' * width}  use: {when}")
    lines.extend(["", "Run 'bkf help <command>' or 'bkf <command> --help' for options."])
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments or arguments[0] in {"-h", "--help"}:
        sys.stdout.write(_usage())
        return 0

    if arguments[0] == "help":
        if len(arguments) == 1:
            sys.stdout.write(_usage())
            return 0
        if len(arguments) > 2 or arguments[1] == "help" or arguments[1] not in COMMANDS:
            print(f"bkf: no help for {' '.join(arguments[1:])!r}\n", file=sys.stderr)
            sys.stderr.write(_usage())
            return 2
        if arguments[1] in PASSTHROUGH:
            _, description, when, _ = COMMANDS[arguments[1]]
            sys.stdout.write(f"bkf {arguments[1]}: {description}\nuse: {when}\nEvery argument goes on unchanged, --help included.\n")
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
        module = importlib.import_module(selected[0])
        return module.main(arguments)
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
