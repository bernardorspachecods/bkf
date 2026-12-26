from __future__ import annotations

import json
import os
import re
import subprocess
import sys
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
CRITICAL_SEVERITY = 9.0
STALE_AFTER = 7 * 86_400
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
    "Cargo.toml": ("Cargo.lock",),
}
BINARY_LOCKS = {"bun.lockb": "run bun install --save-text-lockfile and commit bun.lock instead"}
SCANNED_LOCKS = {"package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock", "pubspec.lock",
                 "uv.lock", "poetry.lock", "pdm.lock", "Gemfile.lock", "Package.resolved", "requirements.txt"}
ECOSYSTEMS = {"package-lock.json": "npm", "npm-shrinkwrap.json": "npm", "pnpm-lock.yaml": "npm", "yarn.lock": "npm",
              "bun.lock": "npm", "pubspec.lock": "Pub", "uv.lock": "PyPI", "poetry.lock": "PyPI", "pdm.lock": "PyPI",
              "requirements.txt": "PyPI", "Gemfile.lock": "RubyGems", "Package.resolved": "SwiftURL"}
READ_NAMES = {*LOCKS, *(lock for locks in LOCKS.values() for lock in locks), *SCANNED_LOCKS,
              "bun.lockb", "pnpm-workspace.yaml", ".npmrc", ".yarnrc.yml", "bunfig.toml", "uv.toml", "osv-scanner.toml"}
LOCK_NAMES = (*SCANNED_LOCKS, "bun.lockb", "deno.lock", "Podfile.lock", "Cargo.lock", "go.sum")
CI_PATHS = (".github", "action.yml", "action.yaml")
DEPENDENCY_KEYS = ("dependencies", "devDependencies", "optionalDependencies")
FLOATING = re.compile(r"\s*(latest|next|canary|\*|x|any|)\s*|\s*>=?\s*[\d.]+\s*|(github:|git\+|git:|https?:)(?!.*#[0-9a-f]{40}$).*",
                      re.IGNORECASE)
IMPORT_VERSION = re.compile(r"(?:npm|jsr):/?(?:@[^/@]+/)?[^/@]+(?:@([^/]+))?(?:/.*)?")
EXECUTED_SEARCH = r"npx|pnpx|uvx|dlx|pipx"
PINNED = re.compile(r"@?[^@]+@[v^~]?\d.*|[\w.-]+(\[[\w,]+\])?==\d.*")
RUNNERS = {"npx", "pnpx", "pnpm", "yarn", "uvx", "pipx"}
VALUED = {"--python", "-p", "--from", "--with", "--with-editable", "--index", "--index-url",
          "--extra-index-url", "--spec", "--python-version"}
WORD = re.compile(r"(?:==|[^\s\"'`\[\]{}(),:;|&<>!=%])+")
CI_FIXES = {
    "artipacked": "add persist-credentials: false to the with: of that checkout step, unless a later step pushes with it",
    "dangerous-triggers": "use pull_request or push; where the trigger is needed, never check out or run what it brings",
    "excessive-permissions": "set permissions: {} for the workflow and give each job only what it uses",
    "template-injection": "pass the expression through env: and read it in the script as a quoted variable",
    "unpinned-images": "name the image by its sha256 digest",
    "unpinned-uses": "name the action by its full commit SHA, with the version in a comment",
}


def export(root: Path, tree: str, into: Path) -> None:
    wanted: list[tuple[str, str]] = []
    for entry in git(root, "ls-tree", "-r", "-z", tree).split("\0"):
        if not entry:
            continue
        meta, name = entry.split("\t", 1)
        mode, kind, sha = meta.split()
        chosen = Path(name).name in READ_NAMES or name.startswith(".github/") or name in CI_PATHS
        if chosen and kind == "blob" and mode in ("100644", "100755"):
            wanted.append((sha, name))
    if not wanted:
        return
    result = subprocess.run(["git", "-C", str(root), "cat-file", "--batch"], capture_output=True, check=False,
                            input="".join(f"{sha}\n" for sha, _ in wanted).encode())
    if result.returncode != 0:
        raise SecurityError(f"git cat-file failed: {result.stderr.decode(errors='replace').strip()}")
    data, position = result.stdout, 0
    for _, name in wanted:
        header_end = data.index(b"\n", position)
        size = int(data[position:header_end].split()[2])
        start = header_end + 1
        target = into / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data[start:start + size])
        position = start + size + 1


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
        poetry = _table(content, "tool", "poetry", "dependencies")
        return {**{spec: spec for spec in listed if isinstance(spec, str)},
                **{name: str(spec) for name, spec in poetry.items() if name != "python"}}
    if path.name == "Cargo.toml":
        return {name: str(spec) for name, spec in _table(content, "dependencies").items()}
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
        return _uv_days(value), f'exclude-newer = "{DAYS} days" under [tool.uv] in pyproject.toml'
    return None


