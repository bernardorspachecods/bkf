from __future__ import annotations

import argparse
import dataclasses
import os
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import bkf_store
import check_plan
import merge_git
from check_plan import CheckError, Declaration, Plan, Step
from check_store import Store
from unit_errors import RunError
from unit_gate import stop_group, tail_of

EXIT_OK = 0
EXIT_RED = 1
EXIT_REFUSED = 2
POLL_SECONDS = 0.05
FAILURE_LINES = 60
MOST_JOBS = 6
STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP)


@dataclasses.dataclass
class Running:
    step: Step
    process: subprocess.Popen[bytes]
    log: Path
    slot: int
    started: float


@dataclasses.dataclass(frozen=True)
class Result:
    step: Step
    status: str
    seconds: float
    log: Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bkf check",
        description="Run the checks this work needs: the steps of bkf.json whose inputs changed and that have not "
                    "already passed on the same content. Run it without options when the work is finished.",
    )
    parser.add_argument("steps", nargs="*", metavar="STEP", help="run only these steps, also when they already passed")
    parser.add_argument("--fast", action="store_true", help="leave the slow steps out, for a check in the middle of the work")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--commit", action="store_true", help="only the steps marked for the commit (the pre-commit hook runs it)")
    mode.add_argument("--all", action="store_true", help="every step, whatever changed or already passed (CI and releases)")
    parser.add_argument("--list", action="store_true", help="say what would run and why, and run nothing")
    parser.add_argument("--times", action="store_true", help="show how long each step has taken in this repository")
    return parser


