from __future__ import annotations

import dataclasses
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
SECTION_KEYS = {"version", "tools", "ignore", "steps", "budgets", "tests"}
STEP_KEYS = {"run", "inputs", "slow", "commit", "requires", "timeout", "cores", "memory_gib", "lock",
             "lock_places", "changed", "ci", "kind"}
FILES_PLACEHOLDER = "{files}"
CASES_PLACEHOLDER = "{cases}"
CASE_KIND_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
CASE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]*")
CASE_FORM = "a case name starts with a letter or digit and holds only letters, digits and . _ : -"
GLOB_TOKENS = {"**/": "(?:[^/]+/)*", "**": ".*", "*": "[^/]*", "?": "[^/]"}
GLOB_SPLIT = r"((?<![^/])\*\*/|\*\*|\*|\?)"


class CheckError(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class Step:
    name: str
    run: str
    inputs: tuple[str, ...]
    slow: bool = False
    commit: bool = False
    requires: str | None = None
    timeout: float = DEFAULT_TIMEOUT
    cores: tuple[int, int] = (1, 1)
    memory_gib: int = 0
    lock: str | None = None
    lock_places: int | None = None
    changed: bool = False
    ci: bool = False
    kind: str | None = None
    dir: str = WHOLE_REPOSITORY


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


@dataclasses.dataclass(frozen=True)
class Changes:
    paths: tuple[str, ...]
    read: check_store.Start | None
    since: check_store.Start | None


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
    entry = _object(value, where, {"files", "cases", "run", "dir"})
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
    return Kind(name, files, run, _folder(entry.get("dir", WHOLE_REPOSITORY), f"{where}.dir"))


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
    slow, ci = _flag(entry, "slow", where), _flag(entry, "ci", where)
    if slow and ci:
        raise CheckError(f"{DECLARATION_NAME}: {where}.ci and {where}.slow cannot both be true: keep ci for a step only "
                         "CI runs, or slow for one a full bkf check runs")
    return Step(name, run, inputs, slow, _flag(entry, "commit", where), requires, timeout,
                cores=cores, memory_gib=memory_gib, lock=lock, lock_places=lock_places,
                changed=_flag(entry, "changed", where), ci=ci, kind=kind, dir=folder)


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
    return Declaration(
        parsed,
        _paths(section.get("ignore", []), f"{SECTION}.ignore", whole=False),
        _strings(section.get("tools", []), f"{SECTION}.tools"),
        budgets,
        tests,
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


def _read_by(step: Step, files: tuple[str, ...]) -> Select:
    def select(root: Path, tree: str) -> set[int]:
        paths = _listing(root, tree).paths
        return set().union(*(_matched(root, tree, spec) for spec in step.inputs),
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
        found[step.name] = _hashed("\0".join((*of_kind, _listed(root, tree, _read_by(step, of_kind)))))
    return found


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


def _tool_versions(root: Path, commands: tuple[str, ...]) -> str:
    lines = [platform.platform()]
    for command in commands:
        try:
            result = subprocess.run(
                ["bash", "-c", command], cwd=root, capture_output=True, text=True, check=False,
                stdin=subprocess.DEVNULL, timeout=TOOLS_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            raise CheckError(f"{DECLARATION_NAME}: the {SECTION}.tools command took over {TOOLS_TIMEOUT} seconds: "
                             f"{command}") from None
        if result.returncode != 0:
            raise CheckError(f"{DECLARATION_NAME}: the {SECTION}.tools command failed: {command}: {result.stderr.strip()}")
        lines.append(f"{command}\n{result.stdout}")
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def start_identity(root: Path, step: Step, tools: str) -> str:
    return _hashed(json.dumps([str(root), step.name, step.run, step.kind, step.dir, step.inputs, tools]))


def _has_tree(root: Path, tree: str) -> bool:
    try:
        _listing(root, tree)
    except CheckError:
        return False
    return True


def _changes_of(plan: Plan, step: Step, base: str, store: check_store.Store | None, forced: bool) -> Changes:
    read = store.start(plan.root, step.name) if store else None
    usable = (not forced and read is not None and read.identity == start_identity(plan.root, step, plan.tools)
              and check_store.age_of(read.at) is not None and store.proof_age(read.proof) is not None
              and _has_tree(plan.root, read.tree))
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
    plan = Plan(root, declaration, tree, current, unchanged, nothing_unchanged_for,
                _fingerprint_undeclared(root, tree, declaration), _tool_versions(root, declaration.tools),
                fast=fast, files=files)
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


def edited_since(plan: Plan, step: Step) -> tuple[str, ...]:
    tree = snapshot_tree(plan.root)
    if tree == plan.tree:
        return ()
    read = changed_files(plan.root, plan.tree, tree, _read_by(step, plan.files.get(step.name, ())))
    undeclared = changed_files(plan.root, plan.tree, tree, _undeclared(plan.declaration))
    return tuple(sorted({*read, *undeclared}))


def missing_program(step: Step) -> bool:
    return step.requires is not None and shutil.which(step.requires) is None
