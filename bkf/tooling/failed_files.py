from __future__ import annotations

import dataclasses
import posixpath
import re
from typing import Iterable

TERMINAL_CODE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")


@dataclasses.dataclass(frozen=True)
class Runner:
    failure: re.Pattern[str]
    headings: tuple[str, ...] = ()
    names_a_module: bool = False


VITEST = Runner(re.compile(r"\s*FAIL\s+(?:\|[^|]+\|\s+)?(\S.*?)(?: > .*| \[ .*)?\s*"))
NODE = Runner(re.compile(r"test at (.+):\d+:\d+\s*"), ("✖ failing tests:",))
DENO = Runner(re.compile(r".+ => (.+):\d+:\d+\s*"), ("ERRORS", "FAILURES"))
FLUTTER = Runner(re.compile(r"\s+(\S.*?\.dart): .*"), ("Failing tests:",))
UNITTEST = Runner(re.compile(r"(?:FAIL|ERROR): .*?\(([^\s.()]+)[.)].*"), names_a_module=True)
RUNNERS = (VITEST, NODE, DENO, FLUTTER, UNITTEST)


def _is_path_of(named: str, file: str, folder: str) -> bool:
    path = f"/{posixpath.normpath(named)}"
    from_a_folder_inside = f"/{file}".endswith(path)
    return from_a_folder_inside or any(path.endswith(f"/{form}") for form in (file, posixpath.relpath(file, folder)))


def _is_module_of(named: str, file: str) -> bool:
    return posixpath.basename(file) == f"{named}.py"


def failed_files(log: Iterable[str], files: tuple[str, ...], folder: str) -> tuple[str, ...]:
    paths: set[str] = set()
    modules: set[str] = set()
    heading = ""
    for line in log:
        text = TERMINAL_CODE.sub("", line)
        if any(text.strip() in runner.headings for runner in RUNNERS):
            heading = text.strip()
            continue
        for runner in RUNNERS:
            found = runner.failure.fullmatch(text) if not runner.headings or heading in runner.headings else None
            if found is not None:
                (modules if runner.names_a_module else paths).add(found[1])
    return tuple(file for file in files if any(_is_path_of(path, file, folder) for path in paths)
                 or any(_is_module_of(module, file) for module in modules))
