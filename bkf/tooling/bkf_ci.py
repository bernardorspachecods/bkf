from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

import bkf_help
import merge_git
from bkf_common import DECLARATION_NAME, OFF_KEY

SECTION = "ci"
VARIABLE = "CI_RUNNER"
MACHINES = {"devlab": "pc", "mac": "mac"}
DEFAULT = "devlab"
VERSION = 1
LABEL = re.compile(r"[a-z0-9][a-z0-9-]*")
WORKFLOWS = ".github/workflows"
GH_SECONDS = 30
PARALLEL = 8
EXIT_OK = 0
EXIT_RED = 1
EXIT_REFUSED = 2


class CiError(Exception):
    pass


@dataclass(frozen=True)
class Ci:
    label: str
    dependabot: str | None = None


@dataclass(frozen=True)
class Finding:
    where: str
    message: str


Gh = Callable[[list[str]], subprocess.CompletedProcess[str]]


def parse(content: object, where: str = DECLARATION_NAME) -> Ci | None:
    if not isinstance(content, dict) or SECTION not in content:
        return None
    entry = content[SECTION]
    if isinstance(entry, dict) and OFF_KEY in entry:
        reason = entry[OFF_KEY]
        if set(entry) != {OFF_KEY} or not isinstance(reason, str) or not reason.strip():
            raise CiError(f'{where}: ci must be {{"off": "<reason>"}} with a non-empty reason')
        return None
    if not isinstance(entry, dict):
        raise CiError(f'{where}: ci must be an object: {{"version": {VERSION}, "label": "<runner label>"}}')
    unknown = sorted(set(entry) - {"version", "label", "dependabot"})
    if unknown:
        raise CiError(f"{where}: ci has unknown keys {', '.join(unknown)}; the keys are version, label and dependabot")
    if entry.get("version") != VERSION:
        raise CiError(f"{where}: ci.version must be {VERSION}")
    label = entry.get("label")
    if not isinstance(label, str) or not LABEL.fullmatch(label):
        raise CiError(f"{where}: ci.label must be the repository's runner label, lowercase letters, digits and dashes, "
                      f"such as hub; got {label!r}")
    dependabot = entry.get("dependabot")
    if dependabot is not None and (not isinstance(dependabot, str) or not LABEL.fullmatch(dependabot.replace(".", "-"))):
        raise CiError(f"{where}: ci.dependabot must be a GitHub-hosted runner label, such as ubuntu-24.04; got {dependabot!r}")
    return Ci(label, dependabot)


def declared(root: Path) -> Ci | None:
    path = root / DECLARATION_NAME
    if not path.is_file():
        return None
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise CiError(f"{DECLARATION_NAME} is not readable JSON: {error}") from None
    return parse(content)


def runs_on(ci: Ci) -> str:
    machines = json.dumps({name: ["self-hosted", ci.label, label, "ci"] for name, label in MACHINES.items()},
                          separators=(",", ":"))
    chosen = (f"fromJSON('{machines}')[vars.{VARIABLE} || '{DEFAULT}'] || "
              f"fromJSON(format('{VARIABLE} is {{0}}, which is not {' or '.join(MACHINES)}', vars.{VARIABLE}))")
    if ci.dependabot:
        bot = "'dependabot[bot]'"
        chosen = (f"((github.actor == {bot} || github.event.pull_request.user.login == {bot}) && "
                  f"fromJSON('[\"{ci.dependabot}\"]')) || {chosen}")
    return f"${{{{ {chosen} }}}}"


def _self_hosted(value: object) -> bool:
    if isinstance(value, str):
        return "self-hosted" in value
    if isinstance(value, list):
        return any(_self_hosted(item) for item in value)
    if isinstance(value, dict):
        return any(_self_hosted(item) for item in value.values())
    return False


def _workflows(root: Path) -> list[Path]:
    folder = root / WORKFLOWS
    if not folder.is_dir():
        return []
    return sorted(path for path in folder.iterdir() if path.is_file() and path.suffix in {".yml", ".yaml"})


def findings(root: Path) -> list[Finding]:
    ci = declared(root)
    expected = runs_on(ci) if ci else None
    found: list[Finding] = []
    reader = YAML(typ="safe")
    for path in _workflows(root):
        where = path.relative_to(root).as_posix()
        try:
            document = reader.load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, YAMLError) as error:
            found.append(Finding(where, f"cannot be read as YAML: {error}"))
            continue
        jobs = document.get("jobs") if isinstance(document, dict) else None
        if not isinstance(jobs, dict):
            continue
        for name, job in jobs.items():
            value = job.get("runs-on") if isinstance(job, dict) else None
            if not _self_hosted(value) or value == expected:
                continue
            if expected is None:
                found.append(Finding(f"{where}: jobs.{name}", "runs on a self-hosted runner, but bkf.json declares no ci "
                                     f'section: add "ci": {{"version": {VERSION}, "label": "<runner label>"}}, then use '
                                     "the line bkf ci runs-on prints"))
            else:
                found.append(Finding(f"{where}: jobs.{name}", "hardcodes its machine: set runs-on to exactly the line "
                                     "bkf ci runs-on prints (a YAML alias to it also counts)"))
    return found


