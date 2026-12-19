from __future__ import annotations

import importlib
import sys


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
    "unit": "bridge",
}

PASSTHROUGH = frozenset({"hand"})

COMMANDS = {
    "insights": (
        "bkf_insights",
        "Build a searchable archive of Claude Code sessions and typed prompts",
        "to ingest Claude Code transcripts; only ingest reads transcript files",
        "look up",
    ),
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
    "test": (
        "bkf_test_files",
        "Run the test files you are writing, each with its kind's command",
        "while writing a test or the code it covers: 'bkf test FILE...'; it takes files, never a whole suite",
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
        "install and repository setup",
    ),
    "visual": (
        "bkf_visual",
        "Capture before and after screenshots and write the visual-change report",
        "to show a visible change: capture antes before the first edit, depois after, then report",
        "after editing code",
    ),
    "open": (
        "bkf_open",
        "Start or reuse this checkout's server and show it in the browser, or run an install task",
        "when the user asks to open, see or install the app: 'bkf open <target>'; 'bkf open' lists the targets",
        "show the user",
    ),
    "orient": (
        "orient",
        "Print session-start bundle orientation",
        "at session start (the orient hook runs it) or to re-read the map chain",
        "look up",
    ),
    "search": (
        "search",
        "Search indexed bundle sections",
        "before writing or moving a rule, to see where it already lives",
        "look up",
    ),
    "search-eval": (
        "search_eval",
        "Evaluate search rankings against questions and relevance judgments",
        "to compare search modes or heading weights on a labeled question set",
        "look up",
    ),
    "log": (
        "log_entry",
        "Append an idea or feedback entry to the nearest bundle file",
        "to record an idea or a problem without acting on it now",
        "look up",
    ),
    "upgrade": (
        "bkf_upgrade",
        "Migrate bundles to the current BKF format version",
        "when bkf validate or bkf updates says a bundle is behind",
        "install and repository setup",
    ),
    "updates": (
        "updates",
        "Print the BKF format updates needed by a bundle",
        "when validate reports an older bundle version, or to see what an upgrade needs",
        "look up",
    ),
    "prune": (
        "bkf_git:prune_main",
        "Delete the local branches merged into the default branch and their clean worktrees (preview, then --write)",
        "to clean up merged branches and worktrees; never deletes unmerged or dirty work",
        "close the work",
    ),
    "context": (
        "context_hook:cli",
        "Give this session more context before automatic compaction, or take it back",
        "when a session should not compact yet: '! bkf context hold', later '! bkf context hold off'",
        "install and repository setup",
    ),
    "hooks": (
        "bkf_hooks",
        "Preview, install, or check the agent prefix-mode and orientation hooks",
        "on a new machine, or when a hook seems missing or stale",
        "install and repository setup",
    ),
    "merge": (
        "bkf_merge",
        "Land this session's branch on the target through the queue, one at a time",
        "when the work is committed: 'bkf merge' runs the whole flow, 'bkf merge --close' also removes the worktree and branch",
        "close the work",
    ),
    "prepare": (
        "session_prepare",
        "Prepare a folder with what its repository declares in bkf.json",
        "after a failed preparation notice, to run it again in the folder",
        "install and repository setup",
    ),
    "launch": (
        "bkf_launch",
        "Open an interactive agent session in tmux",
        "to start another agent session in tmux with a composed prompt, when work moves to a new session",
        "talk to other sessions",
    ),
    "hand": (
        "claude_harness",
        "Start Claude Code with the bkfhand harness, passing the arguments on to claude",
        "to open an interactive Claude session with the BKF system prompt, skill index and tool limits: 'bkf hand [claude arguments]'",
        "talk to other sessions",
    ),
    "plan": (
        "bkf_plan",
        "Create, approve, list and report agentic-work plans, and write their decisions and Resume",
        "by the agentic-work coordinator, and to see where a plan stands",
        "delegated work",
    ),
    "send": (
        "bkf_send",
        "Send a message into another agent session's tmux pane, as if the user typed it",
        "to tell or ask another session something: 'bkf send --to %N -'; it adds how to reply to you",
        "talk to other sessions",
    ),
    "unit": (
        "bkf_unit",
        "Begin, gate, check and record the units of an agentic-work run; the wave integrates them",
        "called by the agentic-work coordinator and its implementers",
        "delegated work",
    ),
}

HELP_COMMAND = (
    "help",
    "List the commands, or show one command's options",
    "to discover what bkf can do: 'bkf help', 'bkf help <command>', or 'bkf help <words>' to find a command by what it does",
)
HELP_GROUP = "look up"


def _everything() -> list[tuple[str, str, str, str]]:
    entries = [(name, summary, when, group) for name, (_, summary, when, group) in COMMANDS.items()]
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
    lines: list[str] = []
    for group in HELP_GROUPS:
        members = [entry for entry in entries if entry[3] == group and (names is None or entry[0] in names)]
        if not members:
            continue
        lines.append(f"  {group}:")
        for name, description, when, _ in members:
            lines.append(f"    {name.ljust(width)}  {description}")
            lines.append(f"    {' ' * width}  use: {when}")
            if name in off:
                lines.append(f"    {' ' * width}  off here ({OFF_SECTIONS[name]}): {off[name]}")
    return lines


def _usage() -> str:
    lines = ["usage: bkf <command> [arguments]", "", "commands:", *_listing()]
    lines.extend(["", "Run 'bkf help <command>' or 'bkf <command> --help' for options."])
    return "\n".join(lines) + "\n"


def _search(words: list[str]) -> int:
    needles = [word.lower() for word in words]
    text = " ".join(words)
    matched = {
        name
        for name, summary, when, _ in _everything()
        if all(needle in f"{name} {summary} {when}".lower() for needle in needles)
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
        module_name, _, function = selected[0].partition(":")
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