def default_jobs() -> int:
    return max(2, min(MOST_JOBS, (os.cpu_count() or 2) // 2))


def ago(seconds: float) -> str:
    if seconds < 90:
        return f"{seconds:.0f}s ago"
    if seconds < 5400:
        return f"{seconds / 60:.0f} min ago"
    return f"{seconds / 3600:.0f} h ago"


def choose(plan: Plan, store: Store, args: argparse.Namespace) -> tuple[list[Step], list[str]]:
    chosen: list[Step] = []
    notes: list[str] = []
    for step in plan.declaration.steps:
        if args.steps and step.name not in args.steps:
            continue
        if args.commit and not step.commit:
            continue
        forced = args.all or bool(args.steps)
        age = None if forced else store.proof_age(check_plan.key_of(plan, step))
        if not forced and step.name in plan.unchanged:
            notes.append(f"unchanged  {step.name}: same as {plan.unchanged[step.name]}")
        elif age is not None:
            notes.append(f"passed     {step.name}: on this content, {ago(age)}")
        elif args.fast and step.slow:
            notes.append(f"left out   {step.name}: slow, bkf check runs it")
        elif check_plan.missing_program(step):
            notes.append(f"SKIPPED    {step.name}: {step.requires} is not installed")
        else:
            chosen.append(step)
    return chosen, notes


def _start(root: Path, step: Step, log: Path, slot: int) -> Running:
    with open(log, "wb") as output:
        process = subprocess.Popen(
            ["bash", "-c", step.run], cwd=root, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    return Running(step, process, log, slot, time.monotonic())


def _finish(store: Store, item: Running, timed_out: bool) -> Result:
    stop_group(item.process, item.process.pid)
    store.free_slot(item.slot)
    passed = item.process.returncode == 0 and not timed_out
    status = "passed" if passed else "timed out" if timed_out else f"exit {item.process.returncode}"
    return Result(item.step, status, time.monotonic() - item.started, item.log)


def run_steps(root: Path, steps: list[Step], store: Store, logs: Path, jobs: int) -> list[Result]:
    waiting = sorted(steps, key=lambda step: not step.slow)
    running: list[Running] = []
    results: list[Result] = []
    try:
        while waiting or running:
            while waiting:
                slot = store.take_slot(jobs)
                if slot is None:
                    break
                step = waiting.pop(0)
                running.append(_start(root, step, logs / f"{step.name.replace('/', '-')}.log", slot))
            for item in list(running):
                timed_out = time.monotonic() - item.started > item.step.timeout
                if item.process.poll() is None and not timed_out:
                    continue
                running.remove(item)
                result = _finish(store, item, timed_out)
                results.append(result)
                print(f"{'ok' if result.status == 'passed' else 'FAILED':<10} {result.step.name} "
                      f"({result.seconds:.0f}s)", flush=True)
            time.sleep(POLL_SECONDS)
    finally:
        for item in running:
            _finish(store, item, False)
    return results


def _prove(plan: Plan, store: Store, results: list[Result]) -> list[str]:
    passed = [result.step for result in results if result.status == "passed"]
    if not passed:
        return []
    after = check_plan.build(plan.root, plan.declaration)
    edited = []
    for step in passed:
        key = check_plan.key_of(plan, step)
        if check_plan.key_of(after, step) == key:
            store.prove(key)
        else:
            edited.append(step.name)
    return edited


def _report_failures(results: list[Result]) -> None:
    for result in results:
        if result.status == "passed":
            continue
        print(f"\n== {result.step.name}: {result.status}\n   command: {result.step.run}\n   whole log: {result.log}\n")
        print(tail_of(result.log, FAILURE_LINES))


def check(root: Path, declaration: Declaration, args: argparse.Namespace) -> int:
    store = _open_store(root)
    plan = check_plan.build(root, declaration)
    chosen, notes = choose(plan, store, args)
    if plan.unclaimed and not (args.commit or args.steps):
        shown = ", ".join(plan.unclaimed[:5]) + (f" and {len(plan.unclaimed) - 5} more" if len(plan.unclaimed) > 5 else "")
        print(f"No step declares these changed files, so nothing counts as unchanged: {shown}. Add them to the inputs "
              "of the steps that read them, or to check.ignore in bkf.json when no step does.")
    for note in notes:
        print(note)
    if args.list:
        for step in chosen:
            print(f"would run  {step.name}: {step.run}")
        return EXIT_OK
    if not chosen:
        print("Nothing to run.")
        return EXIT_OK
    started = time.monotonic()
    results = run_steps(root, chosen, store, store.new_run(), default_jobs())
    store.record([
        {"at": int(time.time()), "step": result.step.name, "seconds": round(result.seconds, 1), "status": result.status}
        for result in results
    ])
    edited = _prove(plan, store, results)
    red = [result for result in results if result.status != "passed"]
    _report_failures(red)
    if edited:
        print(f"Files changed while these steps ran, so their pass does not count: {', '.join(edited)}. Run bkf check again.")
    total = time.monotonic() - started
    if red:
        print(f"{len(red)} of {len(results)} steps failed in {total:.0f}s: {', '.join(result.step.name for result in red)}")
        return EXIT_RED
    if edited:
        return EXIT_RED
    print(f"{len(results)} steps passed in {total:.0f}s.")
    return EXIT_OK


def show_times(store: Store) -> int:
    by_step: dict[str, list[float]] = {}
    for entry in store.past():
        by_step.setdefault(entry["step"], []).append(entry["seconds"])
    if not by_step:
        print("No step has run here yet.")
        return EXIT_OK
    width = max(len(name) for name in by_step)
    print(f"{'step'.ljust(width)}  runs  median  slowest   total")
    for name, seconds in sorted(by_step.items(), key=lambda item: -sum(item[1])):
        print(f"{name.ljust(width)}  {len(seconds):4}  {statistics.median(seconds):5.0f}s  {max(seconds):6.0f}s  "
              f"{sum(seconds) / 60:4.0f} min")
    return EXIT_OK


def _interrupted(signum: int, frame: object) -> None:
    raise SystemExit(128 + signum)


def _open_store(root: Path) -> Store:
    repo = bkf_store.repo_identity(root)
    store = Store(repo)
    try:
        for folder in (store.home, store.slots):
            folder.mkdir(parents=True, exist_ok=True)
            tempfile.TemporaryFile(dir=folder).close()
    except OSError as error:
        print(f"The bkf state folder cannot be written ({error}), so what passes here is not remembered.")
        return Store(repo, {"BKF_STATE_DIR": tempfile.mkdtemp(prefix="bkf-check.")})
    return store


def main(argv: list[str] | None = None, directory: str | Path | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.steps and (args.fast or args.commit or args.all):
        print("bkf check: name steps, or pass --fast, --commit or --all, not both", file=sys.stderr)
        return EXIT_REFUSED
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        del os.environ[name]
    top = merge_git.toplevel(directory or os.getcwd())
    if top is None:
        print("bkf check: run it inside a git repository", file=sys.stderr)
        return EXIT_REFUSED
    root = Path(top).resolve()
    previous = {number: signal.signal(number, _interrupted) for number in STOP_SIGNALS}
    try:
        declaration = check_plan.declared(root)
        if declaration is None:
            print("bkf check: this repository declares no checks (a check section in bkf.json)", file=sys.stderr)
            return EXIT_REFUSED
        unknown = [name for name in args.steps if name not in {step.name for step in declaration.steps}]
        if unknown:
            print(f"bkf check: no step named {', '.join(unknown)}; the steps are "
                  f"{', '.join(step.name for step in declaration.steps)}", file=sys.stderr)
            return EXIT_REFUSED
        if args.times:
            return show_times(Store(bkf_store.repo_identity(root)))
        return check(root, declaration, args)
    except (CheckError, RunError, merge_git.GitError) as error:
        print(f"bkf check: {error}", file=sys.stderr)
        return EXIT_REFUSED
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
