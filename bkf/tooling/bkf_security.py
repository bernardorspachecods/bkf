from __future__ import annotations

import argparse
import dataclasses
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import merge_git
import security_secrets
import security_supply
from security_rules import Finding, SecurityError, Settings, settings
from unit_diffbase import snapshot_tree
from unit_errors import RunError

EXIT_OK = 0
EXIT_RED = 1
EXIT_REFUSED = 2
AREAS = ("secrets", "dependencies", "ci")
SHOWN_SUBJECTS = 8


@dataclasses.dataclass(frozen=True)
class Report:
    new: list[Finding]
    old: list[Finding]
    accepted: list[Finding]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bkf security",
        description="Prove that nothing in this repository folder is worth stealing, that its dependencies are locked, "
                    "aged and free of known vulnerabilities, and that its workflows are safe. Without options it fails "
                    "on what this branch brings and on what is on disk, and counts what the target branch already had.",
    )
    parser.add_argument("areas", nargs="*", metavar="AREA", help=f"only these: {', '.join(AREAS)}")
    parser.add_argument("--all", action="store_true", help="fail on what the target branch already had too (CI and releases)")
    parser.add_argument("--target", metavar="BRANCH", help="the branch this work lands on (default: the repository's)")
    parser.add_argument("--json", action="store_true", help="print the findings as JSON")
    return parser


def base_of(root: Path, target: str | None = None) -> str | None:
    head = merge_git.head_of(root)
    if head is None:
        return None
    try:
        target = target or merge_git.detect_target(root)
    except merge_git.GitError:
        return None
    on_target = merge_git.branch_of(root) == target
    local = None if on_target else merge_git.ref_sha(root, f"refs/heads/{target}")
    tip = local or merge_git.ref_sha(root, f"refs/remotes/origin/{target}")
    if tip is None:
        return None
    found = subprocess.run(["git", "-C", str(root), "merge-base", head, tip], capture_output=True, text=True, check=False)
    return found.stdout.strip() or None


def _of_tree(root: Path, tree: str, areas: tuple[str, ...]) -> list[Finding]:
    with tempfile.TemporaryDirectory(prefix="bkf-security.") as directory:
        folder = Path(directory).resolve()
        security_supply.export(root, tree, folder)
        jobs: list[Callable[[], list[Finding]]] = []
        if "dependencies" in areas:
            jobs += [lambda: security_supply.manifests(folder), lambda: security_supply.executed(root, tree),
                     lambda: security_supply.vulnerabilities(folder)]
        if "ci" in areas:
            jobs.append(lambda: security_supply.workflows(folder))
        with ThreadPoolExecutor() as pool:
            return [finding for found in pool.map(lambda job: job(), jobs) for finding in found]


def inspect(root: Path, rules: Settings, areas: tuple[str, ...] = AREAS, target: str | None = None,
            everything: bool = False) -> Report:
    base = base_of(root, target)
    always: list[Finding] = []
    if "secrets" in areas:
        always = security_secrets.on_disk(root, rules, base) + security_secrets.in_commits(root, None if everything else base)
    current = _of_tree(root, snapshot_tree(root), areas)
    before = set(_of_tree(root, base, areas)) if base and current else set()
    found = sorted({*always, *current})
    accepted = [finding for finding in found if rules.allows(finding)]
    old = [finding for finding in found if finding in before and finding not in accepted]
    return Report([finding for finding in found if finding not in before and finding not in accepted], old, accepted)


def show(findings: list[Finding]) -> None:
    groups: dict[tuple[str, str, str], list[Finding]] = {}
    for finding in findings:
        groups.setdefault((finding.rule, finding.path, finding.fix), []).append(finding)
    for (rule, path, fix), group in groups.items():
        print(f"\n{path}  [{rule}]")
        for finding in group[:SHOWN_SUBJECTS]:
            print(f"  {finding.message}")
        if len(group) > SHOWN_SUBJECTS:
            print(f"  and {len(group) - SHOWN_SUBJECTS} more: "
                  f"{', '.join(finding.subject for finding in group[SHOWN_SUBJECTS:])}")
        print(f"  To fix: {fix}.")


def report(found: Report, everything: bool) -> int:
    failing = sorted([*found.new, *found.old]) if everything else found.new
    show(failing)
    if found.old and not everything:
        print(f"\n{len(found.old)} more were already on the target branch; bkf security --all shows them.")
    if found.accepted:
        print(f"\n{len(found.accepted)} accepted in bkf.json.")
    if not failing:
        print("Nothing to fix.")
        return EXIT_OK
    print(f"\n{len(failing)} to fix. If one does not apply here, add it to security.accepted in bkf.json with its rule, "
          "path, subject and reason.")
    return EXIT_RED


def main(argv: list[str] | None = None, directory: str | Path | None = None) -> int:
    args = build_parser().parse_args(argv)
    unknown = [area for area in args.areas if area not in AREAS]
    if unknown:
        print(f"bkf security: no area named {', '.join(unknown)}; the areas are {', '.join(AREAS)}", file=sys.stderr)
        return EXIT_REFUSED
    top = merge_git.toplevel(directory or os.getcwd())
    if top is None:
        print("bkf security: run it inside a git repository", file=sys.stderr)
        return EXIT_REFUSED
    root = Path(top).resolve()
    try:
        found = inspect(root, settings(root), tuple(args.areas) or AREAS, args.target, args.all)
    except (SecurityError, RunError, merge_git.GitError) as error:
        print(f"bkf security: {error}", file=sys.stderr)
        return EXIT_REFUSED
    if args.json:
        print(json.dumps({key: [dataclasses.asdict(finding) for finding in getattr(found, key)]
                          for key in ("new", "old", "accepted")}, indent=2))
        return EXIT_RED if found.new or (args.all and found.old) else EXIT_OK
    return report(found, args.all)


if __name__ == "__main__":
    raise SystemExit(main())
