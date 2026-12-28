from __future__ import annotations

import argparse
import os
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import bkf_git
import bkf_plan
import git_trash
import merge_git
import publish_hint
import session_tmux
import teardown
import unit_wave
from unit_diffbase import snapshot_tree
from unit_errors import RunError


DESCRIPTION = """Finish with this session's worktree: delete it and everything made for it, which is its branch, the
worktrees of the units it launched, its Xcode builds, its scratch files and what the repository's worktree.close
commands remove (emulators, simulators, databases). Refuses while it holds work that did not land: bkf merge --close
lands the work and then does the same. With --window the session's own window closes after it; in the main checkout,
or once the worktree is deleted, closing the window is all it does."""


@dataclass(frozen=True)
class Unit:
    folder: Path
    tree: Path

    @property
    def name(self) -> str:
        return f"{self.folder.parent.parent.name}/{self.folder.name}"


def units_of(worktree: Path, environ: Mapping[str, str]) -> list[Unit]:
    scope = bkf_plan.scope_for(environ, worktree)
    found = []
    for root in (scope.runs, scope.pending):
        for owner in sorted((root / scope.repo).glob(f"*/units/*/{unit_wave.worktree_owner(Path()).name}")):
            made_by = Path(owner.read_text(encoding="utf-8").rstrip("\n"))
            if made_by.resolve() == worktree:
                found.append(Unit(owner.parent, (owner.parent / "worktree").resolve()))
    return found


def _holds_work(unit: Unit) -> bool:
    if not unit.tree.is_dir() or any((unit.folder / name).exists() for name in ("pre-integration", "discarded")):
        return False
    base = (unit.folder / "base").read_text(encoding="utf-8").strip()
    return snapshot_tree(unit.tree) != base


def _in_use(units: list[Unit]) -> list[Unit]:
    if not units:
        return []
    listing = subprocess.run(["lsof", "-a", "-d", "cwd", "-u", str(os.getuid()), "-Fn"],
                             capture_output=True, text=True, check=False).stdout
    folders = [Path(line[1:]) for line in listing.splitlines() if line.startswith("n/")]
    return [unit for unit in units if any(folder.is_relative_to(unit.tree) for folder in folders)]


def _unlanded(main: Path, worktree: Path, branch: str | None, target: str) -> int:
    tip = merge_git.head_of(worktree)
    if tip is None or merge_git.is_ancestor(main, tip, f"refs/heads/{target}"):
        return 0
    if branch is not None and tip in (bkf_git._merged_heads(main, branch) or ()):
        return 0
    return merge_git.count_commits(main, f"refs/heads/{target}", tip)


def refusals(main: Path, worktree: Path, branch: str | None, target: str, units: list[Unit]) -> list[str]:
    found = []
    if not merge_git.is_clean(worktree):
        found.append("uncommitted changes")
    commits = _unlanded(main, worktree, branch, target)
    if commits:
        found.append(f"{commits} commit(s) that are not on {target}")
    found += [f"the unit {unit.name} has changes that were not integrated" for unit in units if _holds_work(unit)]
    return found


def close_units(main: Path, units: list[Unit]) -> None:
    busy = _in_use(units)
    if busy:
        raise teardown.TeardownError("an agent or a process is still working in " + ", ".join(u.name for u in busy)
                                     + ": wait for it to end, then close again")
    for unit in units:
        if unit.tree.is_dir():
            teardown.remove(main, unit.tree, force=True)
        unit_wave.worktree_owner(unit.folder).unlink(missing_ok=True)


def close(main: Path, worktree: Path, branch: str | None, target: str, *, drop: bool,
          environ: Mapping[str, str]) -> None:
    units = units_of(worktree, environ)
    lost = refusals(main, worktree, branch, target, units)
    if lost and not drop:
        raise teardown.TeardownError(
            "nothing was deleted, because this worktree holds " + "; ".join(lost) + ".\n"
            "To keep the work: commit, then bkf merge --close. To throw it away: bkf close --drop.")
    if lost:
        saved = git_trash.save(main, [worktree, *(unit.tree for unit in units)])
        print(f"Saved for 30 days as {saved}: {'; '.join(lost)}.")
    os.chdir(main)
    close_units(main, units)
    teardown.remove(main, worktree, force=drop)
    if branch is not None and branch != target:
        merge_git.drop_branch(main, branch)
        print(f"Deleted the branch {branch}.")
    print(f"Next: cd {main}")


def refuse_working_units(checkout: Path, environ: Mapping[str, str]) -> None:
    busy = [folder for folder, launcher in unit_wave.launching_units(environ)
            if checkout == launcher or (checkout.is_relative_to(launcher) and not launcher.exists())]
    if busy:
        names = ", ".join(Unit(folder, folder / "worktree").name for folder in busy)
        raise teardown.TeardownError(f"the window stays open, because an agent of {names} is still working: "
                                     "wait for it to end, then close again")


def close_window(environ: Mapping[str, str]) -> int:
    if session_tmux.close_caller_later(environ):
        print(f"This window closes in {session_tmux.CALLER_CLOSE_DELAY} s: end your turn now, without a message.")
        return 0
    print("The window cannot be closed: this is not an agent session in tmux.", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bkf close", description=DESCRIPTION)
    parser.add_argument("--drop", action="store_true",
                        help="throw away work that did not land; git keeps a copy of it for 30 days")
    parser.add_argument("--window", action="store_true",
                        help="then close this session's own window (its tmux pane, the terminal tab), when the user "
                             "asks for it")
    args = parser.parse_args(argv)
    environ = os.environ if environ is None else environ
    try:
        folder = os.getcwd()
    except FileNotFoundError:
        folder = None
    try:
        if folder is None and args.window:
            if environ.get("PWD"):
                refuse_working_units(Path(environ["PWD"]).resolve(), environ)
            print("This session's folder no longer exists: nothing to delete.")
            return close_window(environ)
        top = None if folder is None else merge_git.toplevel(folder)
        if top is None:
            print("bkf close: run it inside the session's worktree", file=sys.stderr)
            return 2
        worktree = Path(top).resolve()
        checkout = Path(merge_git.main_checkout(worktree) or worktree).resolve()
        if args.window:
            refuse_working_units(worktree, environ)
        if checkout == worktree:
            print("This session is in the main checkout: nothing to close.")
        else:
            close(checkout, worktree, merge_git.branch_of(worktree), merge_git.detect_target(checkout),
                  drop=args.drop, environ=environ)
            if not args.drop:
                publish_hint.say_if_publishable(checkout)
    except (merge_git.GitError, bkf_plan.PlanError, RunError, OSError) as error:
        print(f"bkf close: {error}", file=sys.stderr)
        return 1
    return close_window(environ) if args.window else 0
