from __future__ import annotations

import argparse
import os
import posixpath
import shlex
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

import bkf_check
import check_plan
import merge_git
import nearest_tests
import session_prepare
from bkf_common import DECLARATION_NAME
from check_store import Store
from unit_diffbase import snapshot_tree
from unit_errors import RunError
from unit_gate import unit_sandbox_refusal

EXIT_OK = 0
EXIT_RED = 1
EXIT_REFUSED = 2


class Refused(Exception):
    pass


def _repo_path(root: Path, name: str, placed: bool) -> str:
    path = Path(name)
    if path.is_dir():
        whole = "bkf test with no file picks the nearest" if placed else "bkf check STEP runs a whole kind"
        raise Refused(f"bkf test takes test files, not folders: {whole} (got {name})")
    if not path.is_file():
        raise Refused(f"bkf test: there is no file {name}")
    located = path.parent.resolve() / path.name
    if not located.is_relative_to(root):
        raise Refused(f"bkf test: {name} is outside the repository {root}")
    return located.relative_to(root).as_posix()


def _kind_of(tests: check_plan.Tests, name: str, path: str) -> check_plan.Kind:
    found = check_plan.kind_of(tests, path)
    if found is not None:
        return found
    kinds = "; ".join(f"{kind.name} ({', '.join(kind.files)})" for kind in tests.kinds if not kind.cases)
    raise Refused(f"bkf test: {name} matches no kind of check.tests in {DECLARATION_NAME}; the kinds are "
                  f"{kinds or 'none of test files'}")


def _file(root: Path, declaration: check_plan.Declaration, name: str) -> tuple[check_plan.Kind, str]:
    tests = declaration.tests
    try:
        path = _repo_path(root, name, declaration.placed)
        kind = _kind_of(tests, name, path)
    except Refused as error:
        forms = check_plan.case_forms(tests)
        hint = f"\nbkf test: to run named cases of a suite: {' or '.join(forms)}" if forms else ""
        raise Refused(f"{error}{hint}") from None
    return kind, posixpath.relpath(path, kind.dir)


def _case(kind: check_plan.Kind, case: str) -> tuple[check_plan.Kind, str]:
    if not check_plan.CASE_NAME.fullmatch(case):
        raise Refused(f"bkf test: {case!r} is not a case name of the kind {kind.name}: {check_plan.CASE_FORM}")
    return kind, case


def _groups(root: Path, declaration: check_plan.Declaration,
            names: list[str]) -> list[tuple[check_plan.Kind, list[str]]]:
    tests = declaration.tests
    grouped: dict[str, list[str]] = {}
    for name in names:
        case = check_plan.case_of(tests, name)
        kind, argument = _file(root, declaration, name) if case is None else _case(*case)
        grouped.setdefault(kind.name, []).append(argument)
    if len(names) > tests.max_files:
        more = "bkf check --fast when the piece is done" if declaration.placed else "bkf check to run more"
        raise Refused(f"bkf test: {len(names)} files and cases are more than check.tests.max_files "
                      f"({tests.max_files}): pass fewer, or run {more}")
    groups = [(kind, grouped[kind.name]) for kind in tests.kinds if kind.name in grouped]
    for kind, _ in groups:
        if not (root / kind.dir).is_dir():
            raise Refused(f"bkf test: {DECLARATION_NAME}: check.tests.kinds.{kind.name}.dir names {kind.dir}, "
                          "which is not a folder: fix the path")
    return groups


def _run(root: Path, declaration: check_plan.Declaration, store: Store, kind: check_plan.Kind,
         arguments: list[str], asked: str | None) -> tuple[bool, tuple[str, float, float]]:
    command = check_plan.kind_command(kind.run, arguments)
    print(f"bkf test: {kind.name}: {command}", flush=True)
    started = time.monotonic()
    code = subprocess.run(["bash", "-c", command], cwd=root / kind.dir, stdin=subprocess.DEVNULL, check=False).returncode
    step = next(step.name for step in declaration.steps if step.kind == kind.name)
    seconds = time.monotonic() - started
    store.record({"at": int(time.time()), "step": step, "kind": kind.name,
                  "seconds": round(seconds, 1),
                  "status": bkf_check.PASSED if code == 0 else f"{bkf_check.EXIT_PREFIX}{code}",
                  "files": len(arguments), "mode": bkf_check.TEST_MODE, "whole": False,
                  **bkf_check.asked_entry(asked)})
    return code == 0, (step, started, seconds)


def _run_groups(root: Path, declaration: check_plan.Declaration, store: Store,
                groups: list[tuple[check_plan.Kind, list[str]]], asked: str | None,
                steps: Sequence[bkf_check.Result] = ()) -> bool:
    ran = [_run(root, declaration, store, kind, arguments, asked) for kind, arguments in groups]
    if steps or ran:
        bkf_check.record_run(store, bkf_check.TEST_MODE, steps, [timing for _, timing in ran], asked)
    return all(passed for passed, _ in ran)


def _rung_of(declaration: check_plan.Declaration, kind: check_plan.Kind) -> check_plan.Rung:
    return min(step.rung for step in declaration.steps if step.kind == kind.name)


