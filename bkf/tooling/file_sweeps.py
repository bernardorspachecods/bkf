from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

GREPS = {"grep", "egrep", "fgrep"}
GREP_OPTIONS = ("ABCDdefm", {"--regexp": 1, "--file": 1, "--max-count": 1, "--context": 1, "--include": 1,
                             "--exclude": 1, "--exclude-dir": 1, "--directories": 1})
OPTIONS_WITH_VALUES = {
    **dict.fromkeys(GREPS, GREP_OPTIONS),
    "rg": ("ABCEMTdefgjmrt", {"--regexp": 1, "--file": 1, "--glob": 1, "--iglob": 1, "--type": 1, "--type-not": 1,
                              "--replace": 1, "--max-count": 1, "--context": 1, "--max-depth": 1}),
    "sed": ("efl", {"--expression": 1, "--file": 1}),
    "awk": ("Ffv", {"--file": 1}),
    "jq": ("Lf", {"--arg": 2, "--argjson": 2, "--slurpfile": 2, "--rawfile": 2, "--from-file": 1, "--indent": 1}),
    "yq": ("opI", {}),
    "xargs": ("EIJLPRSdns", {"--max-args": 1, "--max-procs": 1, "--replace": 0, "--delimiter": 1}),
}
NAMES_ONLY = {"-l", "-c", "-q", "--files-with-matches", "--files-without-match", "--count", "--quiet", "--silent"}
LISTS_NAMES = {"-l", "-L", "--files-with-matches", "--files-without-match"}
TYPES = {"md": "md", "markdown": "md", "yaml": "yml", "json": "json"}

FIND_COMMANDS = {"-exec", "-execdir", "-ok", "-okdir"}
FIND_TESTS = {"-name", "-iname", "-path", "-ipath", "-wholename", "-regex", "-iregex", "-type", "-size", "-newer", "-mtime",
              "-mmin", "-ctime", "-cmin", "-atime", "-amin", "-perm", "-user", "-group"}
FIND_WORDS = {"(", ")", "!", "-not", "-a", "-and", "-o", "-or", "-empty", "-prune", "-true", "-false", "-print"}
FIND_PRINTS = {"-print0": "-print", "-ls": "-print"}
FIND_SECONDS = 2


@dataclass(frozen=True)
class Word:
    text: str
    pattern: str | None
    globs: bool = False


@dataclass(frozen=True)
class Arguments:
    options: list[tuple[str, Word | None]]
    positional: list[Word]

    def has(self, flags: Iterable[str]) -> bool:
        return any(flag in flags for flag, _ in self.options)

    def values(self, *flags: str) -> list[str]:
        return [word.text for flag, word in self.options if flag in flags and word is not None and word.pattern is not None]


def parse(name: str, args: list[Word]) -> Arguments:
    letters, long_options = OPTIONS_WITH_VALUES.get(name, ("", {}))
    options: list[tuple[str, Word | None]] = []
    positional: list[Word] = []
    rest = iter(args)
    for word in rest:
        text = word.text
        if name == "xargs" and positional or text == "--":
            positional.extend([word, *rest] if text != "--" else rest)
        elif text.startswith("--"):
            option, inline, value = text.partition("=")
            values = [Word(value, word.pattern)] if inline else [next(rest, None) for _ in range(long_options.get(option, 0))]
            options.append((option, values[-1] if values else None))
        elif text.startswith("-") and len(text) > 1:
            for index, letter in enumerate(text[1:], start=1):
                if letter in letters:
                    value = Word(text[index + 1:], word.pattern) if index < len(text) - 1 else next(rest, None)
                    options.append((f"-{letter}", value))
                    break
                options.append((f"-{letter}", None))
        elif text:
            positional.append(word)
    return Arguments(options, positional)


def shows_only_names(name: str, found: Arguments) -> bool:
    if name == "rg":
        return found.has(NAMES_ONLY | {"--files", "--count-matches"})
    return name in GREPS and found.has(NAMES_ONLY | {"-L"})


def lists_names(name: str, found: Arguments) -> bool:
    if name == "rg":
        return found.has(LISTS_NAMES - {"-L"} | {"--files"})
    return name in GREPS and found.has(LISTS_NAMES)


def is_recursive(name: str, found: Arguments) -> bool:
    return name == "rg" or name in GREPS and (
        found.has({"-r", "-R", "--recursive", "--dereference-recursive"})
        or "recurse" in found.values("-d", "--directories"))


def is_git_ignored(path: Path) -> bool:
    done = subprocess.run(["git", "-C", str(path.parent), "check-ignore", "-q", path.name],
                          capture_output=True, timeout=FIND_SECONDS)
    return done.returncode == 0


def opens(name: str, found: Arguments, root: Path, path: Path, cwd: Path | None) -> bool:
    if name == "rg":
        return _rg_opens(found, root, path, cwd)
    inside = path.relative_to(root)
    includes = found.values("--include")
    if _matches_any(path.name, found.values("--exclude")) or includes and not _matches_any(path.name, includes):
        return False
    return not any(_matches_any(part, found.values("--exclude-dir")) for part in inside.parts[:-1])


