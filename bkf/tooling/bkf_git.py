from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import merge_git
import teardown


PRUNE_HELP = (
    "Finds local branches merged into the default branch and the worktrees on them with no uncommitted "
    "changes. Prints what it would delete; --write deletes those worktrees and branches. Never deletes the "
    "default branch, the branch checked out in this worktree, the main checkout, or a dirty worktree, and "
    "never touches remote branches. A branch whose tip is not an ancestor of the default branch counts as "
    "merged only when `gh pr list --state merged --head <branch>` returns its tip; without gh it is kept "
    "and listed as unknown."
)


def _run(cwd: str | Path, *arguments: str, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *arguments], capture_output=True, text=True, check=False, timeout=timeout,
    )


def _repository(directory: str | Path) -> Path | None:
    top = merge_git.toplevel(directory)
    return None if top is None else Path(top).resolve()


@dataclass(frozen=True)
class Candidate:
    branch: str
    tip: str
    worktree: str | None


@dataclass(frozen=True)
class Plan:
    default: str
    delete: tuple[Candidate, ...]
    kept: tuple[tuple[str, str], ...]
    unknown: tuple[str, ...]


def _merged_heads(repo: Path, branch: str) -> set[str] | None:
    if shutil.which("gh") is None:
        return None
    try:
        result = subprocess.run(
            ["gh", "pr", "list", "--state", "merged", "--head", branch, "--json", "headRefOid"],
            cwd=repo, capture_output=True, text=True, check=False, timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    try:
        listing = json.loads(result.stdout)
    except ValueError:
        return None
    if not isinstance(listing, list):
        return None
    return {item["headRefOid"] for item in listing if isinstance(item, dict) and item.get("headRefOid")}


def _checkouts(repo: Path) -> tuple[Path | None, dict[str, Path]]:
    main: Path | None = None
    branches: dict[str, Path] = {}
    path: Path | None = None
    listing = _run(repo, "worktree", "list", "--porcelain").stdout
    for line in listing.splitlines():
        if line.startswith("worktree "):
            path = Path(line[len("worktree "):]).resolve()
            if main is None:
                main = path
        elif line.startswith("branch refs/heads/") and path is not None:
            branches[line[len("branch refs/heads/"):]] = path
    return main, branches


def _has_own_commit(repo: Path, branch: str) -> bool:
    entries = _run(repo, "reflog", "show", "--format=%H", f"refs/heads/{branch}").stdout.split()
    return len(entries) > 1


def _local_branches(repo: Path) -> list[str]:
    listing = _run(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").stdout
    return [name for name in listing.splitlines() if name]


def plan(repo: Path) -> Plan:
    default = merge_git.detect_target(repo)
    default_ref = f"refs/heads/{default}"
    main, checkouts = _checkouts(repo)
    delete: list[Candidate] = []
    kept: list[tuple[str, str]] = []
    unknown: list[str] = []
    for branch in _local_branches(repo):
        if branch == default:
            continue
        tip = merge_git.ref_sha(repo, f"refs/heads/{branch}")
        if tip is None:
            continue
        if not _has_own_commit(repo, branch):
            kept.append((branch, "no commit of its own yet"))
            continue
        worktree = checkouts.get(branch)
        if worktree == main:
            kept.append((branch, "checked out in the main checkout"))
            continue
        if worktree == repo:
            kept.append((branch, "checked out in this worktree"))
            continue
        if not merge_git.is_ancestor(repo, tip, default_ref):
            heads = _merged_heads(repo, branch)
            if heads is None:
                unknown.append(branch)
                continue
            if tip not in heads:
                kept.append((branch, f"not merged into {default}"))
                continue
        if worktree is not None:
            try:
                clean = merge_git.is_clean(worktree)
            except merge_git.GitError:
                kept.append((branch, f"cannot read the status of {worktree}"))
                continue
            if not clean:
                kept.append((branch, f"uncommitted changes in {worktree}"))
                continue
        delete.append(Candidate(branch, tip, str(worktree) if worktree is not None else None))
    return Plan(default, tuple(delete), tuple(kept), tuple(unknown))


def _show(prune: Plan, writing: bool) -> None:
    if not prune.delete:
        print(f"nothing to prune: no branch is merged into {prune.default} with a clean worktree")
    else:
        print("deleted:" if writing else "would delete (run with --write to delete):")
        for candidate in prune.delete:
            line = f"  branch {candidate.branch}"
            if candidate.worktree is not None:
                line += f" and worktree {candidate.worktree}"
            print(line)
    for branch, reason in prune.kept:
        print(f"kept {branch}: {reason}")
    if prune.unknown:
        print("unknown merge status, kept (gh is needed to check squash or rebase merges):")
        for branch in prune.unknown:
            print(f"  {branch}")


def _write(repo: Path, prune: Plan) -> int:
    failed = 0
    main = merge_git.main_checkout(repo) or repo
    for candidate in prune.delete:
        if merge_git.ref_sha(repo, f"refs/heads/{candidate.branch}") != candidate.tip:
            print(f"kept {candidate.branch}: it moved since the preview")
            failed += 1
            continue
        if candidate.worktree is not None:
            try:
                teardown.remove(main, candidate.worktree)
            except (merge_git.GitError, OSError) as error:
                print(f"kept {candidate.branch}: {candidate.worktree} was not removed: {error}")
                failed += 1
                continue
        deleted = _run(repo, "update-ref", "-d", f"refs/heads/{candidate.branch}", candidate.tip)
        if deleted.returncode != 0:
            print(f"kept {candidate.branch}: git refused to delete it: {deleted.stderr.strip()}")
            failed += 1
    return 1 if failed else 0


def prune_main(argv: list[str] | None = None, directory: str | Path | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bkf prune", description=PRUNE_HELP)
    parser.add_argument("--write", action="store_true", help="delete the worktrees and branches the preview lists")
    args = parser.parse_args(argv)
    repo = _repository(directory or os.getcwd())
    if repo is None:
        print("bkf prune: run it inside a git repository", file=sys.stderr)
        return 2
    try:
        prune = plan(repo)
    except merge_git.GitError as error:
        print(f"bkf prune: {error}", file=sys.stderr)
        return 2
    _show(prune, args.write)
    if not args.write:
        return 0
    return _write(repo, prune)
