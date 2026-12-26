#!/usr/bin/env python3
"""Generate or check BKF MAP.md member inventories."""

from __future__ import annotations

import argparse
import difflib
import os
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from bkf_common import (
    BKFInputError,
    MAP_NAME,
    current_bundle_root,
    discover_maps,
    inventory_entries,
    render_inventory_entry,
    read_text_preserving_newlines,
)


START_MARKER = "<!-- BKF:GENERATED-MEMBER-INVENTORY:START -->"
END_MARKER = "<!-- BKF:GENERATED-MEMBER-INVENTORY:END -->"
TABLE_HEADER = "| What it is | Document |"
TABLE_SEPARATOR = "| --- | --- |"


def update_map(
    root: Path, map_path: Path, *, on_parse_error: Callable[[str], None] | None = None,
) -> tuple[str, str]:
    try:
        original = read_text_preserving_newlines(map_path)
    except BKFInputError as exc:
        raise BKFInputError(
            f"{map_path.relative_to(root).as_posix()}: {exc}"
        ) from exc

    lines = original.splitlines(keepends=True)
    contents = [line.rstrip("\r\n") for line in lines]
    starts = [i for i, line in enumerate(contents) if line == START_MARKER]
    ends = [i for i, line in enumerate(contents) if line == END_MARKER]
    headings = [i for i, line in enumerate(contents) if line == "## Member inventory"]
    if len(starts) != 1 or len(ends) != 1 or len(headings) != 1:
        raise BKFInputError("map needs one inventory heading and one marker pair")
    start, end = starts[0], ends[0]
    if not (headings[0] < start < end):
        raise BKFInputError("inventory markers are misplaced or reversed")
    if any(line.strip() for line in contents[headings[0] + 1 : start]):
        raise BKFInputError("generated markers must directly follow the inventory heading")

    entries = inventory_entries(root, map_path, on_parse_error=on_parse_error)
    newline = "\r\n" if "\r\n" in original else "\n"
    generated = [TABLE_HEADER + newline, TABLE_SEPARATOR + newline]
    generated.extend(render_inventory_entry(root, entry) + newline for entry in entries)
    updated = "".join(lines[: start + 1] + generated + lines[end:])
    return original, updated


def write_atomically(path: Path, content: str) -> None:
    mode = path.stat().st_mode
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False
        ) as temporary:
            temporary.write(content)
            temporary_path = Path(temporary.name)
        temporary_path.chmod(mode)
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bkf inventory", description=__doc__)
    parser.add_argument("bundle_root", type=Path, nargs="?",
                        help="directory containing the root MAP.md (default: the bundle of the current folder)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="write refreshed inventories")
    mode.add_argument("--check", action="store_true", help="fail if any inventory is stale")
    return parser


def process_bundle(root: Path, check: bool, write: bool) -> int:
    maps = discover_maps(root)
    updates: list[tuple[Path, str, str]] = []
    try:
        for map_path in maps:
            original, updated = update_map(root, map_path)
            updates.append((map_path, original, updated))
    except BKFInputError as exc:
        print(f"error: {map_path.relative_to(root).as_posix()}: {exc}", file=sys.stderr)
        return 2

    changed = [(path, old, new) for path, old, new in updates if old != new]
    if check:
        if changed:
            for path, _, _ in changed:
                print(f"stale: {path.relative_to(root).as_posix()}")
            print("fix: run the same command with --write instead of --check")
            return 1
        print("all BKF map inventories are up to date")
        return 0

    if write:
        try:
            for path, _, updated in changed:
                write_atomically(path, updated)
        except OSError as exc:
            print(f"error: failed to write map: {exc}", file=sys.stderr)
            return 2
        for path, _, _ in changed:
            print(f"updated: {path.relative_to(root).as_posix()}")
        if not changed:
            print("all BKF map inventories are up to date")
        return 0

    if not changed:
        print("all BKF map inventories are up to date")
        return 0
    for path, old, new in changed:
        diff = difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"a/{path.relative_to(root).as_posix()}",
            tofile=f"b/{path.relative_to(root).as_posix()}",
        )
        sys.stdout.writelines(diff)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        root = current_bundle_root() if args.bundle_root is None else args.bundle_root.resolve()
    except BKFInputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not root.is_dir() or not (root / MAP_NAME).is_file():
        print(f"error: bundle root must contain {MAP_NAME}: {root}", file=sys.stderr)
        return 2

    return process_bundle(root, args.check, args.write)


if __name__ == "__main__":
    raise SystemExit(main())
