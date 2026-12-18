from __future__ import annotations

import ast
import importlib
import os
import posixpath
import re
import subprocess
import sys
import time
import unittest
from collections import Counter, deque
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

TOOLING = "bkf/tooling"
TESTS = "bkf/tooling/tests"
CHANGED_ENV = "BKF_CHANGED"
SLOWEST_MODULES_STARTED_FIRST = ("test_bkf_merge", "test_merge_flow")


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


def _tests(suite: unittest.TestSuite) -> Iterator[unittest.TestCase]:
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _tests(item)
        else:
            yield item


def unittest_targets_in_start_order(modules: list[str]) -> list[str]:
    loader = unittest.TestLoader()
    sizes: Counter[str] = Counter()
    whole_modules_that_report_their_own_import: list[str] = []
    for name in modules:
        try:
            module = importlib.import_module(name)
        except Exception:
            whole_modules_that_report_their_own_import.append(name)
            continue
        sizes.update(f"{type(test).__module__}.{type(test).__qualname__}"
                     for test in _tests(loader.loadTestsFromModule(module)))
    classes = sorted(sizes, key=lambda name: (name.split(".")[0] not in SLOWEST_MODULES_STARTED_FIRST, -sizes[name]))
    return whole_modules_that_report_their_own_import + classes


def run(root: Path, names: list[str], environ: dict[str, str], cores: int) -> int:
    def one(name: str) -> tuple[str, int, str, float]:
        started = time.monotonic()
        done = subprocess.run([sys.executable, "-m", "unittest", name], cwd=root, env=environ,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
        return name, done.returncode, done.stdout.decode(errors="replace"), time.monotonic() - started

    started = time.monotonic()
    ran = skipped = 0
    failed: list[str] = []
    slowest = (0.0, "")
    with ThreadPoolExecutor(max_workers=cores) as pool:
        for future in as_completed([pool.submit(one, name) for name in names]):
            name, code, output, seconds = future.result()
            ran += sum(int(count) for count in re.findall(r"^Ran (\d+) tests? in ", output, re.MULTILINE))
            skipped += sum(int(count) for count in re.findall(r"^(?:OK|FAILED) \(.*skipped=(\d+)", output, re.MULTILINE))
            slowest = max(slowest, (seconds, name))
            if code:
                failed.append(name)
                print(f"\nbkf check: {name} failed with exit {code}:\n{output}", flush=True)
    print(f"bkf check: ran {ran} tests ({skipped} skipped) in {len(names)} processes, {cores} at once, "
          f"in {time.monotonic() - started:.0f}s; slowest {slowest[1]} {slowest[0]:.0f}s")
    if failed:
        print(f"bkf check: failed: {', '.join(sorted(failed))}")
    return 1 if failed else 0


def main() -> int:
    root = Path(__file__).resolve().parents[3]
    changed = changed_list(root, os.environ)
    selected = select(root, changed)
    if selected is None:
        selected = sorted(file.stem for file in (root / TESTS).glob("test*.py"))
    elif not selected:
        print("bkf check: no tooling test reaches the changed files; nothing to run")
        return 0
    else:
        print(f"bkf check: running the tooling tests that reach the changed files: {', '.join(selected)}")
    environ_before_test_imports = dict(os.environ)
    environ_before_test_imports["PYTHONPATH"] = os.pathsep.join(
        path for path in (str(root / TESTS), os.environ.get("PYTHONPATH", "")) if path)
    names = unittest_targets_in_start_order(selected)
    if not names:
        print(f"bkf check: {TESTS} has no test to run in: {', '.join(selected)}")
        return 1
    return run(root, names, environ_before_test_imports, int(environ_before_test_imports.get("BKF_CORES") or 1))


if __name__ == "__main__":
    sys.exit(main())