def check(root: Path) -> int:
    try:
        found = findings(root)
    except CiError as error:
        print(f"bkf ci: {error}", file=sys.stderr)
        return EXIT_RED
    if not found:
        print("bkf ci: every self-hosted job takes its machine from bkf")
        return EXIT_OK
    for finding in found:
        print(f"{finding.where}: {finding.message}")
    ci = declared(root)
    if ci:
        print(f"\nruns-on: {runs_on(ci)}")
    return EXIT_RED


def _gh(arguments: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(["gh", *arguments], capture_output=True, text=True, timeout=GH_SECONDS, check=False)
    except FileNotFoundError:
        raise CiError("gh is not installed: install it with `brew install gh` and sign in with `gh auth login`") from None
    except subprocess.TimeoutExpired:
        raise CiError(f"gh {' '.join(arguments[:3])} did not answer within {GH_SECONDS} seconds") from None


def _ran(gh: Gh, arguments: list[str]) -> str:
    result = gh(arguments)
    if result.returncode != 0:
        raise CiError(f"gh {' '.join(arguments)} failed: {(result.stderr or result.stdout).strip() or result.returncode}")
    return result.stdout


def repositories(gh: Gh) -> dict[str, Ci]:
    listed = json.loads(_ran(gh, ["repo", "list", "--no-archived", "--limit", "1000", "--json", "nameWithOwner"]))
    names = [entry["nameWithOwner"] for entry in listed]

    def read(name: str) -> tuple[str, Ci | None]:
        result = gh(["api", f"repos/{name}/contents/{DECLARATION_NAME}", "--jq", ".content"])
        if result.returncode != 0:
            if "Not Found" in result.stderr or "404" in result.stderr:
                return name, None
            raise CiError(f"cannot read {name}'s {DECLARATION_NAME}: {result.stderr.strip()}")
        try:
            content = json.loads(base64.b64decode(result.stdout))
        except ValueError:
            return name, None
        return name, parse(content, f"{name}'s {DECLARATION_NAME}")

    with ThreadPoolExecutor(PARALLEL) as pool:
        return {name: ci for name, ci in pool.map(read, names) if ci is not None}


def current(gh: Gh, name: str) -> str | None:
    result = gh(["variable", "get", VARIABLE, "--repo", name])
    if result.returncode == 0:
        return result.stdout.strip()
    if "not found" in (result.stderr + result.stdout).lower():
        return None
    raise CiError(f"cannot read {VARIABLE} of {name}: {result.stderr.strip()}")


def machine(arguments: list[str], gh: Gh) -> int:
    if len(arguments) > 1:
        raise CiError(f"give one machine: bkf ci machine [{'|'.join(MACHINES)}]")
    wanted = arguments[0] if arguments else None
    if wanted is not None and wanted not in MACHINES:
        raise CiError(f"{wanted} is not a machine; the machines are {', '.join(MACHINES)}")
    found = repositories(gh)
    if not found:
        print(f"no repository has a ci section in its {DECLARATION_NAME} on GitHub")
        return EXIT_OK
    width = max(len(name) for name in found)
    invalid = False
    for name in sorted(found):
        if wanted is not None:
            _ran(gh, ["variable", "set", VARIABLE, "--repo", name, "--body", wanted])
            print(f"{name.ljust(width)}  {wanted}")
            continue
        value = current(gh, name)
        if value is None:
            print(f"{name.ljust(width)}  {DEFAULT} (no {VARIABLE})")
        elif value in MACHINES:
            print(f"{name.ljust(width)}  {value}")
        else:
            invalid = True
            print(f"{name.ljust(width)}  INVALID {VARIABLE}={value}: its CI fails until you run bkf ci machine "
                  f"{'|'.join(MACHINES)}")
    return EXIT_RED if invalid else EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = bkf_help.GroupParser(
        prog="bkf ci",
        description="Choose the machine that runs the self-hosted CI of every repository whose bkf.json declares ci, "
                    "and hold each workflow to the one runs-on line that obeys it.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    chosen = commands.add_parser("machine", help="show each repository's machine, or set it in all of them")
    chosen.add_argument("machine", nargs="?", choices=tuple(MACHINES), help="the machine every repository's CI runs on")
    commands.add_parser("runs-on", help="print the runs-on line every self-hosted job of this repository must use")
    commands.add_parser("check", help="fail when a self-hosted job of this repository hardcodes its machine")
    return parser


def _root() -> Path:
    top = merge_git.toplevel(str(Path.cwd()))
    if top is None:
        raise CiError("run it inside a git repository")
    return Path(top).resolve()


def main(argv: list[str] | None = None, gh: Gh = _gh) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "machine":
            return machine([args.machine] if args.machine else [], gh)
        root = _root()
        if args.command == "check":
            return check(root)
        ci = declared(root)
        if ci is None:
            raise CiError(f'{DECLARATION_NAME} declares no ci section: add "ci": {{"version": {VERSION}, "label": "<runner label>"}}')
        print(runs_on(ci))
        return EXIT_OK
    except CiError as error:
        print(f"bkf ci: {error}", file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
