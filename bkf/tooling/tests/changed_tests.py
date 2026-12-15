from __future__ import annotations

import ast
import os
import posixpath
import subprocess
import sys
from collections import deque
from pathlib import Path

TOOLING = "bkf/tooling"
TESTS = "bkf/tooling/tests"
CHANGED_ENV = "BKF_CHANGED"


def changed_list(root: Path, environ) -> list[str] | None:
    listing = environ.get(CHANGED_ENV)
    if not listing:
        return None
    return [line.strip() for line in (root / listing).read_text().splitlines() if line.strip()]


def _imported(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def select(root: Path, changed: list[str] | None) -> list[str] | None:
    if changed is None:
        return None
    paths = [posixpath.normpath(path) for path in changed]
    under = [path for path in paths if path.startswith(TOOLING + "/")]
    if any(not path.endswith(".py") for path in under):
        return None
    modules: dict[str, str] = {}
    for folder in (TOOLING, TESTS):
        for file in sorted((root / folder).glob("*.py")):
            modules[file.stem] = posixpath.join(folder, file.name)
    starts: set[str] = set()
    for path in under:
        if posixpath.dirname(path) not in (TOOLING, TESTS):
            return None
        starts.add(posixpath.splitext(posixpath.basename(path))[0])
    importers: dict[str, set[str]] = {}
    for name, rel in modules.items():
        for target in _imported(root / rel):
            importers.setdefault(target, set()).add(name)
    reached: set[str] = set()
    queue = deque(starts)
    while queue:
        name = queue.popleft()
        if name in reached:
            continue
        reached.add(name)
        queue.extend(importers.get(name, ()))
    return sorted(name for name in reached
                  if name.startswith("test_") and modules.get(name, "").startswith(TESTS + "/"))


def main() -> int:
    root = Path(__file__).resolve().parents[3]
    changed = changed_list(root, os.environ)
    selected = select(root, changed)
    if selected is None:
        command = [sys.executable, "-m", "unittest", "discover", "-s", TESTS]
        return subprocess.run(command, cwd=root, check=False).returncode
    if not selected:
        print("bkf check: no tooling test reaches the changed files; nothing to run")
        return 0
    print(f"bkf check: running the tooling tests that reach the changed files: {', '.join(selected)}")
    environ = dict(os.environ)
    environ["PYTHONPATH"] = os.pathsep.join(path for path in (str(root / TESTS), environ.get("PYTHONPATH", "")) if path)
    command = [sys.executable, "-m", "unittest", *selected]
    return subprocess.run(command, cwd=root, env=environ, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
