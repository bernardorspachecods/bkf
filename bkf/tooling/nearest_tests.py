from __future__ import annotations

import dataclasses
import os
import posixpath
import re
from pathlib import Path
from typing import Iterable, Sequence

CODE = (".ts", ".tsx", ".js", ".mjs", ".cjs", ".mts", ".cts", ".dart", ".py", ".kt", ".swift", ".sql")
QUOTED = re.compile(r"""['"`]([^'"`\s]+)['"`]""")
BARE_IMPORT = re.compile(r"^[ \t]*(?:from[ \t]+([\w.]+)[ \t]+import\b|import[ \t]+([\w.]+)[ \t]*(?:$|as\b|,))", re.MULTILINE)
ALIASES = ("package:", "@", "~")
SKIPPED_FOLDERS = ("lib", "src")
TEST_FOLDERS = ("test", "tests", "__tests__")
NAME_MARKS = re.compile(r"(\.db|\.test|\.spec|\.prova|_test|Tests?|^test_)+$")


@dataclasses.dataclass(frozen=True)
class Pick:
    path: str
    reason: str


def _stem(path: str) -> str:
    stem, extension = posixpath.splitext(path)
    return stem if extension in CODE else path


def _module(path: str) -> str:
    parts = [part for part in _stem(path).split("/") if part not in SKIPPED_FOLDERS]
    if len(parts) > 1 and parts[-1] == "index":
        parts.pop()
    return "/".join(parts)


def _suffixes(module: str) -> Iterable[str]:
    parts = module.split("/")
    return ("/".join(parts[start:]) for start in range(len(parts)))


def _named(test: str, text: str) -> Iterable[tuple[bool, str]]:
    folder = posixpath.dirname(test)
    for spec in QUOTED.findall(text):
        alias = spec.startswith(ALIASES)
        relative = spec.startswith(".") or posixpath.splitext(spec)[1] in CODE and not alias
        if relative:
            yield True, _module(posixpath.normpath(posixpath.join(folder, spec)))
        if "/" in spec and not spec.startswith("."):
            bare = spec.removeprefix("package:")
            yield False, _module(bare)
            if alias:
                yield False, _module(bare.partition("/")[2])
    for found in BARE_IMPORT.findall(text):
        yield False, "".join(found).lstrip(".").replace(".", "/")


def _closeness(one: str, other: str) -> int:
    return len(os.path.commonprefix([one.split("/")[:-1], other.split("/")[:-1]]))


def _place(path: str) -> list[str]:
    return [part for part in path.split("/")[:-1] if part.lower() not in (*SKIPPED_FOLDERS, *TEST_FOLDERS)]


def _nearness(test: str, path: str) -> tuple[int, int]:
    place = _place(path)
    shared = len(os.path.commonprefix([_place(test), place]))
    return shared, shared - len(place)


def nearest(root: Path, changed: Sequence[str], tests: Sequence[str], files: Sequence[str]) -> list[Pick]:
    code = [path for path in changed if path not in set(tests)]
    found: dict[str, str] = {path: "it changed" for path in changed if path in set(tests)}

    def add(matches: list[tuple[int, str, str]]) -> None:
        for _, test, reason in sorted(matches, key=lambda match: (-match[0], match[1])):
            found.setdefault(test, reason)

    names: dict[str, list[str]] = {}
    for path in {*files, *code}.difference(tests):
        if path.endswith(CODE):
            names.setdefault(_stem(posixpath.basename(path)), []).append(path)
    exact: dict[str, str] = {}
    suffixes: dict[str, str] = {}
    for path in code:
        exact.setdefault(_module(path), path)
        for suffix in _suffixes(_module(path)):
            suffixes.setdefault(suffix, path)
    namesakes = []
    for test in tests:
        alike = names.get(NAME_MARKS.sub("", _stem(posixpath.basename(test))), ())
        best = max((_nearness(test, path) for path in alike), default=None)
        namesakes += [(_closeness(test, path), test, f"named like {path}")
                      for path in alike if path in code and _nearness(test, path) == best]
    add(namesakes)
    importers = []
    for test in tests if code else ():
        try:
            text = (root / test).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for relative, module in _named(test, text):
            path = (exact if relative else suffixes).get(module)
            if path is not None:
                importers.append((_closeness(test, path), test, f"imports {path}"))
    add(importers)
    return [Pick(path, reason) for path, reason in found.items() if (root / path).is_file()]
