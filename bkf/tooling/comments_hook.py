from __future__ import annotations

import os
from pathlib import Path

import bkf_comments
from bkf_comments import FIX_LINE, Finding
from hook_events import REASON_LIMIT, edited_paths

PER_FILE = 10
HEADER = "BKF comments check failed for files this session edited; the repository does not land while a comment remains."


def _repositories(data: dict) -> dict[Path, list[str]]:
    cwd = Path(data.get("cwd") or ".")
    found: dict[Path, list[str]] = {}
    for given in edited_paths(data):
        path = cwd / given
        if os.path.islink(path) or not path.is_file():
            continue
        directory = path.parent.resolve()
        root = bkf_comments.toplevel(directory)
        if root is None:
            continue
        try:
            relative = (directory / path.name).relative_to(root).as_posix()
        except ValueError:
            continue
        found.setdefault(root, []).append(relative)
    return found


def handle(data: dict, home: Path | None = None) -> dict | None:
    if not bkf_comments.enforced(home):
        return None
    grouped: dict[str, list[Finding]] = {}
    for root, relatives in _repositories(data).items():
        for finding in bkf_comments.find_comments(root, relatives):
            grouped.setdefault(finding.path, []).append(finding)
    if not grouped:
        return None
    lines = [HEADER, FIX_LINE]
    for path in sorted(grouped):
        items = grouped[path]
        lines.append(f"{path}: {bkf_comments.plural(len(items), 'comment')}")
        lines.extend(f"  {finding.line}: {finding.text}" for finding in items[:PER_FILE])
        if len(items) > PER_FILE:
            lines.append(f"  ... {len(items) - PER_FILE} more")
    return {"decision": "block", "reason": "\n".join(lines)[:REASON_LIMIT]}
