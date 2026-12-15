from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import tarfile
import time
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

import bkf_store
from security_rules import Finding, SecurityError, git, run
from security_tools import program

DAYS = 7
DAY_SECONDS = 86_400
HIGH_SEVERITY = 7.0
DATABASE_AGE = DAY_SECONDS
DATABASE_TIMEOUT = 900
LOCKS = {
    "package.json": ("package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock", "bun.lockb"),
    "pubspec.yaml": ("pubspec.lock",),
    "pyproject.toml": ("uv.lock", "poetry.lock", "pdm.lock"),
    "deno.json": ("deno.lock",),
    "deno.jsonc": ("deno.lock",),
    "Podfile": ("Podfile.lock",),
    "Gemfile": ("Gemfile.lock",),
}
SCANNED_LOCKS = {"package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock", "pubspec.lock",
                 "uv.lock", "poetry.lock", "pdm.lock", "deno.lock", "Gemfile.lock", "Package.resolved", "requirements.txt"}
READ_NAMES = {*LOCKS, *(lock for locks in LOCKS.values() for lock in locks), *SCANNED_LOCKS,
              "pnpm-workspace.yaml", ".npmrc", ".yarnrc.yml", "bunfig.toml", "uv.toml", "osv-scanner.toml"}
CI_PATHS = (".github", "action.yml", "action.yaml")
DEPENDENCY_KEYS = ("dependencies", "devDependencies", "optionalDependencies")
FLOATING = re.compile(r"\s*(latest|next|canary|\*|x|any|)\s*", re.IGNORECASE)
IMPORT_VERSION = re.compile(r"(?:npm|jsr):/?(?:@[^/@]+/)?[^/@]+(?:@([^/]+))?(?:/.*)?")
EXECUTED = (
    re.compile(r"\bnpx\s+(?:--?[\w-]+\s+)*?(?:-y|--yes)\s+(?:--?[\w-]+\s+)*([@\w][\w./@^~-]*)"),
    re.compile(r"\b(?:pnpm|yarn)\s+dlx\s+(?:--?[\w-]+\s+)*([@\w][\w./@^~-]*)"),
    re.compile(r'"npx"\s*,\s*"args"\s*:\s*\[\s*(?:"-[\w-]+"\s*,\s*)*"([@\w][\w./@^~-]*)"'),
)
EXECUTED_SEARCH = r"npx|(pnpm|yarn) dlx"
PINNED = re.compile(r"@?[^@]+@[v^~]?\d.*")
CI_FIXES = {
    "artipacked": "add persist-credentials: false to the with: of that checkout step, unless a later step pushes with it",
    "dangerous-triggers": "use pull_request or push; where the trigger is needed, never check out or run what it brings",
    "excessive-permissions": "set permissions: {} for the workflow and give each job only what it uses",
    "template-injection": "pass the expression through env: and read it in the script as a quoted variable",
    "unpinned-images": "name the image by its sha256 digest",
    "unpinned-uses": "name the action by its full commit SHA, with the version in a comment",
}


def export(root: Path, tree: str, into: Path) -> None:
    names = [name for name in git(root, "ls-tree", "-r", "-z", "--name-only", tree).split("\0")
             if name and (Path(name).name in READ_NAMES or name.startswith(".github/") or name in CI_PATHS)]
    into.mkdir(parents=True, exist_ok=True)
    for start in range(0, len(names), 200):
        _unpack(root, tree, names[start:start + 200], into)


def _unpack(root: Path, tree: str, names: list[str], into: Path) -> None:
    literal = [f":(literal){name}" for name in names]
    result = subprocess.run(["git", "-C", str(root), "archive", "--format=tar", tree, "--", *literal],
                            capture_output=True, check=False)
    if result.returncode != 0:
        raise SecurityError(f"git archive failed: {result.stderr.decode(errors='replace').strip()}")
    with tarfile.open(fileobj=io.BytesIO(result.stdout)) as archive:
        archive.extractall(into, filter="data")


