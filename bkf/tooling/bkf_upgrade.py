"""Migrate bundles written before the current format version to it.

Usage: bkf upgrade [--check] [PATH]...

Format 0.3 has one bundle per repository. A folder inside it whose MAP.md still declares bkf_version
was a former nested bundle: its bkf_version line is removed. Before 0.2 such a folder wrote its root-absolute
links from its own root, so its links first gain its path prefix (the 0.2 rewrite). Only link
destinations and bkf_version lines change; a file that is already current is left alone.

It edits files in place: commit or back up the bundles first, and run bkf validate afterwards.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from bkf_common import (
    MAP_NAME,
    BKFInputError,
    discover_maps,
    is_bundle_root_map,
    parse_markdown,
    read_text_preserving_newlines,
)
from relink import bundle_files, prefix_markdown_links_counted, refresh_inventories
from validate_bundle import SUPPORTED_VERSION, VERSION_RE

TARGET_VERSION = SUPPORTED_VERSION
_TARGET_TEXT = f"{TARGET_VERSION[0]}.{TARGET_VERSION[1]}"
_VERSION_LINE = re.compile(
    r"^(bkf_version[ \t]*:[ \t]*)(\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s#\"'][^\s#]*)([ \t]+#.*|[ \t]*)$"
)


class UpgradeError(Exception):
    pass


@dataclass(frozen=True)
class _Plan:
    bundle: Path
    edits: list[tuple[Path, str, int]]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bkf upgrade", description=__doc__)
    parser.add_argument("--check", action="store_true", help="list what would change without changing anything")
    parser.add_argument("paths", nargs="*", type=Path, metavar="PATH", help="directory to upgrade (default: .)")
    return parser


def _display(path: Path) -> str:
    return os.path.relpath(path, Path.cwd())


def _declared_version(bundle: Path) -> tuple[int, int]:
    map_path = bundle / MAP_NAME
    try:
        value = parse_markdown(map_path).frontmatter.get("bkf_version")
    except (BKFInputError, OSError) as exc:
        raise UpgradeError(f"{_display(map_path)}: {exc}") from None
    match = VERSION_RE.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise UpgradeError(f'{_display(map_path)}: bkf_version must be a "<major>.<minor>" string')
    return int(match.group(1)), int(match.group(2))


def _exists_under(root: Path):
    def exists(path: str) -> bool:
        return os.path.exists(root / path)

    return exists


def _with_version(text: str, map_path: Path) -> str:
    lines = text.splitlines(keepends=True)
    closing = next((i for i, line in enumerate(lines[1:], 1) if line.rstrip("\r\n") == "---"), None)
    for index in range(1, closing or 0):
        body = lines[index].rstrip("\r\n")
        match = _VERSION_LINE.match(body)
        if match:
            lines[index] = f'{match.group(1)}"{_TARGET_TEXT}"{match.group(3)}' + lines[index][len(body):]
            return "".join(lines)
    raise UpgradeError(f"{_display(map_path)}: cannot find the bkf_version line to replace")


def _without_version(text: str, map_path: Path) -> str:
    lines = text.splitlines(keepends=True)
    closing = next((i for i, line in enumerate(lines[1:], 1) if line.rstrip("\r\n") == "---"), None)
    for index in range(1, closing or 0):
        if _VERSION_LINE.match(lines[index].rstrip("\r\n")):
            del lines[index]
            return "".join(lines)
    raise UpgradeError(f"{_display(map_path)}: cannot find the bkf_version line to remove")


def _in_former_bundle(bundle: Path, path: Path) -> bool:
    for parent in path.relative_to(bundle).parents:
        if parent == Path("."):
            continue
        map_path = bundle / parent / MAP_NAME
        if map_path.is_file() and is_bundle_root_map(map_path):
            return True
    return False


def _plan_bundle(root: Path) -> _Plan | None:
    edits: dict[Path, tuple[str, int]] = {}
    for former_map in discover_maps(root):
        if former_map == root / MAP_NAME or not is_bundle_root_map(former_map):
            continue
        former = former_map.parent
        if _declared_version(former) < (0, 2):
            prefix = former.relative_to(root).as_posix()
            for rel in bundle_files(former):
                path = former / rel
                if not rel.endswith(".md") or _in_former_bundle(former, path):
                    continue
                text = read_text_preserving_newlines(path)
                new, count = prefix_markdown_links_counted(text, prefix, _exists_under(former))
                if new != text:
                    edits[path] = (new, count)
        text, count = edits.get(former_map, (read_text_preserving_newlines(former_map), 0))
        edits[former_map] = (_without_version(text, former_map), count)

    root_map = root / MAP_NAME
    if _declared_version(root) < TARGET_VERSION:
        text, count = edits.get(root_map, (read_text_preserving_newlines(root_map), 0))
        edits[root_map] = (_with_version(text, root_map), count)
    if not edits:
        return None
    return _Plan(
        bundle=root,
        edits=[(path, new, count) for path, (new, count) in edits.items()],
    )


def _bundles_under(path: Path) -> list[Path]:
    bundles = [
        map_path.parent
        for map_path in discover_maps(path)
        if is_bundle_root_map(map_path) and "node_modules" not in map_path.relative_to(path).parts
    ]
    return _without_roots_inside_others(bundles)


def _without_roots_inside_others(bundles: list[Path]) -> list[Path]:
    return [bundle for bundle in bundles if not any(other in bundle.parents for other in bundles)]


def _plan(paths: list[Path]) -> list[_Plan]:
    plans = []
    seen: set[Path] = set()
    for path in paths:
        for bundle in _bundles_under(path):
            if bundle in seen:
                continue
            seen.add(bundle)
            plan = _plan_bundle(bundle)
            if plan is not None:
                plans.append(plan)
    return plans


def _write(path: Path, text: str) -> None:
    with path.open("w", encoding="utf-8", newline="") as target:
        target.write(text)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    paths = args.paths or [Path(".")]
    invalid = [path for path in paths if not path.is_dir()]
    if invalid:
        for path in invalid:
            print(f"error: path is not a directory: {path}", file=sys.stderr)
        return 2

    try:
        plans = _plan([path.resolve() for path in paths])
    except (UpgradeError, BKFInputError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if not plans:
        print("already current")
        return 0

    if args.check:
        for plan in plans:
            print(f"would upgrade: {_display(plan.bundle)}")
            for path, _text, count in plan.edits:
                if count:
                    print(f"would update: {_display(path)} ({count} links)")
        return 1

    for plan in plans:
        for path, text, _count in plan.edits:
            _write(path, text)
    for plan in plans:
        print(f"upgraded: {_display(plan.bundle)}")
        for path, _text, count in plan.edits:
            if count:
                print(f"updated: {_display(path)} ({count} links)")

    try:
        for bundle in sorted({plan.bundle for plan in plans}):
            if refresh_inventories(bundle) != 0:
                print("error: the bundles were upgraded, but refreshing the inventories failed", file=sys.stderr)
                return 2
    except BKFInputError as exc:
        print(f"error: the bundles were upgraded, but refreshing the inventories failed: {exc}", file=sys.stderr)
        return 2
    return 0
