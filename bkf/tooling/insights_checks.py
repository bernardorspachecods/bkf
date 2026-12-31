from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import bkf_store
import check_plan
from check_store import Store

FIELDS = ("line_sha256", "occurrence", "ts", "step", "seconds", "status", "waited", "cores", "mode",
          "check_mode", "run_seconds", "steps", "load", "machine", "whole", "asked", "intermittent")


def histories(check_dir, projects):
    for project in sorted(projects):
        history = check_dir / Store(project).home.name / "history.jsonl"
        if history.is_file():
            yield project, history


def read_history(path):
    rows = []
    bad = 0
    seen = Counter()
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
            ts = datetime.fromtimestamp(entry["at"], timezone.utc).strftime(bkf_store.STAMP_FORMAT)
            if "check" in entry:
                shape = (None, None, None, None, None, None, entry["check"], entry["run_seconds"], entry.get("steps"),
                         None, None, None, entry.get("asked"), None)
            else:
                shape = (entry["step"], entry["seconds"], entry.get("status"), entry.get("waited"),
                         entry.get("cores"), entry.get("mode"), None, None, None,
                         entry.get("load"), entry.get("machine"), entry.get("whole"), entry.get("asked"),
                         entry.get("intermittent"))
        except (json.JSONDecodeError, KeyError, TypeError, ValueError, OverflowError, OSError):
            bad += 1
            continue
        digest = hashlib.sha256(line.encode("utf-8")).hexdigest()
        seen[digest] += 1
        rows.append((digest, seen[digest], ts, *shape))
    return rows, bad


def budgets(project):
    root = Path(project)
    if not root.is_dir():
        return None
    try:
        declaration = check_plan.declared(root)
    except check_plan.CheckError as error:
        print(f"budgets of {root.name} left as they were: {error}", file=sys.stderr)
        return None
    found = declaration.budgets if declaration is not None else None
    return {} if found is None else {"fast": found.fast, "full": found.full}
