from __future__ import annotations

import dataclasses
import enum
import functools
import hashlib
import json
import os
import platform
import posixpath
import re
import shlex
import shutil
import subprocess
import tempfile
from bisect import bisect_left
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

import merge_git
import bkf_common
import check_store
from bkf_common import DECLARATION_NAME, DIAGRAM_NAME
from unit_diffbase import snapshot_tree
from unit_errors import RunError

SECTION = "check"
SECTION_VERSION = 2
OWN_PREFIX = "bkf-"
DEFAULT_TIMEOUT = 1800
TOOLS_TIMEOUT = 60
SUBMODULE_MODE = "160000 "
GLOB_CHARACTER = re.compile(r"[*?\[\\]")
GLOB_ONLY_GIT_READS = re.compile(r"[\[\\]")
WHOLE_REPOSITORY = "."
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
FAST = "fast"
SECTION_KEYS = {"version", "tools", "ignore", "steps", "budgets", "tests", "suites"}
STEP_KEYS = {"run", "inputs", "slow", "commit", "requires", "timeout", "cores", "memory_gib", "lock",
             "lock_places", "changed", "ci", "kind", "rung", "suites", "covers"}
FILES_PLACEHOLDER = "{files}"
CASES_PLACEHOLDER = "{cases}"
WHOLE_STEP_FLOW = "*"
CASE_KIND_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
CASE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]*")
CASE_FORM = "a case name starts with a letter or digit and holds only letters, digits and . _ : -"
GLOB_TOKENS = {"**/": "(?:[^/]+/)*", "**": ".*", "*": "[^/]*", "?": "[^/]"}
GLOB_SPLIT = r"((?<![^/])\*\*/|\*\*|\*|\?)"


class CheckError(Exception):
    pass


class Rung(enum.IntEnum):
    COMMIT = 0
    PIECE = 1
    MERGE = 2
    MAIN = 3
    RELEASE = 4

    @property
    def key(self) -> str:
        return self.name.lower()


RUNG_NAMES = ", ".join(f'"{rung.key}"' for rung in Rung)
OLD_RUNG_KEYS = {"commit": Rung.COMMIT, "slow": Rung.MERGE, "ci": Rung.MAIN}


@dataclasses.dataclass(frozen=True)
class Step:
    name: str
    run: str
    inputs: tuple[str, ...]
    rung: Rung = Rung.PIECE
    requires: str | None = None
    timeout: float = DEFAULT_TIMEOUT
    cores: tuple[int, int] = (1, 1)
    memory_gib: int = 0
    lock: str | None = None
    lock_places: int | None = None
    changed: bool = False
    kind: str | None = None
    dir: str = WHOLE_REPOSITORY
    suites: tuple[str, ...] = dataclasses.field(default=(), compare=False)
    covers: tuple[tuple[str, tuple[str, ...]], ...] = dataclasses.field(default=(), compare=False)
    flows: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        return flow_name(self, ",".join(self.flows)) if self.flows else self.name


def flow_name(step: Step, flow: str) -> str:
    return f"{step.name}:{flow}"


def runs_at(step: Step, rung: Rung) -> bool:
    return step.rung <= rung


@dataclasses.dataclass(frozen=True)
class Budgets:
    fast: float
    full: float


@dataclasses.dataclass(frozen=True)
class Kind:
    name: str
    files: tuple[str, ...]
    run: str
    dir: str
    list: str | None = None

    @property
    def cases(self) -> bool:
        return not self.files


@dataclasses.dataclass(frozen=True)
class Tests:
    max_files: int
    kinds: tuple[Kind, ...]


@dataclasses.dataclass(frozen=True)
class Declaration:
    steps: tuple[Step, ...]
    ignore: tuple[str, ...] = ()
    tools: tuple[str, ...] = ()
    budgets: Budgets | None = None
    tests: Tests | None = None
    suites: str | None = None
    placed: bool = False


@dataclasses.dataclass(frozen=True)
class Changes:
    paths: tuple[str, ...]
    read: check_store.Start | None
    since: check_store.Start | None


@dataclasses.dataclass(frozen=True)
class Flow:
    paths: tuple[str, ...]
    own: tuple[str, ...]
    key: str
    changed: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class Plan:
    root: Path
    declaration: Declaration
    tree: str
    fingerprints: dict[str, str]
    unchanged: dict[str, str]
    unclaimed: tuple[str, ...]
    undeclared: str
    tools: str
    fast: bool = False
    changes: dict[str, Changes] = dataclasses.field(default_factory=dict)
    files: dict[str, tuple[str, ...]] = dataclasses.field(default_factory=dict)
    flows: dict[str, dict[str, Flow]] = dataclasses.field(default_factory=dict)
    uncovered: dict[str, tuple[str, ...]] = dataclasses.field(default_factory=dict)


