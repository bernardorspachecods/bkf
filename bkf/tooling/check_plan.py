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
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import merge_git
import bkf_common
from bkf_common import DECLARATION_NAME
from unit_diffbase import snapshot_tree

SECTION = "check"
SECTION_VERSIONS = (1, 2)
OWN_PREFIX = "bkf-"
DEFAULT_TIMEOUT = 1800
TOOLS_TIMEOUT = 60
SUBMODULE_MODE = "160000 "
WHOLE_REPOSITORY = "."
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
FAST = "fast"
SECTION_KEYS = {"version", "tools", "ignore", "steps"}
VERSION_2_SECTION_KEYS = {"budgets", "tests"}
STEP_KEYS = {"run", "inputs", "slow", "commit", "requires", "timeout", "cores", "memory_gib", "lock",
             "changed"}
VERSION_2_STEP_KEYS = {"ci", "kind"}
FILES_PLACEHOLDER = "{files}"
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
    always: bool = False
    cores: tuple[int, int] = (1, 1)
    memory_gib: int = 0
    lock: str | None = None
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


@dataclasses.dataclass(frozen=True)
class Tests:
    max_files: int
    kinds: tuple[Kind, ...]


@dataclasses.dataclass(frozen=True)
class Declaration:
    steps: tuple[Step, ...]
    ignore: tuple[str, ...] = ()
    tools: tuple[str, ...] = ()
    version: int = 1
    budgets: Budgets | None = None
    tests: Tests | None = None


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
    changed: tuple[str, ...] = ()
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
        raise CheckError(f"{DECLARATION_NAME}: {where} has unknown keys: {', '.join(unknown)}")


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _seconds(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and 0 < value < float("inf")


def _versioned(entry: dict[str, Any], keys: set[str], added: set[str], version: int, where: str) -> None:
    if version == 1:
        early = sorted(added & set(entry))
        if early:
            raise CheckError(f"{DECLARATION_NAME}: {', '.join(f'{where}.{key}' for key in early)} needs "
                             f"{SECTION}.version 2")
    _known(entry, keys | added, where)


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
    entry = _object(value, where, {"files", "run", "dir"})
    files = _strings(entry.get("files"), f"{where}.files")
    if not files:
        raise CheckError(f"{DECLARATION_NAME}: {where}.files must be a non-empty list of non-empty strings")
    run = entry.get("run")
    if not isinstance(run, str) or run.count(FILES_PLACEHOLDER) != 1:
        raise CheckError(f"{DECLARATION_NAME}: {where}.run must be a command with {FILES_PLACEHOLDER} exactly once")
    return Kind(name, files, run, _folder(entry.get("dir", WHOLE_REPOSITORY), f"{where}.dir"))


def _tests(value: Any) -> Tests:
    where = f"{SECTION}.tests"
    entry = _object(value, where, {"max_files", "kinds"})
    max_files = entry.get("max_files")
    if not _whole(max_files) or max_files < 1:
        raise CheckError(f"{DECLARATION_NAME}: {where}.max_files must be a whole number at or above 1")
    kinds = entry.get("kinds")
    if not isinstance(kinds, dict) or not kinds:
        raise CheckError(f"{DECLARATION_NAME}: {where}.kinds must be an object with at least one kind")
    return Tests(max_files, tuple(_kind(name, kind) for name, kind in kinds.items()))


@functools.lru_cache(maxsize=None)
def _glob_pattern(glob: str) -> re.Pattern[str]:
    parts = re.split(GLOB_SPLIT, glob)
    return re.compile("".join(GLOB_TOKENS.get(part, re.escape(part)) for part in parts), re.DOTALL)


def matches(glob: str, path: str) -> bool:
    return _glob_pattern(glob).fullmatch(path) is not None


def kind_command(run: str, files: list[str] | tuple[str, ...]) -> str:
    return run.replace(FILES_PLACEHOLDER, shlex.join(files))


def kind_of(tests: Tests, path: str) -> Kind | None:
    return next((kind for kind in tests.kinds if any(matches(glob, path) for glob in kind.files)), None)


def _command(entry: dict[str, Any], tests: Tests | None, where: str) -> tuple[str, str | None, str]:
    if "kind" not in entry:
        run = entry.get("run")
        if not isinstance(run, str) or not run.strip():
            either = "" if tests is None else f", or name a kind of {SECTION}.tests in {where}.kind instead"
            raise CheckError(f"{DECLARATION_NAME}: {where}.run must be a command{either}")
        return run, None, WHOLE_REPOSITORY
    if "run" in entry:
        raise CheckError(f"{DECLARATION_NAME}: {where} has both run and kind: keep kind to run the kind's command on "
                         "its files, or run for any other command")
    kinds = {kind.name: kind for kind in tests.kinds} if tests else {}
    name = entry["kind"]
    if not isinstance(name, str) or name not in kinds:
        raise CheckError(f"{DECLARATION_NAME}: {where}.kind must name a kind of {SECTION}.tests.kinds, one of: "
                         f"{', '.join(kinds)}")
    return kinds[name].run, name, kinds[name].dir


def _cores(entry: dict[str, Any], where: str) -> tuple[int, int]:
    value = entry.get("cores", [1, 1])
    if not isinstance(value, list) or len(value) != 2 or not all(_whole(item) for item in value) or not 1 <= value[0] <= value[1]:
        raise CheckError(f"{DECLARATION_NAME}: {where}.cores must be [min, max], whole numbers with 1 <= min <= max")
    return value[0], value[1]


def _step(name: str, entry: Any, version: int, tests: Tests | None) -> Step:
    where = f"{SECTION}.steps.{name}"
    if not isinstance(entry, dict):
        raise CheckError(f"{DECLARATION_NAME}: {where} must be an object")
    _versioned(entry, STEP_KEYS, VERSION_2_STEP_KEYS, version, where)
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
    lock = entry.get("lock")
    if lock is not None and (not isinstance(lock, str) or not lock.strip()):
        raise CheckError(f"{DECLARATION_NAME}: {where}.lock must be a non-empty name")
    slow, ci = _flag(entry, "slow", where), _flag(entry, "ci", where)
    if slow and ci:
        raise CheckError(f"{DECLARATION_NAME}: {where}.ci and {where}.slow cannot both be true: keep ci for a step only "
                         "CI runs, or slow for one a full bkf check runs")
    return Step(name, run, inputs, slow, _flag(entry, "commit", where), requires, timeout,
                cores=cores, memory_gib=memory_gib, lock=lock, changed=_flag(entry, "changed", where), ci=ci,
                kind=kind, dir=folder)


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
    if not _whole(version) or version not in SECTION_VERSIONS:
        raise CheckError(f"{DECLARATION_NAME}: {SECTION}.version must be {' or '.join(map(str, SECTION_VERSIONS))}")
    _versioned(section, SECTION_KEYS, VERSION_2_SECTION_KEYS, version, SECTION)
    steps = section.get("steps")
    if not isinstance(steps, dict) or not steps:
        raise CheckError(f"{DECLARATION_NAME}: {SECTION}.steps must name at least one step")
    budgets = None if version == 1 else _budgets(section.get("budgets"))
    tests = None if version == 1 else _tests(section.get("tests"))
    parsed = tuple(_step(name, entry, version, tests) for name, entry in steps.items())
    if tests is not None:
        _every_kind_run(tests, parsed)
    return Declaration(
        parsed,
        _paths(section.get("ignore", []), f"{SECTION}.ignore", whole=False),
        _strings(section.get("tools", []), f"{SECTION}.tools"),
        version,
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


def version_of(root: Path) -> int | None:
    declaration = declared(root)
    return None if declaration is None else declaration.version


@contextmanager
def _index_of(root: Path, tree: str) -> Iterator[dict[str, str]]:
    with tempfile.TemporaryDirectory(prefix="bkf-check.") as directory:
        environ = {**os.environ, "GIT_INDEX_FILE": str(Path(directory) / "index")}
        _git(root, "read-tree", tree, environ=environ)
        yield environ


def _hashed(listing: str) -> str:
    return hashlib.sha256(listing.encode("utf-8", "surrogateescape")).hexdigest()


def _fingerprint_undeclared(root: Path, tree: str, declaration: Declaration) -> str:
    declares = any(not step.name.startswith(OWN_PREFIX) for step in declaration.steps)
    with _index_of(root, tree) as environ:
        for entry in _git(root, "ls-files", "-s", "-z", environ=environ).split("\0"):
            if declares and entry.startswith(SUBMODULE_MODE):
                raise CheckError(f"the submodule {entry.split(chr(9), 1)[1]} cannot be checked: bkf check does not see "
                                 "the changes inside a submodule")
        return _hashed(_git(root, "ls-files", "-s", "-z", "--", WHOLE_REPOSITORY, *_undeclared(declaration),
                            environ=environ))


def kind_files(root: Path, tree: str, tests: Tests | None,
               steps: tuple[Step, ...]) -> dict[str, tuple[str, ...]]:
    named = [step for step in steps if step.kind is not None]
    if not named:
        return {}
    with _index_of(root, tree) as environ:
        tracked = _git(root, "ls-files", "-z", environ=environ).split("\0")
    of_kind: dict[str, list[str]] = {}
    for path in filter(None, tracked):
        kind = kind_of(tests, path)
        if kind is not None:
            of_kind.setdefault(kind.name, []).append(path)
    return {step.name: tuple(of_kind.get(step.kind, ())) for step in named}


def _literal(paths: tuple[str, ...]) -> list[str]:
    return [f":(literal){path}" for path in paths]


def fingerprints(root: Path, tree: str, steps: tuple[Step, ...], files: dict[str, tuple[str, ...]], *,
                 strict: bool = False) -> dict[str, str]:
    found: dict[str, str] = {}
    with _index_of(root, tree) as environ:
        for step in steps:
            if strict and not step.name.startswith(OWN_PREFIX):
                for path in step.inputs:
                    if not _git(root, "ls-files", "-z", "--", path, environ=environ):
                        raise CheckError(
                            f"{DECLARATION_NAME}: {SECTION}.steps.{step.name}.inputs names {path}, which holds no file: "
                            "fix the path, or remove it if the step no longer reads it"
                        )
            of_kind = files.get(step.name, ())
            listing = _git(root, "ls-files", "-s", "-z", "--", *step.inputs, *_literal(of_kind), environ=environ)
            found[step.name] = _hashed("\0".join((*of_kind, listing)))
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


def _baseline_commits(root: Path, target: str | None) -> list[tuple[str, str]]:
    found = _target_tip(root, target)
    if found is None:
        return []
    head, label, tip = found
    base = _merge_base(root, head, tip)
    commits = [(label, base)] if base else []
    if tip != base:
        commits.append((label, tip))
    return commits


def _undeclared(declaration: Declaration) -> list[str]:
    claimed = [
        path for step in declaration.steps for path in step.inputs
        if path != WHOLE_REPOSITORY
    ]
    return [f":(exclude){path}" for path in (*claimed, *declaration.ignore)]


def changed_files(root: Path, before: str, after: str, *paths: str) -> tuple[str, ...]:
    listing = _git(root, "diff", "--name-only", "--no-renames", "-z", before, after, "--", *paths)
    return tuple(name for name in listing.split("\0") if name)


def _unclaimed(root: Path, base: str, tree: str, declaration: Declaration) -> tuple[str, ...]:
    return changed_files(root, base, tree, WHOLE_REPOSITORY, *_undeclared(declaration))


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


def _changed_since_base(root: Path, target: str | None, tree: str) -> tuple[str, ...]:
    found = _target_tip(root, target)
    base = _merge_base(root, found[0], found[2]) if found else ""
    return changed_files(root, base or EMPTY_TREE, tree, WHOLE_REPOSITORY)


def build(root: Path, declaration: Declaration, target: str | None = None, fast: bool = False) -> Plan:
    tree = snapshot_tree(root)
    files = kind_files(root, tree, declaration.tests, declaration.steps)
    current = fingerprints(root, tree, declaration.steps, files, strict=True)
    unchanged: dict[str, str] = {}
    commits = _baseline_commits(root, target)
    unclaimed_since = [_unclaimed(root, commit, tree, declaration) for _, commit in commits]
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
    listed = any(step.changed for step in declaration.steps)
    changed = _changed_since_base(root, target, tree) if listed else ()
    return Plan(root, declaration, tree, current, unchanged, nothing_unchanged_for,
                _fingerprint_undeclared(root, tree, declaration), _tool_versions(root, declaration.tools),
                fast=fast, changed=changed, files=files)


def key_of(plan: Plan, step: Step, fast: bool = False) -> str:
    parts = (step.name, step.run, plan.fingerprints[step.name], plan.undeclared, plan.tools)
    if step.kind is not None:
        parts = (*parts, step.dir)
    if fast and step.changed:
        parts = (*parts, FAST, _hashed("\n".join(plan.changed)))
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def edited_since(plan: Plan, step: Step) -> tuple[str, ...]:
    tree = snapshot_tree(plan.root)
    if tree == plan.tree:
        return ()
    read = changed_files(plan.root, plan.tree, tree, *step.inputs, *_literal(plan.files.get(step.name, ())))
    undeclared = changed_files(plan.root, plan.tree, tree, WHOLE_REPOSITORY, *_undeclared(plan.declaration))
    return tuple(sorted({*read, *undeclared}))


def missing_program(step: Step) -> bool:
    return step.requires is not None and shutil.which(step.requires) is None
