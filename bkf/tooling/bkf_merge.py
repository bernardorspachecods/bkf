"""Queue a session's finished branch to land on the target branch, one session at a time.

Each repository has one queue per target branch, held in the store (merge_store.py). A session is identified by the branch checked
out in its worktree: it enters the queue, waits for its turn, merges the target into its branch, verifies the result,
and lands it; the agent runs the merge, the checks and any conflict resolution itself. `status` reads the queue for
callers that show it, and never changes it.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import bkf_help
import bkf_store
import merge_git
import merge_store
import publish_hint
import session_tmux
from bkf_store import StoreError
from merge_store import MergeError


RECOVERY_EVENTS = ("lock-recovered", "dropped-dormant", "failed")
JSON_SCHEMA = 2
WAIT_TIMEOUT_SECONDS = 540
WAIT_POLL_SECONDS = 1.0
SEEN_EVERY = timedelta(seconds=10)

EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_ENTRY_GONE = 2
EXIT_MOVED = 3
EXIT_MAIN_REFUSED = 4
EXIT_NOT_TURN = 5
EXIT_TIMEOUT = 75
COMMENTS_SHOWN = 20


class Stop(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class CheckFailed(Stop):
    pass


class LiveProbe:
    def __init__(self, store: Path, repo: str, target: str, environ: Mapping[str, str]) -> None:
        self.store = store
        self.repo = repo
        self.target = target
        self.environ = environ

    def window_alive(self, window: str | None) -> bool | None:
        if window is None:
            return None
        return session_tmux.window_alive(window, environ=self.environ)

    def landed(self, branch: str) -> bool:
        return merge_git.is_ancestor(self.repo, f"refs/heads/{branch}", f"refs/heads/{self.target}")


class Context:
    def __init__(self, store: Path, branch: str, worktree: str, repo: str, target: str,
                 environ: Mapping[str, str], lease: timedelta) -> None:
        self.store = store
        self.branch = branch
        self.worktree = worktree
        self.repo = repo
        self.target = target
        self.environ = environ
        self.lease = lease
        self.path = merge_store.queue_path(store, repo, target)

    def probe(self) -> LiveProbe:
        return LiveProbe(self.store, self.repo, self.target, self.environ)


def build_parser() -> argparse.ArgumentParser:
    import merge_flow

    parser = bkf_help.GroupParser(prog="bkf merge", description=__doc__, without_subcommand=merge_flow.build_parser())
    commands = parser.add_subparsers(dest="command", required=True)

    def session_options(sub: argparse.ArgumentParser, *, target: bool = True) -> None:
        sub.add_argument("--worktree", metavar="PATH",
                         help="the session's worktree (default: the current folder's)")
        if target:
            sub.add_argument("--target", metavar="BRANCH",
                             help="the branch the work lands on (default: the queue the branch is in, else origin's HEAD, main or master)")

    enter = commands.add_parser("enter", help="join the queue at the back, from a tmux window")
    session_options(enter)
    wait = commands.add_parser("wait", help="block until the turn is yours (exit 0), joining the queue if needed")
    session_options(wait)
    wait.add_argument("--timeout", type=float, default=WAIT_TIMEOUT_SECONDS, metavar="S",
                      help=f"seconds to wait before exit 75 (default {WAIT_TIMEOUT_SECONDS})")
    verify = commands.add_parser("verify", help="run bkf check when the repository declares it, and record the "
                                                "branch and target heads")
    session_options(verify)
    land = commands.add_parser("land", help="fast-forward the target to the verified branch")
    session_options(land)
    fail = commands.add_parser("fail", help="give up the turn: the branch gets the reason and leaves the queue")
    session_options(fail)
    fail.add_argument("--reason", required=True, metavar="TEXT")
    leave = commands.add_parser("leave", help="cancel: leave the queue and give the turn to the next")
    session_options(leave)

    status = commands.add_parser("status", help="show the queues, one per repository and target (read-only)")
    status.add_argument("--repo", metavar="DIR", help="only the queues of the repository holding DIR")
    status.add_argument("--worktree", metavar="PATH", help="also report this worktree's branch and place")
    status.add_argument("--json", action="store_true", help="print one JSON object")

    parser.set_defaults()
    return parser


def _place(explicit: str | None) -> tuple[str, str, str]:
    path = explicit or merge_git.toplevel(os.getcwd())
    if not path:
        raise Stop(EXIT_REFUSED, "no worktree: run it inside the session's worktree or pass --worktree")
    path = str(Path(path).resolve())
    branch = merge_git.branch_of(path)
    if branch is None:
        raise Stop(EXIT_REFUSED, f"no branch is checked out at {path}")
    return path, branch, bkf_store.repo_identity(path)


def _window_of(environ: Mapping[str, str]) -> str:
    if session_tmux.pane_of(environ) is None:
        raise Stop(EXIT_REFUSED, session_tmux.NOT_IN_WINDOW)
    return session_tmux.where(environ).window_id


def _context(args: argparse.Namespace, store: Path, environ: Mapping[str, str]) -> Context:
    worktree, branch, repo = _place(args.worktree)
    merge_store.migrate(store, repo)
    target = _target(args.target, store, repo, branch)
    return Context(store, branch, worktree, repo, target, environ, merge_store.lease_length(environ))


def _target(explicit: str | None, store: Path, repo: str, branch: str) -> str:
    if explicit:
        return explicit
    targets = sorted(queue["target"] for queue in merge_store.holding_queues(store, repo, branch))
    if len(targets) > 1:
        raise Stop(EXIT_REFUSED, f"{branch} is in the merge queues of {repo} for {', '.join(targets)}: "
                                 "pass --target with the one you mean")
    return targets[0] if targets else merge_git.detect_target(repo)


@dataclasses.dataclass(frozen=True)
class _CommentScan:
    worktree: str | None
    head: str | None
    refusal: str | None


def _scan_comments(ctx: Context) -> _CommentScan | None:
    try:
        import bkf_comments
    except ModuleNotFoundError:
        return None
    if not bkf_comments.enforced():
        return None
    queue = merge_store.load(ctx.path)
    index = merge_store.find(queue, ctx.branch) if queue is not None else None
    if index is None:
        return _CommentScan(None, None, None)
    entry = queue["entries"][index]
    head = merge_git.head_of(entry["worktree"])
    try:
        findings = bkf_comments.find_comments(Path(entry["worktree"]))
    except bkf_comments.CommentsError as error:
        return _CommentScan(entry["worktree"], head, f"bkf comments cannot check {entry['branch']}: {error}")
    if not findings:
        return _CommentScan(entry["worktree"], head, None)
    shown = [f"{finding.path}:{finding.line}: {finding.text}" for finding in findings[:COMMENTS_SHOWN]]
    if len(findings) > COMMENTS_SHOWN:
        shown.append(f"... and {len(findings) - COMMENTS_SHOWN} more")
    return _CommentScan(entry["worktree"], head, "\n".join([
        f"{bkf_comments.count_line(findings)} on {entry['branch']}: the merge queue does not verify a branch with comments",
        *shown,
        bkf_comments.FIX_LINE,
        "run bkf comments in the worktree to list them all",
    ]))


def _refuse_comments(scan: _CommentScan | None, entry: dict[str, Any], head: str) -> None:
    if scan is None:
        return
    if scan.worktree != entry["worktree"]:
        raise Stop(EXIT_REFUSED, "the branch was not checked for comments: run bkf merge again")
    if scan.head != head:
        raise Stop(EXIT_REFUSED, "the branch changed while bkf comments checked it: run bkf merge again")
    if scan.refusal is not None:
        raise Stop(EXIT_REFUSED, scan.refusal)


def _run_checks(ctx: Context) -> str | None:
    import check_plan

    worktree = Path(ctx.worktree)
    try:
        check_plan.declared(worktree)
    except check_plan.CheckError as error:
        raise Stop(EXIT_REFUSED, str(error)) from None
    import bkf_check

    def ready(queue: dict[str, Any], now: datetime) -> None:
        entry = _turn_entry(queue, ctx.branch)
        _check_here(ctx, entry)
        _require_clean(entry)
        entry["verified"] = None
        main = merge_git.ref_sha(ctx.repo, f"refs/heads/{ctx.target}")
        if main is None or not merge_git.is_ancestor(ctx.repo, main, f"refs/heads/{entry['branch']}"):
            raise Stop(EXIT_MOVED, f"the branch does not contain {ctx.target}: run bkf merge again, which merges it")

    _mutate(ctx, ready)
    head = merge_git.head_of(worktree)
    if bkf_check.main([], worktree, landing_on=ctx.target) != bkf_check.EXIT_OK:
        raise CheckFailed(EXIT_REFUSED, "bkf check did not pass on the branch, so it cannot land: fix it, commit and "
                                        "run bkf merge again, or give up the turn with bkf merge fail --reason TEXT")
    return head


def _require_clean(entry: dict[str, Any]) -> None:
    if not merge_git.is_clean(entry["worktree"]):
        raise Stop(EXIT_REFUSED, f"uncommitted changes in {entry['worktree']}: commit them on the branch first")


def _check_here(ctx: Context, entry: dict[str, Any]) -> None:
    if Path(entry["worktree"]).resolve() != Path(ctx.worktree).resolve():
        raise Stop(EXIT_REFUSED, f"the branch is queued from {entry['worktree']}: run it there or pass --worktree")


def _mutate(ctx: Context, action: Callable[[dict[str, Any], datetime], int | None]) -> int | None:
    with bkf_store.locked(ctx.store):
        queue = merge_store.load(ctx.path) or merge_store.new_queue(ctx.repo, ctx.target)
        before = merge_store.copy_queue(queue)
        now = merge_store.now_utc()
        try:
            for found in merge_store.recover(queue, now, ctx.lease, ctx.probe()):
                print(f"Removed {found.branch} from the merge queue: {found.reason}.")
            merge_store.renew(queue, now, ctx.lease, branch=ctx.branch)
            return action(queue, now)
        finally:
            if queue != before:
                merge_store.save(ctx.store, ctx.path, queue)


def _turn_entry(queue: dict[str, Any], branch: str) -> dict[str, Any]:
    head = merge_store.holder(queue)
    if head is not None and head["branch"] == branch:
        return head
    if merge_store.find(queue, branch) is None:
        kind, reason = _gone(queue, branch)
        raise Stop(EXIT_NOT_TURN, f"not in the merge queue: {_gone_message(kind, reason)}")
    raise Stop(EXIT_NOT_TURN, f"not your turn: {head['branch']} holds the turn, your entry waits")


def _join(ctx: Context, queue: dict[str, Any], now: datetime, window: str | None) -> None:
    merge_store.add(queue, ctx.branch, ctx.worktree, window, now)
    merge_store.promote(queue, now, ctx.lease)


def _position(queue: dict[str, Any], branch: str) -> str:
    index = merge_store.find(queue, branch)
    if index is None:
        return ""
    if merge_store.holder(queue) is queue["entries"][index]:
        return "It is your turn"
    return f"Position {index + 1}, {index} ahead"


def _plans_of(ctx: Context) -> list[Path]:
    import bkf_plan

    return bkf_plan.coordinated_plans(bkf_plan.scope_for(ctx.environ, Path(ctx.worktree)))


def _refuse_unfinished_plans(ctx: Context) -> None:
    import bkf_plan

    refusals = [refusal for plan in _plans_of(ctx) if (refusal := bkf_plan.landing_refusal(plan)) is not None]
    if refusals:
        raise Stop(EXIT_REFUSED, "\n".join(refusals))


def cmd_enter(args: argparse.Namespace, store: Path, environ: Mapping[str, str]) -> int:
    ctx = _context(args, store, environ)
    if ctx.branch == ctx.target:
        raise Stop(EXIT_REFUSED, f"branch {ctx.branch} is the target: only a session's own branch joins the queue")
    window = _window_of(environ)
    _refuse_unfinished_plans(ctx)

    def action(queue: dict[str, Any], now: datetime) -> int:
        index = merge_store.find(queue, ctx.branch)
        if index is None:
            _join(ctx, queue, now, window)
            verb = "Entered the merge queue"
        else:
            entry = queue["entries"][index]
            if Path(entry["worktree"]).resolve() != Path(ctx.worktree).resolve():
                raise Stop(EXIT_REFUSED, f"already in the merge queue from {entry['worktree']}: "
                                         "run enter from that worktree")
            entry["seen"] = merge_store.stamp(now)
            entry["window"] = window
            verb = "Already in the merge queue"
        print(f"{verb} for {ctx.target} ({ctx.branch}). {_position(queue, ctx.branch)}.")
        print("Next: run bkf merge wait; it returns when the turn is yours.")
        return EXIT_OK

    return _mutate(ctx, action) or EXIT_OK


def cmd_wait(args: argparse.Namespace, store: Path, environ: Mapping[str, str]) -> int:
    ctx = _context(args, store, environ)
    deadline = time.monotonic() + args.timeout
    joined = False

    def action(queue: dict[str, Any], now: datetime) -> int | None:
        nonlocal joined
        index = merge_store.find(queue, ctx.branch)
        if index is None:
            if joined:
                kind, reason = _gone(queue, ctx.branch)
                raise Stop(EXIT_ENTRY_GONE, f"your entry left the merge queue: {_gone_message(kind, reason)}")
            _join(ctx, queue, now, _window_of(environ))
            print(f"Entered the merge queue for {ctx.target} ({ctx.branch}).")
            index = merge_store.find(queue, ctx.branch)
        joined = True
        entry = queue["entries"][index]
        if entry["state"] == "turn":
            print(f"Your turn on {ctx.target}: branch {entry['branch']}. Next, unless bkf merge is what waited: bkf "
                  f"merge, which keeps this turn, merges {ctx.target} into the branch, runs the checks bkf.json declares "
                  "(run the repository's own first when it declares none) and lands. Resolve conflicts yourself; if you "
                  "cannot, bkf merge fail --reason TEXT.")
            return EXIT_OK
        if now - merge_store.parse(entry["seen"]) >= SEEN_EVERY:
            entry["seen"] = merge_store.stamp(now)
        return None

    while True:
        code = _mutate(ctx, action)
        if code is not None:
            return code
        if time.monotonic() >= deadline:
            print(f"Still waiting for your turn on {ctx.target} after {args.timeout:g} seconds: run bkf merge wait again.")
            return EXIT_TIMEOUT
        time.sleep(WAIT_POLL_SECONDS)


def _gone(queue: dict[str, Any], branch: str) -> tuple[str, str]:
    for event in reversed(queue["events"]):
        if event["branch"] != branch:
            continue
        if event["event"] == "left":
            return "takeout", ""
        if event["event"] == "landed":
            return "landed", event["reason"] or "it landed"
        if event["event"] in RECOVERY_EVENTS:
            return "recovery", event["reason"] or "the queue removed it"
    return "recovery", "the queue dropped it"


def _gone_message(kind: str, reason: str) -> str:
    if kind == "takeout":
        return ("the owner took the branch out of the merge queue. Stop the merge flow: do not land, and do not "
                "re-enter on your own; tell the owner and wait for instructions")
    if kind == "landed":
        return f"its branch already landed ({reason}), so there is nothing left to land; enter again only with new commits"
    return (f"the queue removed it, not the owner: {reason}. You may run bkf merge enter again if you still want "
            "to land; it joins the back of the queue")


def cmd_verify(args: argparse.Namespace, store: Path, environ: Mapping[str, str], *, checks: bool = True) -> int:
    ctx = _context(args, store, environ)
    scan = _scan_comments(ctx)
    checked = _run_checks(ctx) if checks and (scan is None or scan.refusal is None) else None

    def action(queue: dict[str, Any], now: datetime) -> int:
        entry = _turn_entry(queue, ctx.branch)
        _check_here(ctx, entry)
        _require_clean(entry)
        head = merge_git.head_of(entry["worktree"])
        main = merge_git.ref_sha(ctx.repo, f"refs/heads/{ctx.target}")
        if head is None or main is None:
            raise Stop(EXIT_REFUSED, f"cannot read the branch {entry['branch']} or {ctx.target}")
        _refuse_comments(scan, entry, head)
        if checked is not None and checked != head:
            raise Stop(EXIT_REFUSED, "the branch changed while bkf check ran: run bkf merge again")
        entry["verified"] = {"head": head, "main": main}
        entry["phase"] = "testing"
        merge_store.log(queue, now, ctx.branch, "verified", f"{head[:12]} on {ctx.target} at {main[:12]}")
        print(f"Verified {entry['branch']} at {head[:12]} on {ctx.target} at {main[:12]}. Next: bkf merge land.")
        return EXIT_OK

    return _mutate(ctx, action) or EXIT_OK


def cmd_land(args: argparse.Namespace, store: Path, environ: Mapping[str, str]) -> int:
    ctx = _context(args, store, environ)

    def action(queue: dict[str, Any], now: datetime) -> int:
        entry = _turn_entry(queue, ctx.branch)
        _check_here(ctx, entry)
        verified = entry["verified"]
        if verified is None:
            raise Stop(EXIT_MOVED, "not verified: run bkf merge, which verifies and lands")
        head = merge_git.head_of(entry["worktree"])
        if head != verified["head"]:
            raise Stop(EXIT_MOVED, "the branch changed after verify: run bkf merge again")
        main = merge_git.ref_sha(ctx.repo, f"refs/heads/{ctx.target}")
        if main != verified["main"]:
            merge_store.log(queue, now, ctx.branch, "main-moved",
                            f"{ctx.target} moved from {verified['main'][:12]} to {(main or '-')[:12]}")
            raise Stop(EXIT_MOVED, f"{ctx.target} moved after verify: run bkf merge again, which merges it")
        if main is None or not merge_git.is_ancestor(ctx.repo, main, head):
            raise Stop(EXIT_MOVED, f"the branch does not contain {ctx.target}: run bkf merge again, which merges it")
        checkout = merge_git.checkout_of(ctx.repo, ctx.target)
        if checkout is not None and not merge_git.is_clean(checkout):
            raise Stop(EXIT_MAIN_REFUSED, f"the checkout of {ctx.target} at {checkout} has uncommitted changes; "
                                          "the owner must clean it before you land")
        entry["phase"] = "landing"
        merge_store.save(ctx.store, ctx.path, queue)
        refusal = merge_git.fast_forward(ctx.repo, ctx.target, entry["branch"], main)
        if refusal is not None:
            entry["phase"] = "testing"
            raise Stop(EXIT_MAIN_REFUSED, f"{ctx.target} did not move: {refusal}")
        merge_store.remove(queue, ctx.branch)
        landed = f"{entry['branch']} at {head[:12]}"
        merge_store.log(queue, now, ctx.branch, "landed", landed)
        merge_store.promote(queue, now, ctx.lease)
        print(f"Landed {entry['branch']} on {ctx.target}. To land more work, commit and run bkf merge enter again; "
              "to clean up, bkf merge --close.")
        return EXIT_OK

    code = _mutate(ctx, action) or EXIT_OK
    import merge_passes
    import plan_causes

    for plan in _plans_of(ctx):
        plan_causes.landed(plan)
    merge_passes.landed(Path(ctx.worktree), ctx.target)
    publish_hint.say_if_publishable(merge_git.main_checkout(Path(ctx.worktree)) or ctx.worktree)
    return code


def cmd_fail(args: argparse.Namespace, store: Path, environ: Mapping[str, str]) -> int:
    reason = " ".join(args.reason.split())
    if not reason:
        raise Stop(EXIT_REFUSED, "--reason needs text")
    ctx = _context(args, store, environ)

    def action(queue: dict[str, Any], now: datetime) -> int:
        entry = _turn_entry(queue, ctx.branch)
        if entry["phase"] == "landing":
            raise Stop(EXIT_REFUSED, "a land is in progress: it finishes or is settled first")
        merge_store.remove(queue, ctx.branch)
        merge_store.log(queue, now, ctx.branch, "failed", reason)
        merge_store.promote(queue, now, ctx.lease)
        print(f"Failed {entry['branch']}: {reason}. "
              "Fix the branch, commit, then bkf merge enter again (the back of the queue).")
        return EXIT_OK

    return _mutate(ctx, action) or EXIT_OK


def cmd_leave(args: argparse.Namespace, store: Path, environ: Mapping[str, str]) -> int:
    ctx = _context(args, store, environ)

    def action(queue: dict[str, Any], now: datetime) -> int:
        index = merge_store.find(queue, ctx.branch)
        if index is None:
            print(f"Branch {ctx.branch} is not in the merge queue; nothing to leave.")
            return EXIT_OK
        if queue["entries"][index]["phase"] == "landing":
            raise Stop(EXIT_REFUSED, "a land is in progress: it finishes or is settled first")
        merge_store.remove(queue, ctx.branch)
        merge_store.log(queue, now, ctx.branch, "left")
        merge_store.promote(queue, now, ctx.lease)
        print(f"Left the merge queue for {ctx.target}.")
        return EXIT_OK

    return _mutate(ctx, action) or EXIT_OK


def _queue_view(queue: dict[str, Any], stale: dict[str, bool], probe: LiveProbe) -> dict[str, Any]:
    head = merge_store.holder(queue)
    lock = None
    if head is not None:
        lock = {
            "branch": head["branch"], "worktree": head["worktree"], "window": head["window"],
            "since": head["turn_since"], "lease_until": head["lease_until"],
            "phase": head["phase"], "stale": stale[head["branch"]],
        }
    entries = [
        {
            "position": index, "branch": entry["branch"], "worktree": entry["worktree"],
            "window": entry["window"], "state": entry["state"], "entered": entry["entered"],
            "turn_since": entry["turn_since"], "stale": stale[entry["branch"]],
        }
        for index, entry in enumerate(queue["entries"], start=1)
    ]
    return {
        "repo": queue["repo"],
        "target": queue["target"],
        "target_head": merge_git.ref_sha(queue["repo"], f"refs/heads/{queue['target']}"),
        "lock": lock,
        "entries": entries,
        "events": queue["events"],
    }


def _place_view(queues: list[dict[str, Any]], branch: str) -> dict[str, Any]:
    for queue in queues:
        for position, entry in enumerate(queue["entries"], start=1):
            if entry["branch"] == branch:
                return {"in_queue": True, "position": position, "state": entry["state"],
                        "queue_ahead": position - 1}
    return {"in_queue": False, "position": None, "state": None, "queue_ahead": None}


def _status_queues(args: argparse.Namespace, store: Path, place: tuple[str, str, str] | None) -> list[Path]:
    if args.repo is not None:
        return merge_store.queue_paths(store, bkf_store.repo_identity(args.repo))
    if place is not None:
        return merge_store.queue_paths(store, place[2])
    return merge_store.queue_paths(store)


def cmd_status(args: argparse.Namespace, store: Path, environ: Mapping[str, str]) -> int:
    lease = merge_store.lease_length(environ)
    now = merge_store.now_utc()
    place = _place(args.worktree) if args.worktree is not None else None
    queues = []
    for path in _status_queues(args, store, place):
        queue = merge_store.load(path)
        if queue is None:
            continue
        probe = LiveProbe(store, queue["repo"], queue["target"], environ)
        queues.append(_queue_view(queue, merge_store.stale_map(queue, now, lease, probe), probe))
    payload: dict[str, Any] = {
        "schema": JSON_SCHEMA,
        "store": str(store.absolute()),
        "queues": queues,
    }
    if place is not None:
        payload["place"] = _place_view(merge_store.holding_queues(store, place[2], place[1]), place[1])
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return EXIT_OK
    _print_status(payload, place[1] if place is not None else None)
    return EXIT_OK


def _print_status(payload: dict[str, Any], branch: str | None) -> None:
    if not payload["queues"]:
        print("The merge queue is empty.")
    for queue in payload["queues"]:
        print(f"{queue['repo']} lands on {queue['target']} (head {(queue['target_head'] or '-')[:12]})")
        lock = queue["lock"]
        if lock:
            flag = "  STALE" if lock["stale"] else ""
            print(f"  turn: {lock['branch']} phase {lock['phase'] or '-'} since {lock['since']}{flag}")
        for entry in queue["entries"]:
            flag = "  STALE" if entry["stale"] else ""
            print(f"  {entry['position']}. {entry['branch']}  {entry['state']}  {entry['worktree']}{flag}")
    if "place" in payload:
        place = payload["place"]
        print(f"branch {branch}: in queue {place['in_queue']}, position {place['position']}, "
              f"state {place['state']}, queue ahead {place['queue_ahead']}")


def main(argv: list[str] | None = None, environ: Mapping[str, str] = os.environ, store: Path | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else list(argv)
    if arguments in (["-h"], ["--help"]):
        build_parser().print_help()
        return EXIT_OK
    if not arguments or arguments[0].startswith("-"):
        import merge_flow

        return merge_flow.run(arguments, environ, store or bkf_store.store_dir(environ))
    parser = build_parser()
    args = parser.parse_args(arguments)
    handlers = {
        "enter": cmd_enter, "wait": cmd_wait, "verify": cmd_verify, "land": cmd_land,
        "fail": cmd_fail, "leave": cmd_leave, "status": cmd_status,
    }
    try:
        return handlers[args.command](args, store or bkf_store.store_dir(environ), environ)
    except Stop as stop:
        print(f"bkf merge: {stop.message}", file=sys.stderr)
        return stop.code
    except (MergeError, StoreError, session_tmux.TmuxError, merge_git.GitError, OSError) as error:
        print(f"bkf merge: {error}", file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