def _picked_files(root: Path, declaration: check_plan.Declaration, tree: str,
                  changed: tuple[str, ...]) -> list[tuple[check_plan.Kind, list[str]]]:
    tests = declaration.tests
    here = {kind.name for kind in tests.kinds if not kind.cases
            and any(step.kind == kind.name and check_plan.runs_at(step, check_plan.Rung.PIECE)
                    for step in declaration.steps)}
    candidates = []
    touched = check_plan.touched_by_work(root)
    files = check_plan.tracked_files(root, tree)
    for path in files:
        kind = check_plan.kind_of(tests, path)
        if kind is None:
            continue
        if kind.name in here:
            candidates.append(path)
        elif path in changed:
            own = f"; `bkf test {shlex.quote(os.path.relpath(root / path))}` runs it" if touched(path) else ""
            print(f"bkf test: {path} changed, and its kind {kind.name} runs at the "
                  f"{_rung_of(declaration, kind).key} rung: left to it{own}")
    picks = nearest_tests.nearest(root, changed, candidates, files)
    left = picks[tests.max_files:]
    if left:
        print(f"bkf test: check.tests.max_files is {tests.max_files}, so {len(left)} more test files are left to "
              f"bkf merge, from {left[0].path}")
    grouped: dict[str, list[str]] = {}
    for pick in picks[:tests.max_files]:
        print(f"bkf test: {pick.path}: {pick.reason}")
        kind = check_plan.kind_of(tests, pick.path)
        grouped.setdefault(kind.name, []).append(posixpath.relpath(pick.path, kind.dir))
    return [(kind, grouped[kind.name]) for kind in tests.kinds if kind.name in grouped]


def _picked_steps(root: Path, declaration: check_plan.Declaration, store: Store, before: str, tree: str) -> list[str]:
    history = store.past()
    names = []
    for step in declaration.steps:
        if step.kind is not None or not check_plan.runs_at(step, check_plan.Rung.PIECE):
            continue
        changed = check_plan.step_changes(root, before, tree, step)
        seconds = bkf_check.test_seconds(history, step) if changed else None
        if seconds is not None:
            print(f"bkf test: step {step.name}: its inputs changed ({changed[0]}), and it takes {seconds:.0f}s")
            names.append(step.name)
    return names


def _pick_and_run(root: Path, declaration: check_plan.Declaration, asked: str | None) -> int:
    store = bkf_check.open_store(root)
    tree = snapshot_tree(root)
    before = store.tested(root)
    if before is None or not check_plan.has_tree(root, before):
        before = check_plan.since_merge_base(root)
    changed = check_plan.all_changes(root, before, tree)
    groups = _picked_files(root, declaration, tree, changed)
    steps = _picked_steps(root, declaration, store, before, tree)
    steps_green, results = bkf_check.run_for_test(root, declaration, steps, store, asked) if steps else (True, [])
    green = _run_groups(root, declaration, store, groups, asked, results) and steps_green
    if not (groups or steps):
        print(f"bkf test: nothing to run: no test or quick step is near the {len(changed)} changed files")
    if green:
        store.keep_tested(root, tree)
    return EXIT_OK if green else EXIT_RED


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bkf test",
        description="While you write, run bkf test with no argument: it runs the tests and quick steps nearest to what "
                    "changed since its last green run. Name a file or a case only to run one you chose yourself, such as "
                    "one you are writing. Each file belongs to the first "
                    f"kind of check.tests in {DECLARATION_NAME} whose globs match it, KIND:CASE names a case of a "
                    "kind of cases, and each kind's run command gets its files or cases once.",
        epilog="exit status: 0 every kind passed, 1 a kind failed, 2 refused with nothing run",
    )
    parser.add_argument("files", nargs="*", metavar="FILE|KIND:CASE",
                        help="a test file, not a folder, or a case of a kind of cases")
    parser.add_argument("--asked", metavar="WORDS", type=bkf_check.asked_words,
                        help="the user's own words asking for this run, kept in the history")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    refusal = unit_sandbox_refusal("bkf test", "blocks what tests need", ".plan-porteiro/ponte bkf test [FILE...]")
    if refusal:
        print(f"{refusal} A named case of a suite is KIND:CASE in place of FILE.", file=sys.stderr)
        return EXIT_REFUSED
    top = merge_git.toplevel(os.getcwd())
    if top is None:
        print("bkf test: run it inside a git repository", file=sys.stderr)
        return EXIT_REFUSED
    root = Path(top).resolve()
    try:
        declaration = check_plan.declared(root)
        if declaration is None:
            raise Refused(f"bkf test: declare tests in the check section of {DECLARATION_NAME}")
        if not args.files:
            return _pick_and_run(root, declaration, args.asked)
        groups = _groups(root, declaration, args.files)
    except (check_plan.CheckError, merge_git.GitError, RunError, session_prepare.PrepareError) as error:
        print(f"bkf test: {error}", file=sys.stderr)
        return EXIT_REFUSED
    except Refused as error:
        print(error, file=sys.stderr)
        return EXIT_REFUSED
    store = bkf_check.open_store(root)
    return EXIT_OK if _run_groups(root, declaration, store, groups, args.asked) else EXIT_RED