def _uv_days(value: Any) -> float:
    match = re.match(r"(\d{4}-\d{2}-\d{2})", str(value or ""))
    if not match:
        return _days(value, 1)
    fixed = time.mktime(time.strptime(match[1], "%Y-%m-%d"))
    return (time.time() - fixed) / DAY_SECONDS


def manifests(tree: Path) -> list[Finding]:
    findings: list[Finding] = []
    for folder, _, names in os.walk(tree):
        for name in sorted(set(names) & set(BINARY_LOCKS)):
            findings.append(Finding("binary-lockfile", (Path(folder) / name).relative_to(tree).as_posix(), name,
                                    "is a binary lockfile that nothing can check", BINARY_LOCKS[name]))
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
    found = git(root, "grep", "-zlIE", EXECUTED_SEARCH, tree, "--", ".", ":(exclude,glob)**/*.md",
                *(f":(exclude,glob)**/{lock}" for lock in LOCK_NAMES), ok=(0, 1))
    findings: dict[tuple[str, str], Finding] = {}
    for line in filter(None, found.split("\0")):
        where = line.split(":", 1)[1]
        text = git(root, "show", f"{tree}:{where}")
        for package in unpinned_runs(text):
            if not PINNED.fullmatch(package):
                findings[(where, package)] = Finding(
                    "unpinned-run", where, package, f"downloads and runs the newest {package} each time",
                    "name the version, as in tool@1.2.3, or install it as a development dependency")
    return list(findings.values())


def unpinned_runs(text: str) -> list[str]:
    words = WORD.findall(text)
    packages = []
    for i, word in enumerate(words):
        runner = os.path.basename(word)
        if runner not in RUNNERS:
            continue
        args = words[i + 1:]
        if args[:1] == ["args"]:
            args = args[1:]
        package = None
        if runner == "npx":
            yes = False
            j = 0
            while j < len(args) and args[j].startswith("-"):
                option = args[j]
                yes |= option in ("-y", "--yes")
                if option in ("-p", "--package"):
                    j += 1
                j += 1
            if yes and j < len(args) and not args[j].startswith("-"):
                package = args[j]
        elif runner in ("pnpm", "yarn"):
            j = 0
            while j < len(args) and args[j].startswith("-"):
                j += 1
            if j < len(args) and args[j] == "dlx":
                package = args[j + 1] if j + 1 < len(args) else None
        elif runner == "pnpx":
            package = next((arg for arg in args if not arg.startswith("-")), None)
        else:
            if runner == "pipx":
                if not args or args[0] != "run":
                    continue
                args = args[1:]
            j = 0
            while j < len(args) and args[j].startswith("-"):
                option, _, value = args[j].partition("=")
                if option in VALUED and not value:
                    j += 1
                    value = args[j] if j < len(args) else ""
                if option in ("--from", "--spec"):
                    package = value
                j += 1
            package = package or (args[j] if j < len(args) else None)
        if package and not any(x in package for x in ("$", "{", "}")) and not PINNED.fullmatch(package):
            packages.append(package)
    return packages


def _database() -> Path:
    return Path(bkf_store.store_dir()) / "osv"


def _lists(database: Path, locks: list[Path]) -> list[Path]:
    return [database / "osv-scalibr" / ecosystem / "all.zip" for ecosystem in sorted({ECOSYSTEMS[lock.name] for lock in locks})]


def _age(path: Path) -> float | None:
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return None


