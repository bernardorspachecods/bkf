from __future__ import annotations

import os
import re
from pathlib import Path

import merge_git
from agent_modes import _without_heredoc_bodies, expansions
from launch_guard import _expand_shell_strings, _segments, agy_tool_call, is_agy, program_inside_timeout

WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
REDIRECTION = re.compile(r"\d*(?:>>?|<)")
NOT_LITERAL = set("$`*?[{")
DIRECTORY_CHANGES = {"cd", "pushd", "popd"}
SEQUENTIAL = {"&&", ";", "\n", ""}
REASON = (
    "This git command can discard work that is not on the default branch. "
    "Approve it only if the user asked for it or the work is already merged."
)


def _subcommand(args: list[str]) -> tuple[str, list[str]] | None:
    rest = list(args)
    while rest and rest[0].startswith("-"):
        rest = rest[2:] if rest[0] in WITH_VALUE else rest[1:]
    return (rest[0], rest[1:]) if rest else None


def _flags(args: list[str]) -> set[str]:
    found: set[str] = set()
    for arg in args:
        if arg.startswith("--"):
            found.add(arg.split("=", 1)[0])
        elif arg.startswith("-") and len(arg) > 1:
            found.update(f"-{letter}" for letter in arg[1:])
    return found


def _discards(words: list[str]) -> bool:
    found = program_inside_timeout(words)
    if found is None or found[0] != "git":
        return False
    sub = _subcommand(found[1])
    if sub is None:
        return False
    name, args = sub
    flags = _flags(args)
    if name == "branch":
        return "-D" in flags or ("--force" in flags or "-f" in flags) and ("-d" in flags or "--delete" in flags)
    if name == "worktree":
        return bool(args) and args[0] == "remove" and bool(flags & {"-f", "--force"})
    if name == "clean":
        return True
    if name == "reset":
        return "--hard" in flags
    if name == "push":
        return bool(flags & {"-f", "--force", "--force-with-lease", "--force-if-includes"})
    return False


def _command_segments(command):
    segments = []
    for line in _without_heredoc_bodies(command).replace("\\\n", " ").split("\n"):
        segments.extend(_segments(line))
    for inner in expansions(command):
        segments.extend(_command_segments(inner))
    return segments


def _literal(word: str) -> bool:
    return bool(word) and not (set(word) & NOT_LITERAL)


def _path(cwd: Path, word: str) -> Path | None:
    if not _literal(word):
        return None
    return Path(cwd, os.path.expanduser(word)).resolve()


def _operands(args: list[str]) -> list[str] | None:
    operands: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif REDIRECTION.fullmatch(arg):
            skip = True
        elif not arg.startswith("-") and not REDIRECTION.match(arg):
            operands.append(arg)
    return None if skip else operands


def _git_directory(cwd: Path, args: list[str]) -> tuple[Path, list[str]] | None:
    rest = list(args)
    while rest and rest[0].startswith("-"):
        if rest[0] not in ("-C", "-c") or len(rest) < 2:
            return None
        if rest[0] == "-C":
            found = _path(cwd, rest[1])
            if found is None:
                return None
            cwd = found
        rest = rest[2:]
    return cwd, rest


def _in_default(repo: Path, commit: str | None) -> bool:
    default_ref = f"refs/heads/{merge_git.detect_target(repo)}"
    return commit is not None and merge_git.is_ancestor(repo, commit, default_ref)


def _branches_in_default(repo: Path, args: list[str]) -> bool:
    if _flags(args) & {"-r", "--remotes", "-a", "--all"}:
        return False
    names = _operands(args)
    if not names or not all(_literal(name) for name in names):
        return False
    default = merge_git.detect_target(repo)
    return all(
        name != default and _in_default(repo, merge_git.ref_sha(repo, f"refs/heads/{name}")) for name in names
    )


def _worktree_in_default(repo: Path, cwd: Path, args: list[str]) -> bool:
    operands = _operands(args[1:])
    if operands is None or len(operands) != 1:
        return False
    path = _path(cwd, operands[0])
    if path is None:
        return False
    top = merge_git.toplevel(path)
    if top is None or Path(top).resolve() != path:
        return False
    return merge_git.is_clean(path) and _in_default(repo, merge_git.ref_sha(path, "HEAD"))


def _loses_nothing(words: list[str], cwd: Path | None) -> bool:
    found = program_inside_timeout(words)
    if cwd is None or found is None:
        return False
    located = _git_directory(cwd, found[1])
    if located is None:
        return False
    directory, rest = located
    if not rest or rest[0] not in ("branch", "worktree"):
        return False
    try:
        top = merge_git.toplevel(directory)
        if top is None:
            return False
        if rest[0] == "branch":
            return _branches_in_default(Path(top), rest[1:])
        return _worktree_in_default(Path(top), directory, rest[1:])
    except (merge_git.GitError, OSError):
        return False


def _after_directory_change(words: list[str], separator: str, cwd: Path | None) -> Path | None:
    if cwd is None or words[:1] != ["cd"] or len(words) != 2 or separator not in SEQUENTIAL:
        return None
    found = _path(cwd, words[1])
    return found if found is not None and found.is_dir() else None


def _asks(command: str, cwd: Path | None) -> bool:
    top: list[tuple[list[str], str]] = []
    for line in _without_heredoc_bodies(command).replace("\\\n", " ").split("\n"):
        top.extend(_segments(line))
    inner = _expand_shell_strings(top)[len(top):]
    for expanded in expansions(command):
        inner.extend(_command_segments(expanded))
    if any(_discards(words) for words, _ in inner):
        return True
    for words, separator in top:
        found = program_inside_timeout(words)
        grouped = bool(words) and words[0].startswith(("(", "{"))
        if _discards(words) and not _loses_nothing(words, None if grouped else cwd):
            return True
        if grouped or found is not None and found[0] in DIRECTORY_CHANGES:
            cwd = _after_directory_change(words, separator, cwd)
    return False


def check(data: dict) -> dict | None:
    agy = is_agy(data)
    if agy:
        call = agy_tool_call(data)
        if call is None or call[0] != "run_command":
            return None
        command = call[1].get("CommandLine")
    else:
        if data.get("tool_name") != "Bash":
            return None
        tool_input = data.get("tool_input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not command.strip():
        return None
    cwd = data.get("cwd")
    if not _asks(command, Path(cwd) if isinstance(cwd, str) and os.path.isabs(cwd) else None):
        return None
    if agy:
        return {"decision": "force_ask", "reason": REASON}
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "ask",
        "permissionDecisionReason": REASON,
    }}
