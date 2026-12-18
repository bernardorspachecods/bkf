"""Print the bundle maps that orient an agent at session start."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


OUTPUT_LIMIT = 6000
OPEN_LINE_LIMIT = 400
OPEN_LEAD = "open: when the user asks to open, see or install the app, run bkf open <target>: "
OPEN_END = "; bkf open lists them"
SEARCH_HINT = 'To find where something is documented: bkf search "<keywords>" (ranked passages; bkf search --help).'


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bkf orient", description=__doc__)
    parser.add_argument("--cwd", type=Path, help="directory to orient from (defaults to the current directory)")
    parser.add_argument("--debug", action="store_true", help="print failures to stderr and return 1")
    return parser


def document_rule() -> str:
    return Path(__file__).with_name("document_rule.txt").read_text(encoding="utf-8").strip()


def check_rule(root: Path) -> str | None:
    if os.environ.get("BKF_DELEGATED"):
        return None
    import check_plan

    try:
        if check_plan.declared(root) is None:
            return None
    except check_plan.CheckError:
        pass
    return Path(__file__).with_name("check_rule.txt").read_text(encoding="utf-8").strip()


def landing_line(cwd: Path) -> str | None:
    if os.environ.get("BKF_DELEGATED"):
        return None
    if _git(cwd, "rev-parse", "--show-toplevel") is None:
        return None
    return Path(__file__).with_name("landing_rule.txt").read_text(encoding="utf-8").strip()


def open_line(cwd: Path) -> str | None:
    if os.environ.get("BKF_DELEGATED"):
        return None
    root = _git(cwd, "rev-parse", "--show-toplevel")
    if root is None:
        return None
    import bkf_open

    try:
        targets = list(bkf_open.declared(Path(root)).values())
    except bkf_open.OpenError:
        return None

    shows = [" ".join(target.shows.split()) for target in targets]
    entries = [f"{target.name} ({text})" for target, text in zip(targets, shows)]
    line = OPEN_LEAD + ", ".join(entries) + OPEN_END
    if len(line) <= OPEN_LINE_LIMIT:
        return line
    fixed = len(OPEN_LEAD + OPEN_END + ", ".join(f"{target.name} ()" for target in targets))
    width = (OPEN_LINE_LIMIT - fixed) // len(targets)
    if width < 2:
        return OPEN_LEAD + ", ".join(target.name for target in targets) + OPEN_END
    entries = [
        f"{target.name} ({text if len(text) <= width else text[: width - 1] + '…'})"
        for target, text in zip(targets, shows)
    ]
    return OPEN_LEAD + ", ".join(entries) + OPEN_END


def _git(cwd: Path, *arguments: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", *arguments],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def _linked_worktree_line(cwd: Path) -> str | None:
    paths = _git(cwd, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir")
    if paths is None:
        return None
    lines = paths.splitlines()
    if len(lines) != 2:
        return None
    git_dir = Path(lines[0]).resolve()
    common_dir = Path(lines[1]).resolve()
    if git_dir == common_dir:
        return None
    top_level = _git(cwd, "rev-parse", "--show-toplevel")
    if not top_level:
        return None
    branch = _git(cwd, "symbolic-ref", "--short", "-q", "HEAD")
    if branch:
        location = f"on branch {branch}"
    else:
        commit = _git(cwd, "rev-parse", "--short", "HEAD")
        if not commit:
            return None
        location = f"on a detached HEAD at {commit}"
    return (
        f"worktree: this session runs in the linked worktree {top_level} {location}; "
        "work and commit here and do not create another worktree "
        f"(the repository's main checkout is {common_dir.parent}; do not work there). "
        "Units of a plan get their own worktree from bkf unit worktree."
    )


def _render(
    root: Path,
    cwd: Path,
    map_paths: list[Path],
    entries_by_map: list[list[object]],
    worktree_line: str | None = None,
    landing: str | None = None,
    opening: str | None = None,
) -> str:
    relative_cwd = cwd.relative_to(root).as_posix() or "."
    checks = check_rule(root)
    omitted = [0] * len(map_paths)

    def build_lines() -> list[str]:
        lines = [f"orientation (from {relative_cwd})"]
        if worktree_line:
            lines.append(worktree_line)
        if landing:
            lines.append(landing)
        if opening:
            lines.append(opening)
        lines.append(document_rule())
        if checks:
            lines.append(checks)
        for index, (map_path, entries) in enumerate(zip(map_paths, entries_by_map)):
            map_label = "/" + map_path.relative_to(root).as_posix()
            lines.append(map_label)
            lines.extend(
                f"  /{entry.path.relative_to(root).as_posix()}  {entry.description}"
                for entry in entries
            )
            if omitted[index]:
                lines.append(f"  ... {omitted[index]} more rows, read {map_label}")
        lines.append(SEARCH_HINT)
        return lines

    lines = build_lines()
    while sum(len(line) + 1 for line in lines) > OUTPUT_LIMIT:
        index = next(
            (
                candidate
                for candidate in range(len(map_paths) - 1, -1, -1)
                if entries_by_map[candidate]
            ),
            None,
        )
        if index is None:
            break
        entries_by_map[index].pop()
        omitted[index] += 1
        lines = build_lines()
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        from bkf_common import MAP_NAME, find_bundle_root, inventory_entries
        cwd = (args.cwd or Path.cwd()).resolve()
        worktree_line = _linked_worktree_line(cwd)
        landing = landing_line(cwd)
        opening = open_line(cwd)
        reconfigure = getattr(sys.stdout, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")
        root = find_bundle_root(cwd)
        if root is None:
            lines = [line for line in (worktree_line, landing, opening) if line]
            if lines:
                sys.stdout.write("\n".join(lines) + "\n")
            return 0

        directories = [directory for directory in reversed(cwd.parents) if directory.is_relative_to(root)]
        if cwd.is_relative_to(root):
            directories.append(cwd)
        map_paths = [directory / MAP_NAME for directory in directories if (directory / MAP_NAME).is_file()]
        entries_by_map = [inventory_entries(root, map_path) for map_path in map_paths]
        sys.stdout.write(_render(root, cwd, map_paths, entries_by_map, worktree_line, landing, opening))
        return 0
    except Exception as exc:
        if args.debug:
            print(f"bkf orient: {exc}", file=sys.stderr)
            return 1
        detail = " ".join(str(exc).split()) or "no details"
        message = f"bkf hook orient failed: {type(exc).__name__}: {detail}"
        if len(message) > 300:
            message = message[:299] + "…"
        print(json.dumps({"systemMessage": message}, ensure_ascii=False))
        print(message, file=sys.stderr)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