def vulnerabilities(tree: Path) -> list[Finding]:
    locks = sorted(Path(folder) / name for folder, _, names in os.walk(tree) for name in names if name in SCANNED_LOCKS)
    if not locks:
        return []
    database = _database()
    try:
        database.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise SecurityError(f"the vulnerability list cannot be kept in {database}: {error}") from None
    config = tree / ".bkf-osv-scanner.toml"
    config.write_text("")
    command = [program("osv-scanner"), "scan", "source", "--offline-vulnerabilities", "--no-resolve", "--config", str(config),
               "--format", "json", "--allow-no-lockfiles"]
    for lock in locks:
        command += ["--lockfile", str(lock)]
    environ = {**os.environ, "OSV_SCANNER_LOCAL_DB_CACHE_DIRECTORY": str(database)}
    lists = _lists(database, locks)
    ages = [_age(path) for path in lists]
    report = None
    if all(age is not None and age < DATABASE_AGE for age in ages):
        try:
            report = run(command, tree, ok=(0, 1), environ=environ, timeout=DATABASE_TIMEOUT)
        except SecurityError:
            report = None
    if report is None:
        try:
            report = run([*command, "--download-offline-databases"], tree, ok=(0, 1), environ=environ,
                         timeout=DATABASE_TIMEOUT)
            for path in lists:
                if path.is_file():
                    os.utime(path)
        except SecurityError as error:
            if any(age is None or age >= STALE_AFTER for age in ages):
                raise SecurityError(f"the list of known vulnerabilities is missing or over {STALE_AFTER // DAY_SECONDS} "
                                    f"days old and cannot be updated ({error}): run bkf security with network access") from None
            oldest = max(age for age in ages if age is not None) / DAY_SECONDS  # type: ignore[type-var]
            print(f"Note: the list of known vulnerabilities could not be updated, so one from {oldest:.0f} days ago is "
                  f"used: {error}", file=sys.stderr)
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
                identifiers = [*group["ids"], *group.get("aliases", [])]
                severity = float(group.get("max_severity") or 0)
                fixed = _fixed_in(package, group["ids"])
                identifier = group["ids"][0]
                if any(item.startswith("MAL-") for item in identifiers):
                    findings.append(Finding(
                        "malicious-dependency", where, f"{name} {identifier}",
                        f"{name} {version} is a known malicious package ({identifier})",
                        "remove it, and replace every credential of every machine that installed it"))
                elif severity >= CRITICAL_SEVERITY and not fixed:
                    findings.append(Finding(
                        "vulnerable-dependency", where, f"{name} {identifier}",
                        f"{name} {version}: {identifier}, severity {severity}, and no version fixes it",
                        "remove or replace the package; if what it affects is never used here, accept it with the reason"))
                elif severity >= HIGH_SEVERITY and fixed:
                    findings.append(Finding(
                        "vulnerable-dependency", where, f"{name} {identifier}",
                        f"{name} {version}: {identifier}, severity {severity}, fixed in {fixed}",
                        "move each package to the highest version named for it; for one that another package brings, "
                        "update that package or add an override"))
    return findings


def workflows(tree: Path) -> list[Finding]:
    present = [name for name in CI_PATHS if (tree / name).exists()]
    if not any((tree / ".github").rglob("*.y*ml")) and present in ([], [".github"]):
        return []
    report = run([program("zizmor"), "--offline", "--no-config", "--no-ignores", "--no-progress", "--no-exit-codes", "--quiet", "--min-severity", "medium",
                  "--format", "json", *present], tree)
    findings: dict[Finding, None] = {}
    for entry in json.loads(report or "[]"):
        places = [place for place in entry["locations"] if place["symbolic"].get("kind") == "Primary"] or entry["locations"]
        place = places[0]
        where = next(iter(place["symbolic"]["key"].values()))
        where = where.get("verbatim_path") or where.get("given_path") if isinstance(where, dict) else str(where)
        route = [str(next(iter(step.values()))) for step in place["symbolic"]["route"]["route"]]
        job = route[1] if len(route) > 1 and route[0] == "jobs" else ".".join(route[:1])
        subject = f"{job}: {' '.join(place['concrete']['feature'].split())}"
        line = place["concrete"]["location"]["start_point"]["row"] + 1
        findings[Finding(f"ci-{entry['ident']}", where, subject, f"line {line}: {entry['desc']}", 
                         CI_FIXES.get(entry["ident"], f"see {entry['url']}"))] = None
    return list(findings)
