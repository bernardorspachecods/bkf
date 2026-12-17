from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import bkf_store

FILE_NAME = "sent-prompts.jsonl"


def digest(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def record(kind: str, text: str, store: Path) -> None:
    try:
        line = json.dumps({
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "sha256": digest(text),
            "kind": kind,
            "chars": len(text.strip()),
        }, sort_keys=True) + "\n"
        with bkf_store.locked(store):
            with open(store / FILE_NAME, "a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
    except (OSError, bkf_store.StoreError) as exc:
        print(f"bkf: could not record the sent prompt in {FILE_NAME}: {' '.join(str(exc).split())}", file=sys.stderr)
