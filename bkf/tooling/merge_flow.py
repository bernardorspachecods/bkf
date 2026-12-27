from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path

import bkf_close
import bkf_common
import bkf_merge
import bkf_plan
import bkf_store
import merge_git
import merge_store
import session_tmux
from bkf_merge import (
    EXIT_ENTRY_GONE, EXIT_MOVED, EXIT_NOT_TURN, EXIT_OK, EXIT_REFUSED, EXIT_TIMEOUT, CheckFailed, Stop,
)
from merge_store import MergeError
from bkf_store import StoreError
from unit_errors import RunError


MOVED_RETRIES = 3
DESCRIPTION = """Land this session's finished branch on the target: join the queue (or keep the place it has),
wait for the turn, merge the target into the branch, verify and land. The subcommands enter, wait, verify, land,
fail, leave and status are the steps of this flow."""
DIRTY = ("uncommitted changes: commit only this session's paths (git add <paths> && git commit -m ...), "
         "or everything with git add -A && git commit -m ...; then bkf merge again")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bkf merge", description=DESCRIPTION)
    parser.add_argument("--target", metavar="BRANCH",
                        help="the branch the work lands on (default: the queue the branch is in, else origin's HEAD, main or master)")
    parser.add_argument("--close", action="store_true",
                        help="after landing, delete this worktree, its branch and everything made for it, as bkf close does")
    parser.add_argument("--window", action="store_true",
                        help="with --close: then close this session's own window (its tmux pane, the terminal tab)")
    return parser


def run(argv: list[str], environ: Mapping[str, str], store: Path) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.window and not args.close:
        parser.error("--window goes with --close: bkf merge --close --window")
    try:
        return _flow(args, store, environ)
    except Stop as stop:
        print(f"bkf merge: {stop.message}", file=sys.stderr)
        return _exit_code(stop.code)
    except (MergeError, StoreError, session_tmux.TmuxError, merge_git.GitError, OSError) as error:
        print(f"bkf merge: {error}", file=sys.stderr)
        return EXIT_REFUSED


def _exit_code(code: int) -> int:
    if code in (EXIT_ENTRY_GONE, EXIT_NOT_TURN):
        return EXIT_ENTRY_GONE
    return EXIT_REFUSED


def _session_worktree() -> str:
    path = merge_git.toplevel(os.getcwd())
    if not path:
        raise Stop(EXIT_REFUSED, "no worktree: run it inside the session's worktree")
    return str(Path(path).resolve())


def _flow(args: argparse.Namespace, store: Path, environ: Mapping[str, str]) -> int:
    worktree = _session_worktree()
    if args.window:
        bkf_close.refuse_working_units(Path(worktree), environ)
    if not merge_git.is_clean(worktree):
        raise Stop(EXIT_REFUSED, DIRTY)
    options = argparse.Namespace(worktree=None, target=args.target, timeout=bkf_merge.WAIT_TIMEOUT_SECONDS)
    ctx = bkf_merge._context(options, store, environ)
    options.target = ctx.target
    if ctx.branch == ctx.target:
        raise Stop(EXIT_REFUSED, f"branch {ctx.branch} is the target: only a session's own branch joins the queue")
    if merge_git.is_ancestor(ctx.repo, f"refs/heads/{ctx.branch}", f"refs/heads/{ctx.target}"):
        print(f"{ctx.branch} is already on {ctx.target}: nothing to land.")
        if args.close:
            return _finish(ctx, worktree, args, environ)
        print("To delete its worktree, its branch and everything made for them, bkf merge --close.")
        return EXIT_OK
    if not _queued(ctx):
        bkf_merge.cmd_enter(options, store, environ)
    while bkf_merge.cmd_wait(options, store, environ) == EXIT_TIMEOUT:
        pass
    reason = _checks_off(worktree)
    if reason is not None:
        print(f"checks off: {reason}")
    _land(ctx, options, store, environ, checks=reason is None)
    return _finish(ctx, worktree, args, environ) if args.close else EXIT_OK


def _finish(ctx: bkf_merge.Context, worktree: str, args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    _close(ctx, worktree, environ)
    if args.window:
        return bkf_close.close_window(environ)
    print("If the user asks to close this window: bkf close --window.")
    return EXIT_OK


def _queued(ctx: bkf_merge.Context) -> bool:
    queue = merge_store.load(ctx.path)
    return queue is not None and merge_store.find(queue, ctx.branch) is not None


def _checks_off(worktree: str) -> str | None:
    try:
        content = json.loads((Path(worktree) / bkf_common.DECLARATION_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(content, dict):
        return None
    try:
        return bkf_common.off_reason(content, "check")
    except ValueError as error:
        raise Stop(EXIT_REFUSED, str(error)) from None


def _land(ctx: bkf_merge.Context, options: argparse.Namespace, store: Path, environ: Mapping[str, str],
          checks: bool) -> None:
    moved = 0
    while True:
        if merge_git.merge_into(ctx.worktree, ctx.target):
            raise Stop(EXIT_REFUSED, f"conflicts with {ctx.target}: resolve the conflicts, commit, then bkf merge again")
        try:
            _verify(ctx, options, store, environ, checks)
            bkf_merge.cmd_land(options, store, environ)
            return
        except Stop as stop:
            if stop.code != EXIT_MOVED:
                raise
        moved += 1
        if moved > MOVED_RETRIES:
            raise Stop(EXIT_REFUSED, f"{ctx.target} kept moving while the branch was merged: bkf merge again")
        print(f"{ctx.target} moved after the branch merged it: merging it again ({moved} of {MOVED_RETRIES}).")


def _verify(ctx: bkf_merge.Context, options: argparse.Namespace, store: Path, environ: Mapping[str, str],
            checks: bool) -> None:
    try:
        bkf_merge.cmd_verify(options, store, environ, checks=checks)
    except CheckFailed:
        reason = f"bkf check did not pass on {ctx.branch}"
        bkf_merge.cmd_fail(argparse.Namespace(worktree=None, target=options.target, reason=reason), store, environ)
        raise Stop(EXIT_REFUSED, f"{reason}: fix it, commit, then bkf merge again") from None


def _close(ctx: bkf_merge.Context, worktree: str, environ: Mapping[str, str]) -> None:
    main = merge_git.main_checkout(worktree)
    if main is None or Path(main).resolve() == Path(worktree).resolve():
        print("This session is in the main checkout: nothing to remove.")
        return
    try:
        bkf_close.close(Path(main).resolve(), Path(worktree), ctx.branch, ctx.target, drop=False, environ=environ)
    except (merge_git.GitError, bkf_plan.PlanError, RunError) as error:
        raise Stop(EXIT_REFUSED, f"landed on {ctx.target}, but the cleanup stopped: {error}") from None