def _parsed(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
        if path.suffix in (".yaml", ".yml"):
            value = YAML(typ="safe").load(text)
        elif path.suffix == ".toml":
            value = tomllib.loads(text)
        elif path.name == ".npmrc":
            value = dict(re.findall(r"^\s*([\w:/@.-]+)\s*=\s*(\S*)", text, re.MULTILINE))
        else:
            value = json.loads(re.sub(r"^\s*//.*$", "", text, flags=re.MULTILINE) if path.suffix == ".jsonc" else text)
    except (OSError, ValueError, YAMLError):
        return {}
    return value if isinstance(value, dict) else {}


def _above(root: Path, folder: Path) -> Iterator[Path]:
    while True:
        yield folder
        if folder == root:
            return
        folder = folder.parent


def _dependencies(path: Path, content: dict[str, Any]) -> dict[str, str]:
    if path.name == "package.json":
        groups = [content.get(key) or {} for key in DEPENDENCY_KEYS]
        return {name: spec for group in groups if isinstance(group, dict) for name, spec in group.items()
                if isinstance(spec, str) and not spec.startswith(("workspace:", "file:", "link:", "catalog:"))}
    if path.name == "pubspec.yaml":
        groups = [content.get(key) or {} for key in ("dependencies", "dev_dependencies")]
        return {name: str(spec or "") for group in groups if isinstance(group, dict) for name, spec in group.items()
                if not isinstance(spec, dict)}
    if path.name.startswith("deno.json"):
        imports = content.get("imports") or {}
        matches = {name: IMPORT_VERSION.fullmatch(spec) for name, spec in imports.items() if isinstance(spec, str)} \
            if isinstance(imports, dict) else {}
        return {name: match[1] or "" for name, match in matches.items() if match}
    if path.name == "pyproject.toml":
        project = content.get("project")
        listed = project.get("dependencies", []) if isinstance(project, dict) else []
        return {spec: spec for spec in listed if isinstance(spec, str)}
    return {"declared": "declared"} if path.name in ("Podfile", "Gemfile") else {}


def _days(value: Any, unit: float) -> float:
    try:
        return float(value) * unit
    except (TypeError, ValueError):
        pass
    match = re.fullmatch(r"P?(\d+)\s*(D|days?|W|weeks?)", str(value).strip(), re.IGNORECASE)
    return 0 if not match else int(match[1]) * (7 if match[2].lower().startswith("w") else 1)


def _table(content: dict[str, Any], *keys: str) -> dict[str, Any]:
    for key in keys:
        found = content.get(key)
        content = found if isinstance(found, dict) else {}
    return content


def _quarantine(folder: Path, lock: str) -> tuple[float, str] | None:
    def read(name: str, *keys: str) -> dict[str, Any]:
        return _table(_parsed(folder / name), *keys)

    if lock in ("package-lock.json", "npm-shrinkwrap.json"):
        return _days(read(".npmrc").get("min-release-age"), 1), f"min-release-age={DAYS} in .npmrc"
    if lock == "pnpm-lock.yaml":
        return _days(read("pnpm-workspace.yaml").get("minimumReleaseAge"), 1 / 1440), \
            f"minimumReleaseAge: {DAYS * 1440} in pnpm-workspace.yaml"
    if lock == "yarn.lock":
        return _days(read(".yarnrc.yml").get("npmMinimalAgeGate"), 1 / 1440), f"npmMinimalAgeGate: {DAYS}d in .yarnrc.yml"
    if lock in ("bun.lock", "bun.lockb"):
        return _days(read("bunfig.toml", "install").get("minimumReleaseAge"), 1 / DAY_SECONDS), \
            f"minimumReleaseAge = {DAYS * DAY_SECONDS} under [install] in bunfig.toml"
    if lock == "deno.lock":
        value = read("deno.json").get("minimumDependencyAge") or read("deno.jsonc").get("minimumDependencyAge")
        return _days(value, 1 / 1440), f'"minimumDependencyAge": "P{DAYS}D" in deno.json'
    if lock == "uv.lock":
        value = read("uv.toml").get("exclude-newer") or read("pyproject.toml", "tool", "uv").get("exclude-newer")
        fixed_date = bool(re.match(r"\d{4}-\d{2}-\d{2}", str(value or "")))
        return DAYS if fixed_date else _days(value, 1), f'exclude-newer = "{DAYS} days" under [tool.uv] in pyproject.toml'
    return None


def manifests(tree: Path) -> list[Finding]:
    findings: list[Finding] = []
    aged: set[Path] = set()
    for folder, _, names in os.walk(tree):
        for name in sorted(set(names) & set(LOCKS)):
            path = Path(folder) / name
            content = _parsed(path)
            dependencies = _dependencies(path, content)
            if not dependencies:
                continue
            where = path.relative_to(tree).as_posix()
            lock = None if content.get("lock") is False else next(
                (above / lock for above in _above(tree, path.parent) for lock in LOCKS[name] if (above / lock).is_file()), None)
            if lock is None:
                off = ' and turns it off with "lock": false' if content.get("lock") is False else ""
                findings.append(Finding(
                    "no-lockfile", where, name, f"names dependencies and has no lockfile in git{off}",
                    f"commit {LOCKS[name][0]}, so that every install gets the versions that were tested"))
            elif lock not in aged:
                aged.add(lock)
                quarantine = _quarantine(lock.parent, lock.name)
                if quarantine and quarantine[0] < DAYS:
                    findings.append(Finding(
                        "no-release-age", lock.relative_to(tree).as_posix(), lock.name,
                        "an install accepts versions published minutes ago, which is how hijacked packages spread",
                        f"set {quarantine[1]}"))
            findings += [
                Finding("floating-version", where, dependency, f"{dependency} takes whatever version is newest",
                        "write the version that is installed now")
                for dependency, spec in dependencies.items() if name != "pyproject.toml" and FLOATING.fullmatch(spec)
            ]
    return findings


def executed(root: Path, tree: str) -> list[Finding]:
    found = git(root, "grep", "-lIE", EXECUTED_SEARCH, tree, "--", ".", ":(exclude,glob)**/*.md",
                ":(exclude,glob)**/*lock*", ok=(0, 1))
    findings: dict[tuple[str, str], Finding] = {}
    for line in found.splitlines():
        where = line.split(":", 1)[1]
        text = git(root, "show", f"{tree}:{where}")
        for pattern in EXECUTED:
            for package in pattern.findall(text):
                if not PINNED.fullmatch(package):
                    findings[(where, package)] = Finding(
                        "unpinned-run", where, package, f"downloads and runs the newest {package} each time",
                        "name the version, as in tool@1.2.3, or install it as a development dependency")
    return list(findings.values())


def _database() -> Path:
    return Path(bkf_store.store_dir()) / "osv"


def _stamps(folder: Path, locks: list[Path]) -> list[Path]:
    return [folder / f"fetched-{name}" for name in sorted({lock.name for lock in locks})]


def _is_fresh(stamp: Path) -> bool:
    return stamp.is_file() and time.time() - stamp.stat().st_mtime < DATABASE_AGE


def vulnerabilities(tree: Path) -> list[Finding]:
    locks = sorted(Path(folder) / name for folder, _, names in os.walk(tree) for name in names if name in SCANNED_LOCKS)
    if not locks:
        return []
    database = _database()
    database.mkdir(parents=True, exist_ok=True)
    command = [program("osv-scanner"), "scan", "source", "--offline-vulnerabilities", "--format", "json", "--allow-no-lockfiles"]
    stamps = _stamps(database, locks)
    fresh = all(_is_fresh(stamp) for stamp in stamps)
    for lock in locks:
        command += ["--lockfile", str(lock)]
    environ = {**os.environ, "OSV_SCANNER_LOCAL_DB_CACHE_DIRECTORY": str(database)}
    update = [] if fresh else ["--download-offline-databases"]
    try:
        report = run([*command, *update], tree, ok=(0, 1), environ=environ, timeout=DATABASE_TIMEOUT)
        for stamp in stamps if update else []:
            stamp.touch()
    except SecurityError as error:
        if not update or not all(stamp.is_file() for stamp in stamps):
            raise
        print(f"The list of known vulnerabilities could not be updated, so the last one is used: {error}", file=sys.stderr)
        report = run(command, tree, ok=(0, 1), environ=environ, timeout=DATABASE_TIMEOUT)
    return _read_vulnerabilities(tree, json.loads(report or "{}"))


def _order(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", re.split(r"[-+]", version)[0]))


def _fixed_in(package: dict[str, Any], identifiers: list[str]) -> str | None:
    name, version = package["package"]["name"], package["package"]["version"]
    versions = {
        event["fixed"]
        for entry in package.get("vulnerabilities", []) if entry["id"] in identifiers
        for affected in entry.get("affected", []) if affected.get("package", {}).get("name") == name
        for span in affected.get("ranges", []) if span.get("type") != "GIT"
        for event in span.get("events", []) if "fixed" in event
    }
    newer = sorted((fixed for fixed in versions if _order(fixed) > _order(version)), key=_order)
    return newer[0] if newer else None


def _read_vulnerabilities(tree: Path, report: dict[str, Any]) -> list[Finding]:
    findings: list[Finding] = []
    for source in report.get("results", []):
        where = Path(source["source"]["path"]).relative_to(tree).as_posix()
        for package in source["packages"]:
            name, version = package["package"]["name"], package["package"]["version"]
            for group in package.get("groups", []):
                severity = float(group.get("max_severity") or 0)
                fixed = _fixed_in(package, group["ids"])
                if severity < HIGH_SEVERITY or not fixed:
                    continue
                findings.append(Finding(
                    "vulnerable-dependency", where, f"{name} {group['ids'][0]}",
                    f"{name} {version}: {group['ids'][0]}, severity {severity}, fixed in {fixed}",
                    "move each package to the highest version named for it; for one that another package brings, update that "
                    "package or add an override"))
    return findings


def workflows(tree: Path) -> list[Finding]:
    present = [name for name in CI_PATHS if (tree / name).exists()]
    if not any((tree / ".github").rglob("*.y*ml")) and present in ([], [".github"]):
        return []
    report = run([program("zizmor"), "--offline", "--no-progress", "--no-exit-codes", "--quiet", "--min-severity", "medium",
                  "--format", "json", *present], tree)
    findings: dict[Finding, None] = {}
    for entry in json.loads(report or "[]"):
        places = [place for place in entry["locations"] if place["symbolic"].get("kind") == "Primary"] or entry["locations"]
        place = places[0]
        where = next(iter(place["symbolic"]["key"].values()))
        where = where.get("verbatim_path") or where.get("given_path") if isinstance(where, dict) else str(where)
        route = ".".join(str(next(iter(step.values()))) for step in place["symbolic"]["route"]["route"])
        line = place["concrete"]["location"]["start_point"]["row"] + 1
        findings[Finding(f"ci-{entry['ident']}", where, route, f"line {line}: {entry['desc']}", 
                         CI_FIXES.get(entry["ident"], f"see {entry['url']}"))] = None
    return list(findings)
