from __future__ import annotations

import argparse
import os
import posixpath
import subprocess
import sys
from pathlib import Path

import check_plan
import merge_git
from bkf_common import DECLARATION_NAME
from unit_gate import unit_sandbox_refusal

EXIT_OK = 0
EXIT_RED = 1
EXIT_REFUSED = 2


class Refused(Exception):
    pass


def _repo_path(root: Path, name: str) -> str:
    path = Path(name)
    if path.is_dir():
        raise Refused(f"bkf test takes test files, not folders: bkf check STEP runs a whole kind (got {name})")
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


def _file(root: Path, tests: check_plan.Tests, name: str) -> tuple[check_plan.Kind, str]:
    try:
        path = _repo_path(root, name)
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


def _groups(root: Path, tests: check_plan.Tests, names: list[str]) -> list[tuple[check_plan.Kind, list[str]]]:
    grouped: dict[str, list[str]] = {}
    for name in names:
        case = check_plan.case_of(tests, name)
        kind, argument = _file(root, tests, name) if case is None else _case(*case)
        grouped.setdefault(kind.name, []).append(argument)
    if len(names) > tests.max_files:
        raise Refused(f"bkf test: {len(names)} files and cases are more than check.tests.max_files "
                      f"({tests.max_files}): pass fewer, or run bkf check to run more")
    groups = [(kind, grouped[kind.name]) for kind in tests.kinds if kind.name in grouped]
    for kind, _ in groups:
        if not (root / kind.dir).is_dir():
            raise Refused(f"bkf test: {DECLARATION_NAME}: check.tests.kinds.{kind.name}.dir names {kind.dir}, "
                          "which is not a folder: fix the path")
    return groups


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bkf test",
        description="Run the test files you are writing, or named cases of a suite. Each file belongs to the first "
                    f"kind of check.tests in {DECLARATION_NAME} whose globs match it, KIND:CASE names a case of a "
                    "kind of cases, and each kind's run command gets its files or cases once.",
        epilog="exit status: 0 every kind passed, 1 a kind failed, 2 refused with nothing run",
    )
    parser.add_argument("files", nargs="+", metavar="FILE|KIND:CASE",
                        help="a test file, not a folder, or a case of a kind of cases")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    refusal = unit_sandbox_refusal("bkf test", "blocks what tests need", ".plan-porteiro/ponte bkf test FILE...")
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
        groups = _groups(root, declaration.tests, args.files)
    except check_plan.CheckError as error:
        print(f"bkf test: {error}", file=sys.stderr)
        return EXIT_REFUSED
    except Refused as error:
        print(error, file=sys.stderr)
        return EXIT_REFUSED
    status = EXIT_OK
    for kind, arguments in groups:
        command = check_plan.kind_command(kind.run, arguments)
        print(f"bkf test: {kind.name}: {command}", flush=True)
        if subprocess.run(["bash", "-c", command], cwd=root / kind.dir, stdin=subprocess.DEVNULL,
                          check=False).returncode != 0:
            status = EXIT_RED
    return status