def _git(root: Path, *arguments: str, environ: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *arguments], capture_output=True, text=True, check=False,
        env=environ, errors="surrogateescape",
    )
    if result.returncode != 0:
        raise CheckError(f"git {arguments[0]} failed in {root}: {result.stderr.strip()}")
    return result.stdout


def _strings(value: Any, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise CheckError(f"{DECLARATION_NAME}: {where} must be a list of non-empty strings")
    return tuple(value)


def _paths(value: Any, where: str, *, whole: bool) -> tuple[str, ...]:
    paths = _strings(value, where)
    for path in paths:
        if path == WHOLE_REPOSITORY and whole:
            continue
        plain = path.rstrip("/")
        if path.startswith((":", "/")) or not plain.strip("*/.") or posixpath.normpath(plain) != plain or plain.startswith("../"):
            raise CheckError(f"{DECLARATION_NAME}: {where} cannot hold {path!r}: name files and folders from the "
                             "repository root, such as app or *.md" + (', or "." for all of it' if whole else ""))
    return paths


def _flag(entry: dict[str, Any], key: str, where: str) -> bool:
    value = entry.get(key, False)
    if not isinstance(value, bool):
        raise CheckError(f"{DECLARATION_NAME}: {where}.{key} must be true or false")
    return value


def _known(entry: dict[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(entry) - allowed)
    if unknown:
        raise CheckError(f"{DECLARATION_NAME}: {where} has unknown keys: {', '.join(unknown)}; "
                         f"the keys are {', '.join(sorted(allowed))}")


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _seconds(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and 0 < value < float("inf")


def _object(value: Any, where: str, keys: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise CheckError(f"{DECLARATION_NAME}: {where} must be an object")
    _known(value, keys, where)
    return value


def _budgets(value: Any) -> Budgets:
    where = f"{SECTION}.budgets"
    entry = _object(value, where, {"fast", "full"})
    for key in ("fast", "full"):
        if not _seconds(entry.get(key)):
            raise CheckError(f"{DECLARATION_NAME}: {where}.{key} must be a positive number of seconds")
    return Budgets(entry["fast"], entry["full"])


def _folder(value: Any, where: str) -> str:
    folder = posixpath.normpath(value) if isinstance(value, str) and value.strip() else ""
    if not folder or folder.startswith("/") or folder == ".." or folder.startswith("../"):
        raise CheckError(f"{DECLARATION_NAME}: {where} must be a relative path to a folder inside the repository")
    return folder


def _kind(name: str, value: Any) -> Kind:
    where = f"{SECTION}.tests.kinds.{name}"
    entry = _object(value, where, {"files", "cases", "run", "dir", "list"})
    if "files" in entry and "cases" in entry:
        raise CheckError(f'{DECLARATION_NAME}: {where} has both files and cases: keep "files": [GLOB, ...] with '
                         f'{FILES_PLACEHOLDER} in run for test files, or "cases": true with {CASES_PLACEHOLDER} in run '
                         "for named cases")
    if "files" not in entry and "cases" not in entry:
        raise CheckError(f"{DECLARATION_NAME}: {where}.files must be a non-empty list of globs, with "
                         f'{FILES_PLACEHOLDER} in run; for named cases instead of test files, write "cases": true, with '
                         f"{CASES_PLACEHOLDER} in run")
    if "cases" in entry:
        if entry["cases"] is not True:
            raise CheckError(f'{DECLARATION_NAME}: {where}.cases must be true: for a kind of test files, write '
                             '"files": [GLOB, ...] instead')
        if not CASE_KIND_NAME.fullmatch(name):
            raise CheckError(f"{DECLARATION_NAME}: {where}: bkf test names a case as KIND:CASE, so rename this kind "
                             "of cases with only letters, digits and . _ -, starting with a letter or digit")
        files, placeholder, other = (), CASES_PLACEHOLDER, FILES_PLACEHOLDER
    else:
        files = _strings(entry["files"], f"{where}.files")
        if not files:
            raise CheckError(f"{DECLARATION_NAME}: {where}.files must be a non-empty list of non-empty strings")
        placeholder, other = FILES_PLACEHOLDER, CASES_PLACEHOLDER
    run = entry.get("run")
    if not isinstance(run, str) or run.count(placeholder) != 1 or other in run:
        raise CheckError(f"{DECLARATION_NAME}: {where}.run must be a command with {placeholder} exactly once "
                         f"and no {other}")
    listed = entry.get("list")
    if "list" in entry and (files or not isinstance(listed, str) or not listed.strip()):
        raise CheckError(f"{DECLARATION_NAME}: {where}.list must be a command that prints the cases of a kind of cases, "
                         "one per line; a kind of test files has none")
    return Kind(name, files, run, _folder(entry.get("dir", WHOLE_REPOSITORY), f"{where}.dir"), listed)


def _tests(value: Any) -> Tests:
    where = f"{SECTION}.tests"
    entry = _object(value, where, {"max_files", "kinds"})
    max_files = entry.get("max_files")
    if not _whole(max_files) or max_files < 1:
        raise CheckError(f"{DECLARATION_NAME}: {where}.max_files must be a whole number at or above 1")
    kinds = entry.get("kinds")
    if not isinstance(kinds, dict):
        raise CheckError(f"{DECLARATION_NAME}: {where}.kinds must be an object")
    return Tests(max_files, tuple(_kind(name, kind) for name, kind in kinds.items()))


@functools.lru_cache(maxsize=None)
def _glob_pattern(glob: str) -> re.Pattern[str]:
    parts = re.split(GLOB_SPLIT, glob)
    return re.compile("".join(GLOB_TOKENS.get(part, re.escape(part)) for part in parts), re.DOTALL)


def matches(glob: str, path: str) -> bool:
    return _glob_pattern(glob).fullmatch(path) is not None


def kind_command(run: str, names: list[str] | tuple[str, ...]) -> str:
    placeholder = FILES_PLACEHOLDER if FILES_PLACEHOLDER in run else CASES_PLACEHOLDER
    return run.replace(placeholder, shlex.join(names))


def kind_of(tests: Tests, path: str) -> Kind | None:
    return next((kind for kind in tests.kinds if any(matches(glob, path) for glob in kind.files)), None)


def case_of(tests: Tests, argument: str) -> tuple[Kind, str] | None:
    name, colon, case = argument.partition(":")
    kind = next((kind for kind in tests.kinds if colon and kind.cases and kind.name == name), None)
    return None if kind is None else (kind, case)


def step_and_flow(declaration: Declaration, name: str) -> tuple[Step, str | None] | None:
    exact = next((step for step in declaration.steps if step.name == name), None)
    if exact is not None:
        return exact, None
    holding = [step for step in declaration.steps if name.startswith(flow_name(step, ""))]
    step = max(holding, key=lambda step: len(step.name), default=None)
    return None if step is None else (step, name.removeprefix(flow_name(step, "")))


def case_forms(tests: Tests) -> tuple[str, ...]:
    return tuple(f"bkf test {kind.name}:CASE..." for kind in tests.kinds if kind.cases)


def test_forms(tests: Tests) -> str:
    return " or ".join(("bkf test FILE...", *case_forms(tests)))


def _command(entry: dict[str, Any], tests: Tests, where: str) -> tuple[str, str | None, str]:
    if "kind" not in entry:
        run = entry.get("run")
        if not isinstance(run, str) or not run.strip():
            raise CheckError(f"{DECLARATION_NAME}: {where}.run must be a command, or name a kind of {SECTION}.tests in "
                             f"{where}.kind instead")
        return run, None, WHOLE_REPOSITORY
    if "run" in entry:
        raise CheckError(f"{DECLARATION_NAME}: {where} has both run and kind: keep kind to run the kind's command on "
                         "its files, or run for any other command")
    kinds = {kind.name: kind for kind in tests.kinds}
    name = entry["kind"]
    if not isinstance(name, str) or name not in kinds:
        raise CheckError(f"{DECLARATION_NAME}: {where}.kind must name a kind of {SECTION}.tests.kinds, one of: "
                         f"{', '.join(kinds)}")
    kind = kinds[name]
    return kind_command(kind.run, ()) if kind.cases else kind.run, name, kind.dir


def _cores(entry: dict[str, Any], where: str) -> tuple[int, int]:
    value = entry.get("cores", [1, 1])
    if not isinstance(value, list) or len(value) != 2 or not all(_whole(item) for item in value) or not 1 <= value[0] <= value[1]:
        raise CheckError(f"{DECLARATION_NAME}: {where}.cores must be [min, max], whole numbers with 1 <= min <= max")
    return value[0], value[1]


def _lock(entry: dict[str, Any], where: str) -> tuple[str | None, int | None]:
    lock = entry.get("lock")
    if lock is not None and (not isinstance(lock, str) or not lock.strip()):
        raise CheckError(f"{DECLARATION_NAME}: {where}.lock must be a non-empty name")
    if "lock_places" not in entry:
        return lock, None
    places = entry["lock_places"]
    if not _whole(places) or places < 2:
        raise CheckError(f"{DECLARATION_NAME}: {where}.lock_places must be a whole number at or above 2: without it "
                         "the step takes the whole lock")
    if lock is None:
        raise CheckError(f"{DECLARATION_NAME}: {where}.lock_places needs {where}.lock, the name of the lock that has "
                         "the places")
    return lock, places


def _rung(entry: dict[str, Any], where: str) -> Rung:
    old = [key for key in OLD_RUNG_KEYS if key in entry]
    if "rung" in entry:
        if old:
            raise CheckError(f"{DECLARATION_NAME}: {where} has both rung and {', '.join(old)}: keep rung, the one key "
                             "that says where a step runs, and remove the others")
        named = next((rung for rung in Rung if rung.key == entry["rung"]), None)
        if named is None:
            raise CheckError(f"{DECLARATION_NAME}: {where}.rung must be one of {RUNG_NAMES}")
        return named
    rungs = [OLD_RUNG_KEYS[key] for key in old if _flag(entry, key, where)]
    if Rung.MERGE in rungs and Rung.MAIN in rungs:
        raise CheckError(f"{DECLARATION_NAME}: {where}.ci and {where}.slow cannot both be true: write one "
                         f'"rung" instead, "{Rung.MAIN.key}" for a step only CI runs, or "{Rung.MERGE.key}" for one '
                         "a full bkf check runs")
    return max(rungs, default=Rung.PIECE)


def _covers(value: Any, kind: str | None, tests: Tests, where: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    if not isinstance(value, dict) or not value:
        raise CheckError(f"{DECLARATION_NAME}: {where} must be an object from a flow to the paths whose change runs it")
    of_cases = any(each.name == kind and each.cases for each in tests.kinds)
    found = []
    for flow, paths in value.items():
        if kind is None and flow != WHOLE_STEP_FLOW:
            raise CheckError(f'{DECLARATION_NAME}: {where} has the flow {flow!r}, but a step with run has no parts: its '
                             f'only flow is "{WHOLE_STEP_FLOW}", the step itself')
        if of_cases and not CASE_NAME.fullmatch(flow):
            raise CheckError(f"{DECLARATION_NAME}: {where}: {flow!r} is not a case name: {CASE_FORM}")
        covered = _paths(paths, f"{where}[{flow!r}]", whole=False)
        if not covered:
            raise CheckError(f"{DECLARATION_NAME}: {where}[{flow!r}] names no path, so a change would never run it")
        found.append((flow, covered))
    return tuple(found)


def _step(name: str, entry: Any, tests: Tests) -> Step:
    where = f"{SECTION}.steps.{name}"
    if not isinstance(entry, dict):
        raise CheckError(f"{DECLARATION_NAME}: {where} must be an object")
    _known(entry, STEP_KEYS, where)
    if name.startswith(OWN_PREFIX):
        raise CheckError(f"{DECLARATION_NAME}: {where}: names that start with {OWN_PREFIX} are the steps bkf adds itself")
    run, kind, folder = _command(entry, tests, where)
    inputs = _paths(entry.get("inputs"), f"{where}.inputs", whole=True)
    if not inputs:
        raise CheckError(f"{DECLARATION_NAME}: {where}.inputs names no path, so a change would never run it")
    requires = entry.get("requires")
    if requires is not None and (not isinstance(requires, str) or not requires.strip()):
        raise CheckError(f"{DECLARATION_NAME}: {where}.requires must name one program")
    timeout = entry.get("timeout", DEFAULT_TIMEOUT)
    if not _seconds(timeout):
        raise CheckError(f"{DECLARATION_NAME}: {where}.timeout must be a number of seconds")
    cores = _cores(entry, where)
    memory_gib = entry.get("memory_gib", 0)
    if not _whole(memory_gib) or memory_gib < 0:
        raise CheckError(f"{DECLARATION_NAME}: {where}.memory_gib must be a whole number at or above 0")
    lock, lock_places = _lock(entry, where)
    return Step(name, run, inputs, _rung(entry, where), requires, timeout,
                cores=cores, memory_gib=memory_gib, lock=lock, lock_places=lock_places,
                changed=_flag(entry, "changed", where), kind=kind, dir=folder,
                suites=_strings(entry.get("suites", []), f"{where}.suites"),
                covers=_covers(entry["covers"], kind, tests, f"{where}.covers") if "covers" in entry else ())


def _every_kind_run(tests: Tests, steps: tuple[Step, ...]) -> None:
    run = {step.kind for step in steps}
    for kind in tests.kinds:
        if kind.name not in run:
            raise CheckError(f"{DECLARATION_NAME}: no step runs the kind {kind.name} of {SECTION}.tests.kinds: add a "
                             f'step with "kind": "{kind.name}" to {SECTION}.steps, or remove the kind')


def parse(text: str) -> Declaration | None:
    try:
        content = json.loads(text)
    except ValueError as error:
        raise CheckError(f"{DECLARATION_NAME} is not valid JSON: {error}") from None
    if not isinstance(content, dict):
        raise CheckError(f"{DECLARATION_NAME} must hold an object")
    try:
        section = bkf_common.section(content, SECTION)
    except ValueError as error:
        raise CheckError(str(error)) from None
    if section is None:
        return None
    if not isinstance(section, dict):
        raise CheckError(f"{DECLARATION_NAME}: {SECTION} must be an object")
    version = section.get("version")
    if not _whole(version) or version != SECTION_VERSION:
        raise CheckError(f"{DECLARATION_NAME}: {SECTION}.version must be {SECTION_VERSION}")
    _known(section, SECTION_KEYS, SECTION)
    steps = section.get("steps")
    if not isinstance(steps, dict) or not steps:
        raise CheckError(f"{DECLARATION_NAME}: {SECTION}.steps must name at least one step")
    budgets = _budgets(section.get("budgets"))
    tests = _tests(section.get("tests"))
    parsed = tuple(_step(name, entry, tests) for name, entry in steps.items())
    _every_kind_run(tests, parsed)
    suites = section.get("suites")
    if suites is not None and (not isinstance(suites, str) or not suites.strip()):
        raise CheckError(f"{DECLARATION_NAME}: {SECTION}.suites must be a command that prints the name of every suite "
                         "of the repository, one per line")
    return Declaration(
        parsed,
        _paths(section.get("ignore", []), f"{SECTION}.ignore", whole=False),
        _strings(section.get("tools", []), f"{SECTION}.tools"),
        budgets,
        tests,
        suites,
        any("rung" in entry for entry in steps.values()),
    )


def declared(root: Path) -> Declaration | None:
    try:
        text = (root / DECLARATION_NAME).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except UnicodeDecodeError as error:
        raise CheckError(f"{DECLARATION_NAME} is not UTF-8: {error}") from None
    return parse(text)


def declared_at(root: Path, tree: str) -> Declaration | None:
    if not _git(root, "ls-tree", tree, "--", DECLARATION_NAME).strip():
        return None
    return parse(_git(root, "show", f"{tree}:{DECLARATION_NAME}"))


@contextmanager
def _index_of(root: Path, tree: str) -> Iterator[dict[str, str]]:
    with tempfile.TemporaryDirectory(prefix="bkf-check.") as directory:
        environ = {**os.environ, "GIT_INDEX_FILE": str(Path(directory) / "index")}
        _git(root, "read-tree", tree, environ=environ)
        yield environ


def _hashed(listing: str) -> str:
    return hashlib.sha256(listing.encode("utf-8", "surrogateescape")).hexdigest()


@dataclasses.dataclass(frozen=True)
class Listing:
    paths: tuple[bytes, ...]
    entries: tuple[str, ...]


Select = Callable[[Path, str], Iterable[int]]


@functools.lru_cache(maxsize=None)
def _listing(root: Path, tree: str) -> Listing:
    paths: list[bytes] = []
    entries: list[str] = []
    for line in filter(None, _git(root, "ls-tree", "-r", "-z", "--full-tree", tree).split("\0")):
        meta, path = line.split("\t", 1)
        mode, _, digest = meta.split(" ")
        paths.append(os.fsencode(path))
        entries.append(f"{mode} {digest} 0\t{path}\0")
    return Listing(tuple(paths), tuple(entries))


def _at_or_below(paths: tuple[bytes, ...], name: str) -> set[int]:
    path = os.fsencode(name.rstrip("/"))
    found = set(range(bisect_left(paths, path + b"/"), bisect_left(paths, path + b"0")))
    exact = bisect_left(paths, path)
    if not name.endswith("/") and paths[exact:exact + 1] == (path,):
        found.add(exact)
    return found


@functools.lru_cache(maxsize=None)
def _matched(root: Path, tree: str, spec: str) -> frozenset[int]:
    paths = _listing(root, tree).paths
    if spec == WHOLE_REPOSITORY:
        return frozenset(range(len(paths)))
    found = _at_or_below(paths, spec)
    if GLOB_ONLY_GIT_READS.search(spec):
        with _index_of(root, tree) as environ:
            listed = {os.fsencode(path) for path in _git(root, "ls-files", "-z", "--", spec, environ=environ).split("\0")}
        found.update(number for number, path in enumerate(paths) if path in listed)
    elif GLOB_CHARACTER.search(spec):
        pattern = re.compile(re.escape(os.fsencode(spec)).replace(rb"\*", b".*").replace(rb"\?", b"."), re.DOTALL)
        found.update(number for number, path in enumerate(paths) if pattern.fullmatch(path))
    return frozenset(found)


def _named(specs: Iterable[str], files: Iterable[str] = ()) -> Select:
    def select(root: Path, tree: str) -> set[int]:
        paths = _listing(root, tree).paths
        return set().union(*(_matched(root, tree, spec) for spec in specs),
                           *(_at_or_below(paths, name) for name in files))
    return select


def _undeclared(declaration: Declaration) -> Select:
    claimed = {path for step in declaration.steps for path in step.inputs if path != WHOLE_REPOSITORY}
    known = claimed.union(declaration.ignore, (DIAGRAM_NAME,))

    def select(root: Path, tree: str) -> set[int]:
        return set(_everything(root, tree)).difference(*(_matched(root, tree, spec) for spec in known))
    return select


def _everything(root: Path, tree: str) -> Iterable[int]:
    return range(len(_listing(root, tree).paths))


def _listed(root: Path, tree: str, select: Select) -> str:
    entries = _listing(root, tree).entries
    return "".join(entries[number] for number in sorted(select(root, tree)))


def _fingerprint_undeclared(root: Path, tree: str, declaration: Declaration) -> str:
    if any(not step.name.startswith(OWN_PREFIX) for step in declaration.steps):
        for entry in _listing(root, tree).entries:
            if entry.startswith(SUBMODULE_MODE):
                raise CheckError(f"the submodule {entry.split(chr(9), 1)[1]} cannot be checked: bkf check does not see "
                                 "the changes inside a submodule")
    return _hashed(_listed(root, tree, _undeclared(declaration)))


def kind_files(root: Path, tree: str, tests: Tests | None,
               steps: tuple[Step, ...]) -> dict[str, tuple[str, ...]]:
    of_cases = {kind.name for kind in tests.kinds if kind.cases} if tests else set()
    named = [step for step in steps if step.kind is not None and step.kind not in of_cases]
    if not named:
        return {}
    of_kind: dict[str, list[str]] = {}
    for path in map(os.fsdecode, _listing(root, tree).paths):
        kind = kind_of(tests, path)
        if kind is not None:
            of_kind.setdefault(kind.name, []).append(path)
    return {step.name: tuple(of_kind.get(step.kind, ())) for step in named}


def fingerprints(root: Path, tree: str, steps: tuple[Step, ...], files: dict[str, tuple[str, ...]], *,
                 strict: bool = False) -> dict[str, str]:
    found: dict[str, str] = {}
    for step in steps:
        if strict and not step.name.startswith(OWN_PREFIX):
            for path in step.inputs:
                if not _matched(root, tree, path):
                    raise CheckError(
                        f"{DECLARATION_NAME}: {SECTION}.steps.{step.name}.inputs names {path}, which holds no file: "
                        "fix the path, or remove it if the step no longer reads it"
                    )
        of_kind = files.get(step.name, ())
        found[step.name] = _hashed("\0".join((*of_kind, _listed(root, tree, _named(step.inputs, of_kind)))))
    return found


def _require_flows(root: Path, tree: str, step: Step, tests: Tests, files: dict[str, tuple[str, ...]]) -> None:
    where = f"{DECLARATION_NAME}: {SECTION}.steps.{step.name}.covers"
    for flow, paths in step.covers:
        for path in paths:
            if not _matched(root, tree, path):
                raise CheckError(f"{where}[{flow!r}] names {path}, which holds no file: fix the path, or remove it")
    if step.kind is None:
        return
    kind = next(kind for kind in tests.kinds if kind.name == step.kind)
    if not kind.cases:
        known, say = files[step.name], f"is not a file of the kind {kind.name}: write it from the repository root"
    elif kind.list is None:
        return
    else:
        printed = _printed(root / kind.dir, f"tests.kinds.{kind.name}.list", kind.list)
        known, say = tuple(map(str.strip, printed.splitlines())), f"is not a case that {SECTION}.tests.kinds.{kind.name}.list prints"
    for flow, _ in step.covers:
        if flow not in known:
            raise CheckError(f"{where} names the flow {flow!r}, which {say}")


def flow_command(tests: Tests, step: Step, flows: tuple[str, ...]) -> str:
    if step.kind is None:
        return step.run
    kind = next(kind for kind in tests.kinds if kind.name == step.kind)
    return kind_command(kind.run, flows if kind.cases else [posixpath.relpath(path, step.dir) for path in flows])


def _flows_of(root: Path, tree: str, base: str, step: Step, tests: Tests, tools: str) -> dict[str, Flow]:
    of_files = any(kind.name == step.kind and not kind.cases for kind in tests.kinds)
    found = {}
    for name, paths in step.covers:
        own = (name,) if of_files else ()
        content = _hashed(_listed(root, tree, _named(paths, own)))
        key = _hashed("\0".join(("flow", step.name, flow_command(tests, step, (name,)), step.dir, name, content, tools)))
        found[name] = Flow(paths, own, key, changed_files(root, base or EMPTY_TREE, tree, _named(paths, own)))
    return found


def _uncovered(root: Path, tree: str, base: str, step: Step, files: tuple[str, ...],
               flows: dict[str, Flow]) -> tuple[str, ...]:
    read = changed_files(root, base or EMPTY_TREE, tree, _named(step.inputs, files))
    covered = {path for flow in flows.values() for path in flow.changed}
    return tuple(path for path in read if path not in covered)


def _target_tip(root: Path, target: str | None) -> tuple[str, str, str] | None:
    head = merge_git.head_of(root)
    if head is None:
        return None
    try:
        target = target or merge_git.detect_target(root)
    except merge_git.GitError:
        return None
    on_target = merge_git.branch_of(root) == target
    reference = f"refs/remotes/origin/{target}" if on_target else f"refs/heads/{target}"
    label = f"origin/{target}" if on_target else target
    tip = merge_git.ref_sha(root, reference)
    if tip is None and not on_target:
        label = f"origin/{target}"
        tip = merge_git.ref_sha(root, f"refs/remotes/origin/{target}")
    if tip is None:
        return None
    return head, label, tip


def _merge_base(root: Path, head: str, tip: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), "merge-base", head, tip], capture_output=True, text=True, check=False,
    ).stdout.strip()


def _baseline(root: Path, target: str | None) -> tuple[str, list[tuple[str, str]]]:
    found = _target_tip(root, target)
    if found is None:
        return "", []
    head, label, tip = found
    base = _merge_base(root, head, tip)
    commits = [(label, base)] if base else []
    if tip != base:
        commits.append((label, tip))
    return base, commits


def changed_files(root: Path, before: str, after: str, select: Select) -> tuple[str, ...]:
    contents = []
    for tree in (before, after):
        listing = _listing(root, tree)
        contents.append({(listing.paths[number], listing.entries[number]) for number in select(root, tree)})
    return tuple(os.fsdecode(path) for path in sorted({path for path, _ in contents[0] ^ contents[1]}))


def tracked_files(root: Path, tree: str) -> tuple[str, ...]:
    return tuple(map(os.fsdecode, _listing(root, tree).paths))


def all_changes(root: Path, before: str, after: str) -> tuple[str, ...]:
    return changed_files(root, before, after, _everything)


def step_changes(root: Path, before: str, after: str, step: Step) -> tuple[str, ...]:
    return changed_files(root, before, after, _named(step.inputs))


def merge_base(root: Path, target: str | None = None) -> str:
    return _baseline(root, target)[0]


def since_merge_base(root: Path) -> str:
    return _baseline(root, None)[0] or merge_git.head_of(root) or EMPTY_TREE


def touched_by_work(root: Path, base: str | None = None) -> Callable[[str], bool]:
    @functools.cache
    def touched() -> frozenset[str]:
        try:
            before = base or _baseline(root, None)[0]
            if not before:
                return frozenset()
            tree = snapshot_tree(root)
            return frozenset(all_changes(root, before, tree)) & frozenset(tracked_files(root, tree))
        except (CheckError, merge_git.GitError, RunError, OSError):
            return frozenset()

    return lambda path: path in touched()


def _printed(root: Path, key: str, command: str) -> str:
    try:
        result = subprocess.run(
            ["bash", "-c", command], cwd=root, capture_output=True, text=True, check=False,
            stdin=subprocess.DEVNULL, timeout=TOOLS_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise CheckError(f"{DECLARATION_NAME}: the {SECTION}.{key} command took over {TOOLS_TIMEOUT} seconds: "
                         f"{command}") from None
    if result.returncode != 0:
        raise CheckError(f"{DECLARATION_NAME}: the {SECTION}.{key} command failed: {command}: {result.stderr.strip()}")
    return result.stdout


def require_placed_suites(root: Path, declaration: Declaration) -> None:
    if declaration.suites is None:
        return
    printed = dict.fromkeys(filter(None, map(str.strip, _printed(root, "suites", declaration.suites).splitlines())))
    owned = {name for step in declaration.steps for name in step.suites}
    problems = []
    unplaced = [name for name in printed if name not in owned]
    if unplaced:
        problems.append(f"no step owns these suites that {SECTION}.suites prints: {', '.join(unplaced)}. Give each a "
                        f'step with a "rung" ({RUNG_NAMES}) and name it in that step\'s "suites": [NAME, ...]')
    for step in declaration.steps:
        unknown = [name for name in step.suites if name not in printed]
        if unknown:
            problems.append(f"{SECTION}.steps.{step.name}.suites names {', '.join(unknown)}, which {SECTION}.suites "
                            "does not print: write each name as the command prints it, or remove it")
    if problems:
        raise CheckError(f"{DECLARATION_NAME}: " + "; ".join(problems))


def _tool_versions(root: Path, commands: tuple[str, ...]) -> str:
    lines = [platform.platform()]
    for command in commands:
        lines.append(f"{command}\n{_printed(root, 'tools', command)}")
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def start_identity(root: Path, step: Step, tools: str) -> str:
    return _hashed(json.dumps([str(root), step.name, step.run, step.kind, step.dir, step.inputs, tools]))


def has_tree(root: Path, tree: str) -> bool:
    try:
        _listing(root, tree)
    except CheckError:
        return False
    return True


def _changes_of(plan: Plan, step: Step, base: str, store: check_store.Store | None, forced: bool) -> Changes:
    read = store.start(plan.root, step.name) if store else None
    usable = (not forced and read is not None and read.identity == start_identity(plan.root, step, plan.tools)
              and check_store.age_of(read.at) is not None and store.proof_age(read.proof) is not None
              and has_tree(plan.root, read.tree))
    since = read if usable else None
    before = since.tree if since else base or EMPTY_TREE
    return Changes(changed_files(plan.root, before, plan.tree, _everything), read, since)


def build(root: Path, declaration: Declaration, target: str | None = None, fast: bool = False,
          store: check_store.Store | None = None, forced: bool = False) -> Plan:
    tree = snapshot_tree(root)
    files = kind_files(root, tree, declaration.tests, declaration.steps)
    current = fingerprints(root, tree, declaration.steps, files, strict=True)
    unchanged: dict[str, str] = {}
    base, commits = _baseline(root, target)
    unclaimed_since = [changed_files(root, commit, tree, _undeclared(declaration)) for _, commit in commits]
    for (label, commit), unclaimed in zip(commits, unclaimed_since):
        try:
            before = declared_at(root, commit)
        except CheckError:
            continue
        if unclaimed or before is None or before.tools != declaration.tools:
            continue
        same = tuple(step for step in declaration.steps if step in before.steps)
        files_before = kind_files(root, commit, before.tests, same)
        for name, value in fingerprints(root, commit, same, files_before).items():
            if value == current[name] and files.get(name) != ():
                unchanged.setdefault(name, label)
    nothing_unchanged_for = unclaimed_since[0] if unclaimed_since and all(unclaimed_since) else ()
    tools = _tool_versions(root, declaration.tools)
    covering = tuple(step for step in declaration.steps if step.covers)
    for step in covering:
        _require_flows(root, tree, step, declaration.tests, files)
    flows = {step.name: _flows_of(root, tree, base, step, declaration.tests, tools) for step in covering}
    uncovered = {step.name: _uncovered(root, tree, base, step, files.get(step.name, ()), flows[step.name])
                 for step in covering if not runs_at(step, Rung.PIECE)}
    plan = Plan(root, declaration, tree, current, unchanged, nothing_unchanged_for,
                _fingerprint_undeclared(root, tree, declaration), tools,
                fast=fast, files=files, flows=flows,
                uncovered={name: paths for name, paths in uncovered.items() if paths})
    if not fast:
        return plan
    changes = {step.name: _changes_of(plan, step, base, store, forced) for step in declaration.steps if step.changed}
    return dataclasses.replace(plan, changes=changes)


def content_key_of(plan: Plan, step: Step) -> str:
    parts = (step.name, step.run, plan.fingerprints[step.name], plan.undeclared)
    if step.kind is not None:
        parts = (*parts, step.dir)
    return _hashed("\0".join(parts))


def key_of(plan: Plan, step: Step, fast: bool = False) -> str:
    parts = (content_key_of(plan, step), plan.tools)
    if fast and step.changed:
        parts = (*parts, FAST)
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def flow_red_key(plan: Plan, step: Step, flow: str) -> str:
    declared = next(each for each in plan.declaration.steps if each.name == step.name)
    return _hashed("\0".join((plan.flows[step.name][flow].key, content_key_of(plan, declared))))


def edited_since(plan: Plan, step: Step) -> tuple[str, ...]:
    tree = snapshot_tree(plan.root)
    if tree == plan.tree:
        return ()
    if step.flows:
        of_step = [plan.flows[step.name][name] for name in step.flows]
        covered = _named([path for flow in of_step for path in flow.paths], [path for flow in of_step for path in flow.own])
        return changed_files(plan.root, plan.tree, tree, covered)
    read = changed_files(plan.root, plan.tree, tree, _named(step.inputs, plan.files.get(step.name, ())))
    undeclared = changed_files(plan.root, plan.tree, tree, _undeclared(plan.declaration))
    return tuple(sorted({*read, *undeclared}))


def missing_program(step: Step) -> bool:
    return step.requires is not None and shutil.which(step.requires) is None
