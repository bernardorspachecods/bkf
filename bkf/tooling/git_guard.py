from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import git_trash
import merge_git
from agent_modes import _without_heredoc_bodies, expansions
from launch_guard import _ask, _expand_shell_strings, _segments, agy_tool_call, is_agy, program_inside_timeout

WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
REDIRECTION = re.compile(r"\d*(?:>>?|<)")
NOT_LITERAL = set("$`*?[{")
ASSIGNMENT = re.compile(r"([A-Za-z_]\w*)=(.*)", re.DOTALL)
VARIABLE = re.compile(r"\$([A-Za-z_]\w*)")
DIRECTORY_CHANGES = {"cd", "pushd", "popd"}
SEQUENTIAL = {"&&", ";", "\n", ""}
SUBSHELL = re.compile(r"(^|;|&&|\n)([ \t]*)\(((?:[^()]|\$\([^()]*\))*)\)")
REASON = (
    "This push overwrites the branch on the remote, and no copy on this machine can restore it. "
    "Approve it only if the user asked for it."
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


def _git_call(words: list[str]) -> tuple[str, list[str]] | None:
    found = program_inside_timeout(words)
    if found is None or found[0] != "git":
        return None
    return _subcommand(found[1])


def _discards(words: list[str]) -> bool:
    sub = _git_call(words)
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
    return name == "reset" and "--hard" in flags


def _overwrites_remote(words: list[str]) -> bool:
    sub = _git_call(words)
    if sub is None or sub[0] != "push":
        return False
    return bool(_flags(sub[1]) & {"-f", "--force", "--force-with-lease", "--force-if-includes"})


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


def _git_directory(cwd: Path, args: list[str]) -> Path | None:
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
    return cwd


def _every_tree(top: str | Path) -> list[Path]:
    return [path for path, _, _ in git_trash.worktrees(top)]


def _trees(name: str, args: list[str], directory: Path, top: str) -> list[Path]:
    if name in ("reset", "clean"):
        return [Path(top).resolve()]
    if name != "worktree":
        return []
    every = _every_tree(top)
    operands = _operands(args[1:])
    target = _path(directory, operands[0]) if operands and len(operands) == 1 else None
    return [target] if target in every else every


def _at_stake(words: list[str], cwd: Path | None, session: Path | None) -> tuple[str, list[Path]] | None:
    directory = None if cwd is None else _git_directory(cwd, program_inside_timeout(words)[1])
    start = directory or session
    top = None if start is None else merge_git.toplevel(start)
    if top is None:
        return None
    return top, _every_tree(top) if directory is None else _trees(*_git_call(words), directory, top)


def _save(discards: list[tuple[list[str], Path | None]], session: Path | None) -> None:
    trees: dict[str, set[Path]] = {}
    try:
        for words, cwd in discards:
            found = _at_stake(words, cwd, session)
            if found is not None:
                trees.setdefault(found[0], set()).update(found[1])
        for top, paths in trees.items():
            git_trash.save(top, sorted(paths))
    except (merge_git.GitError, OSError) as error:
        print(f"bkf: no full copy was saved before a git command that discards work: {error}", file=sys.stderr)


def _expanded(word: str, variables: dict[str, str]) -> str:
    return VARIABLE.sub(lambda match: variables.get(match[1], match[0]), word)


def _without_subshells(command: str) -> str:
    def replace(match: re.Match) -> str:
        return match[0] if re.search(r"\bgit\b", match[3]) else f"{match[1]}{match[2]}true"

    return SUBSHELL.sub(replace, command)


def _after_directory_change(words: list[str], separator: str, cwd: Path | None) -> Path | None:
    if cwd is None or words[:1] != ["cd"] or len(words) != 2 or separator not in SEQUENTIAL:
        return None
    found = _path(cwd, words[1])
    return found if found is not None and found.is_dir() else None


def _calls(command: str, cwd: Path | None) -> list[tuple[list[str], Path | None]]:
    top: list[tuple[list[str], str]] = []
    for line in _without_subshells(_without_heredoc_bodies(command).replace("\\\n", " ")).split("\n"):
        top.extend(_segments(line))
    inner = _expand_shell_strings(top)[len(top):]
    for expanded in expansions(command):
        inner.extend(_command_segments(expanded))
    calls: list[tuple[list[str], Path | None]] = [(words, None) for words, _ in inner]
    variables = {"HOME": os.path.expanduser("~")}
    for words, separator in top:
        assigned = [ASSIGNMENT.fullmatch(word) for word in words]
        if words and all(assigned):
            for match in assigned:
                value = _expanded(match[2], variables)
                if separator in SEQUENTIAL and _literal(value):
                    variables[match[1]] = value
                else:
                    variables.pop(match[1], None)
            continue
        words = [_expanded(word, variables) for word in words]
        found = program_inside_timeout(words)
        grouped = bool(words) and words[0].startswith(("(", "{"))
        redirected = any(word.startswith("GIT_") and "=" in word for word in words)
        calls.append((words, None if grouped or redirected else cwd))
        if grouped or found is not None and found[0] in DIRECTORY_CHANGES:
            cwd = _after_directory_change(words, separator, cwd)
    return calls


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
    session = Path(cwd) if isinstance(cwd, str) and os.path.isabs(cwd) else None
    calls = _calls(command, session)
    _save([call for call in calls if _discards(call[0])], session)
    return _ask(REASON, agy) if any(_overwrites_remote(words) for words, _ in calls) else None
