import ast
import pathlib
import tomllib
import unittest

TOOLING_DIR = pathlib.Path(__file__).resolve().parents[1]


def _imported_tooling_modules(path: pathlib.Path, tooling_modules: set[str]) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name.split(".")[0]
                if name in tooling_modules and name != path.stem:
                    imported.add(name)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                name = node.module.split(".")[0]
                if name in tooling_modules and name != path.stem:
                    imported.add(name)
    return imported


class PyModulesTests(unittest.TestCase):
    def test_every_imported_tooling_module_is_listed_in_py_modules(self) -> None:
        pyproject = tomllib.loads((TOOLING_DIR / "pyproject.toml").read_text(encoding="utf-8"))
        declared = set(pyproject["tool"]["setuptools"]["py-modules"])
        tooling_files = sorted(TOOLING_DIR.glob("*.py"))
        tooling_modules = {path.stem for path in tooling_files}
        missing: dict[str, list[str]] = {}
        for path in tooling_files:
            for name in sorted(_imported_tooling_modules(path, tooling_modules)):
                if name not in declared:
                    missing.setdefault(name, []).append(path.name)
        if missing:
            details = ", ".join(
                f"{name} (imported by {', '.join(importers)})"
                for name, importers in sorted(missing.items())
            )
            self.fail(
                f"tooling module(s) missing from [tool.setuptools] py-modules in pyproject.toml: {details}"
            )


if __name__ == "__main__":
    unittest.main()
