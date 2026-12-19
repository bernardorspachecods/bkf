from __future__ import annotations

import argparse
import os
import posixpath
import re
import shlex
import subprocess
import sys
from pathlib import Path

import check_plan
import merge_git
from bkf_common import DECLARATION_NAME

EXIT_OK = 0
EXIT_RED = 1
EXIT_REFUSED = 2
GLOB_TOKENS = {"**/": "(?:[^/]+/)*", "**": ".*", "*": "[^/]*", "?": "[^/]"}
GLOB_SPLIT = r"((?<![^/])\*\*/|\*\*|\*|\?)"


class Refused(Exception):
    pass


def matches(glob: str, path: str) -> bool:
    pattern = "".join(GLOB_TOKENS.get(part, re.escape(part)) for part in re.split(GLOB_SPLIT, glob))
    return re.fullmatch(pattern, path, re.DOTALL) is not None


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
    for kind in tests.kinds:
        if any(matches(glob, path) for glob in kind.files):
            return kind
    kinds = "; ".join(f"{kind.name} ({', '.join(kind.files)})" for kind in tests.kinds)
    raise Refused(f"bkf test: {name} matches no kind of check.tests in {DECLARATION_NAME}; the kinds are {kinds}")


def _groups(root: Path, tests: check_plan.Tests, names: list[str]) -> list[tuple[check_plan.Kind, list[str]]]:
    grouped: dict[str, list[str]] = {}
    for name in names:
        path = _repo_path(root, name)
        kind = _kind_of(tests, name, path)
        grouped.setdefault(kind.name, []).append(posixpath.relpath(path, kind.dir))
    if len(names) > tests.max_files:
        raise Refused(f"bkf test: {len(names)} files are more than check.tests.max_files ({tests.max_files}): "
                      "pass fewer, or run bkf check to run more")
    groups = [(kind, grouped[kind.name]) for kind in tests.kinds if kind.name in grouped]
    for kind, _ in groups:
        if not (root / kind.dir).is_dir():
            raise Refused(f"bkf test: {DECLARATION_NAME}: check.tests.kinds.{kind.name}.dir names {kind.dir}, "
                          "which is not a folder: fix the path")
    return groups


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bkf test",
        description="Run the test files you are writing. Each file belongs to the first kind of check.tests in "
                    f"{DECLARATION_NAME} whose globs match it, and each kind's run command gets its files once.",
        epilog="exit status: 0 every kind passed, 1 a kind failed, 2 refused with nothing run",
    )
    parser.add_argument("files", nargs="+", metavar="FILE", help="a test file, not a folder")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    top = merge_git.toplevel(os.getcwd())
    if top is None:
        print("bkf test: run it inside a git repository", file=sys.stderr)
        return EXIT_REFUSED
    root = Path(top).resolve()
    try:
        declaration = check_plan.declared(root)
        if declaration is None or declaration.tests is None:
            raise Refused(f"bkf test: declare tests in a version 2 check section of {DECLARATION_NAME}")
        groups = _groups(root, declaration.tests, args.files)
    except check_plan.CheckError as error:
        print(f"bkf test: {error}", file=sys.stderr)
        return EXIT_REFUSED
    except Refused as error:
        print(error, file=sys.stderr)
        return EXIT_REFUSED
    status = EXIT_OK
    for kind, files in groups:
        command = kind.run.replace(check_plan.FILES_PLACEHOLDER, shlex.join(files))
        print(f"bkf test: {kind.name}: {command}", flush=True)
        if subprocess.run(["bash", "-c", command], cwd=root / kind.dir, stdin=subprocess.DEVNULL,
                          check=False).returncode != 0:
            status = EXIT_RED
    return status
