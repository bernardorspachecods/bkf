from __future__ import annotations

import json
from pathlib import Path

from bkf_common import SECTIONS

DECLARATION = {name: {"off": "test bundle"} for name in SECTIONS}
DECLARATION["security"] = {"version": 1}


def write_declaration(root: Path) -> None:
    (root / "bkf.json").write_text(json.dumps(DECLARATION), encoding="utf-8")