def _rg_opens(found: Arguments, root: Path, path: Path, cwd: Path | None) -> bool:
    inside = path.relative_to(root)
    from_here = path.relative_to(cwd) if cwd is not None and path.is_relative_to(cwd) else inside
    unrestricted = sum(flag in ("-u", "--unrestricted") for flag, _ in found.options)
    globs = found.values("-g", "--glob", "--iglob")
    chosen = None
    for value in globs:
        leaves_out = value.startswith("!")
        if _rg_glob_matches(value.removeprefix("!"), from_here, leaves_out):
            chosen = not leaves_out
    if chosen is False or chosen is None and not all(value.startswith("!") for value in globs):
        return False
    hidden = found.has({"--hidden", "-."}) or unrestricted > 1
    if not hidden and any(part.startswith(".") for part in (inside.parts[:-1] if chosen else inside.parts)):
        return False
    if chosen:
        return True
    types = found.values("-t", "--type")
    if types and path.suffix[1:] not in {TYPES.get(value, value) for value in types}:
        return False
    return unrestricted > 0 or found.has({"--no-ignore", "--no-ignore-vcs"}) or not is_git_ignored(path)


def _rg_glob_matches(value: str, path: Path, leaves_out: bool) -> bool:
    for pattern in _without_braces(value):
        pattern = pattern.removeprefix("**/")
        if "/" not in pattern.rstrip("/"):
            names = path.parts if leaves_out else (path.name,)
            if any(fnmatchcase(name, pattern.rstrip("/")) for name in names):
                return True
            continue
        candidates = [path, *path.parents] if leaves_out else [path]
        pattern = pattern.strip("/").replace("/**/", "/*")
        if any(fnmatchcase(candidate.as_posix(), pattern) for candidate in candidates):
            return True
    return False


def _without_braces(value: str) -> Iterator[str]:
    match = re.search(r"\{([^{}]*)\}", value)
    if match is None:
        yield value
        return
    for choice in match[1].split(","):
        yield from _without_braces(value[:match.start()] + choice + value[match.end():])


def _matches_any(name: str, patterns: Iterable[str]) -> bool:
    return any(fnmatchcase(name, pattern) for value in patterns for pattern in _without_braces(value))


@dataclass(frozen=True)
class Find:
    starts: list[str]
    tests: list[Word]
    commands: list[list[Word]]
    prints: bool

    def lists(self, start: str, inside: Path, cwd: Path | None) -> bool:
        tests: list[str] = []
        words = iter(self.tests)
        for word in words:
            text = FIND_PRINTS.get(word.text, word.text)
            if text in ("-maxdepth", "-mindepth"):
                limit = next(words, None)
                if limit is None or not limit.text.isdigit():
                    return False
                depth = len(inside.parts)
                if depth > int(limit.text) if text == "-maxdepth" else depth < int(limit.text):
                    return False
            elif text in FIND_TESTS:
                value = next(words, None)
                if value is None or value.pattern is None:
                    return False
                tests += [text, value.text]
            elif text in FIND_WORDS:
                tests.append(text)
            else:
                return False
        done = subprocess.run(["find", os.path.join(start, inside), *tests], cwd=cwd, capture_output=True,
                              text=True, errors="replace", timeout=FIND_SECONDS)
        return bool(done.stdout)


def parse_find(args: list[Word]) -> Find:
    rest = list(args)
    while rest and re.fullmatch(r"-[HLPEXdsx]+", rest[0].text):
        rest.pop(0)
    starts: list[Word] = []
    while rest and not rest[0].text.startswith(("-", "(", "!")):
        starts.append(rest.pop(0))
    tests: list[Word] = []
    commands: list[list[Word]] = []
    prints = True
    while rest:
        word = rest.pop(0)
        if word.text in FIND_COMMANDS:
            end = next((i for i, item in enumerate(rest) if item.text == ";" or item.text == "+" and rest[i - 1].text == "{}"),
                       len(rest))
            commands.append(rest[:end])
            rest = rest[end + 1:]
            prints = prints and any(item.text in ("-print", *FIND_PRINTS) for item in rest)
            word = Word("-print", "-print")
        tests.append(word)
    folders = [word.text for word in starts if word.pattern is not None] if starts else ["."]
    return Find(folders, tests, commands, prints)


def filter_names(name: str, args: list[Word], names: list[str]) -> list[str]:
    if name in ("sort", "uniq", "head", "tail", "tr", "tee", "cat"):
        return names
    if name != "rg" and name not in GREPS:
        return []
    found = parse(name, args)
    flags = [flag for flag, _ in found.options]
    if not names or not set(flags) <= {"-v", "-i", "-E", "-F", "-w", "-x", "-e", "--invert-match"}:
        return names
    words = [word.text for word in args if word.pattern is not None]
    if name != "grep":
        words = ["-F" if name == "fgrep" else "-E", *words]
    done = subprocess.run(["grep", *words], input="\n".join(names), capture_output=True, text=True, errors="replace",
                          timeout=FIND_SECONDS)
    return names if done.returncode > 1 else done.stdout.splitlines()
