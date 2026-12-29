from __future__ import annotations

import os
import re
from pathlib import Path

from agent_modes import _without_heredoc_bodies
from launch_guard import _segments, program_inside_timeout

REDIRECTION = re.compile(r"\d*(?:>>?|<)")
NOT_LITERAL = set("$`*?[{")
ASSIGNMENT = re.compile(r"([A-Za-z_]\w*)=(.*)", re.DOTALL)
VARIABLE = re.compile(r"\$([A-Za-z_]\w*)")
DIRECTORY_CHANGES = {"cd", "pushd", "popd"}
SEQUENTIAL = {"&&", ";", "\n", ""}
SUBSHELL = re.compile(r"(^|;|&&|\n)([ \t]*)\(((?:[^()]|\$\([^()]*\))*)\)")
SUBSHELL_MARK = "__bkf_subshell_{}__"

Call = tuple[list[str], Path | None]


def _literal(word: str) -> bool:
    return bool(word) and not (set(word) & NOT_LITERAL)


def without_redirections(words: list[str]) -> list[str]:
    kept: list[str] = []
    rest = iter(words)
    for word in rest:
        if word.startswith("#"):
            break
        if REDIRECTION.fullmatch(word):
            next(rest, None)
        elif not REDIRECTION.match(word):
            kept.append(word)
    return kept


def path_from(folder: Path, word: str) -> Path | None:
    return Path(folder, os.path.expanduser(word)).resolve() if _literal(word) else None


def _expanded(word: str, variables: dict[str, str]) -> str:
    return VARIABLE.sub(lambda match: variables.get(match[1], match[0]), word)


def _after_directory_change(words: list[str], separator: str, folder: Path | None) -> Path | None:
    if folder is None or words[:1] != ["cd"] or len(words) != 2 or separator not in SEQUENTIAL:
        return None
    found = path_from(folder, words[1])
    return found if found is not None and found.is_dir() else None


def calls_with_folders(command: str, folder: Path | None) -> list[Call]:
    text = _without_heredoc_bodies(command).replace("\\\n", " ")
    return _calls(text, folder, {"HOME": os.path.expanduser("~")})


def _calls(command: str, folder: Path | None, variables: dict[str, str]) -> list[Call]:
    bodies: dict[str, str] = {}

    def marked(match: re.Match) -> str:
        mark = SUBSHELL_MARK.format(len(bodies))
        bodies[mark] = match[3]
        return f"{match[1]}{match[2]}{mark}"

    def unmarked(word: str) -> str:
        for mark, body in bodies.items():
            word = word.replace(mark, f"({body})")
        return word

    calls: list[Call] = []
    for words, separator in _segments(SUBSHELL.sub(marked, command)):
        if not words:
            continue
        if words[0] in bodies:
            calls.extend(_calls(bodies[words[0]], folder, dict(variables)))
            continue
        words = [unmarked(word) for word in words]
        assigned = [ASSIGNMENT.fullmatch(word) for word in words]
        if all(assigned):
            for match in assigned:
                value = _expanded(match[2], variables)
                if separator in SEQUENTIAL and _literal(value):
                    variables[match[1]] = value
                else:
                    variables.pop(match[1], None)
            continue
        words = [_expanded(word, variables) for word in words]
        found = program_inside_timeout(words)
        grouped = words[0].startswith(("(", "{"))
        redirected = any(word.startswith("GIT_") and "=" in word for word in words)
        calls.append((words, None if grouped or redirected else folder))
        if grouped or found is not None and found[0] in DIRECTORY_CHANGES:
            folder = _after_directory_change(words, separator, folder)
    return calls
