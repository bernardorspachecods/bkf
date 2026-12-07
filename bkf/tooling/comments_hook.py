from __future__ import annotations

import os
from pathlib import Path

import bkf_comments
from bkf_comments import FIX_LINE, Finding
from hook_events import REASON_LIMIT, edited_paths, is_agy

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
    agy = is_agy(data)
    if agy and data.get("error"):
        return None
    if not bkf_comments.enforced(home):
        return None
    findings: list[Finding] = []
    for root, relatives in _repositories(data).items():
        findings.extend(bkf_comments.find_comments(root, relatives))
    if not findings:
        return None
    lines = [HEADER, FIX_LINE, *bkf_comments.listing(findings, PER_FILE)]
    if agy:
        return {"overwriteResult": ("Edit applied.\n\n" + "\n".join(lines))[:REASON_LIMIT]}
    return {"decision": "block", "reason": "\n".join(lines)[:REASON_LIMIT]}
