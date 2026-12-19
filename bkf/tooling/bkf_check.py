from __future__ import annotations

import argparse
import dataclasses
import os
import posixpath
import shlex
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Iterable

import bkf_security
import bkf_store
import check_broker
import check_plan
import merge_git
import prepare_record
import session_prepare
import unit_checkout
from check_plan import Budgets, CheckError, Declaration, Plan, Step
from check_store import Store
from unit_errors import RunError
from unit_gate import DELEGATED_VARIABLE, stop_group, tail_of, unit_sandbox_refusal

EXIT_OK = 0
EXIT_RED = 1
EXIT_REFUSED = 2
PASSED = "passed"
EDITED = "files changed while it ran"
POLL_SECONDS = 0.05
SHOWN_FILES = 5
FAILURE_LINES = 60
MOST_JOBS = 6
SECURITY_TIMEOUT = 1200
NOTE = "Note: "
STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP)
CHANGED_VARIABLE = "BKF_CHANGED"
CORES_VARIABLE = "BKF_CORES"
CHANGED_FILE = "changed.txt"
MODES = ("fast", "full", "all", "steps", "commit")
CHECKS_MEASURED = 50


@dataclasses.dataclass
class Claim:
    lock: int | None
    slots: list[int]
    cores: int
    env: dict[str, str] = dataclasses.field(default_factory=dict)
    hold: check_broker.Hold | None = None


@dataclasses.dataclass
class Asked:
    step: Step
    hold: check_broker.Hold
    lock: int | None
    told: bool = False


@dataclasses.dataclass
class Running:
    step: Step
    process: subprocess.Popen[bytes]
    log: Path
    claim: Claim
    started: float
    waited: float


@dataclasses.dataclass(frozen=True)
class Result:
    step: Step
    status: str
    seconds: float
    log: Path
    started: float
    edited: tuple[str, ...] = ()
    waited: float = 0
    cores: int = 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bkf check",
        description="Run the checks this work needs: the steps of bkf.json whose inputs changed and that have not "
                    "already passed on the same content, and the security checks every repository gets. Run it without options when the work is finished.",
    )
    parser.add_argument("steps", nargs="*", metavar="STEP", help="run only these steps")
    parser.add_argument("--again", action="store_true",
                        help="run the named steps also when they already passed or are unchanged")
    parser.add_argument("--fast", action="store_true", help="leave the slow steps out, for a check in the middle of the work")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--commit", action="store_true", help="only the steps marked for the commit (the pre-commit hook runs it)")
    mode.add_argument("--all", action="store_true", help="every step, whatever changed or already passed (CI and releases)")
    parser.add_argument("--list", action="store_true", help="say what would run and why, and run nothing")
    parser.add_argument("--times", action="store_true", help="show how long steps and checks have taken in this repository, against its budgets")
    return parser


def own_steps(everything: bool, target: str | None, staged: bool = False) -> tuple[Step, ...]:
    options = (["--all"] if everything else []) + (["--target", target] if target else [])
    command = [sys.executable, str(Path(bkf_security.__file__).resolve()), *options]
    secrets = [*command, *(["--staged"] if staged else []), "secrets"]
    return (
        Step(check_plan.OWN_PREFIX + "secrets", shlex.join(secrets), (check_plan.WHOLE_REPOSITORY,),
             commit=True, timeout=SECURITY_TIMEOUT, always=True),
        Step(check_plan.OWN_PREFIX + "dependencies", shlex.join([*command, "dependencies", "ci"]),
             (check_plan.WHOLE_REPOSITORY,), slow=True, timeout=SECURITY_TIMEOUT),
    )


def default_jobs() -> int:
    return max(2, min(MOST_JOBS, (os.cpu_count() or 2) // 2))


def ago(seconds: float) -> str:
    if seconds < 90:
        return f"{seconds:.0f}s ago"
    if seconds < 5400:
        return f"{seconds / 60:.0f} min ago"
    return f"{seconds / 3600:.0f} h ago"


def mode_of(args: argparse.Namespace) -> str:
    if args.steps:
        return "steps"
    return next((mode for mode in ("fast", "all", "commit") if getattr(args, mode)), "full")


def choose(plan: Plan, store: Store, args: argparse.Namespace) -> tuple[list[Step], list[str], list[str]]:
    skipped: list[str] = []
    chosen: list[Step] = []
    notes: list[str] = []
    for step in plan.declaration.steps:
        if args.steps and step.name not in args.steps:
            continue
        if args.commit and not step.commit:
            continue
        forced = args.all or args.again
        age = None if forced else store.proof_age(check_plan.key_of(plan, step))
        if age is None and plan.fast:
            age = store.proof_age(check_plan.key_of(plan, step, fast=True))
        if not forced and step.name in plan.unchanged:
            notes.append(f"unchanged  {step.name}: same as {plan.unchanged[step.name]}")
        elif age is not None:
            notes.append(f"passed     {step.name}: on this content, {ago(age)}")
        elif args.fast and step.slow:
            notes.append(f"left out   {step.name}: slow, bkf check runs it")
        elif step.ci and not (args.all or args.steps):
            notes.append(f"left out   {step.name}: CI runs it")
        elif check_plan.missing_program(step):
            notes.append(f"SKIPPED    {step.name}: {step.requires} is not installed")
            skipped.append(step.name)
        else:
            chosen.append(step)
    return chosen, notes, skipped


def _release(store: Store, claim: Claim) -> None:
    store.free_slots(claim.slots)
    if claim.lock is not None:
        store.free_slot(claim.lock)
    if claim.hold is not None:
        claim.hold.release()


def shown_command(step: Step) -> str:
    return step.run if step.dir == check_plan.WHOLE_REPOSITORY else f"cd {shlex.quote(step.dir)} && {step.run}"


def _no_file(step: Step, tests: check_plan.Tests) -> str:
    globs = next(kind.files for kind in tests.kinds if kind.name == step.kind)
    return (f"{check_plan.DECLARATION_NAME}: check.steps.{step.name}: no tracked file belongs to the kind {step.kind} "
            f"({', '.join(globs)}): fix its globs or those of an earlier kind that takes its files, or remove the step")


def _argv(plan: Plan, step: Step) -> tuple[list[str], Path]:
    if step.kind is None:
        return ["bash", "-c", step.run], plan.root
    files = plan.files[step.name]
    if not files:
        return ["bash", "-c", 'printf "%s\\n" "$1"; exit 1', "bash", _no_file(step, plan.declaration.tests)], plan.root
    command = check_plan.kind_command(step.run, [posixpath.relpath(path, step.dir) for path in files])
    return ["bash", "-c", command], plan.root / step.dir


def _start(plan: Plan, step: Step, log: Path, claim: Claim, changed: Path | None, waited: float) -> Running:
    environ = {name: value for name, value in os.environ.items() if name != CHANGED_VARIABLE}
    if changed is not None and step.changed:
        environ[CHANGED_VARIABLE] = str(changed)
    environ.update(claim.env)
    environ[CORES_VARIABLE] = str(claim.cores)
    argv, folder = _argv(plan, step)
    with open(log, "wb") as output:
        process = subprocess.Popen(
            argv, cwd=folder, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
            start_new_session=True, env=environ,
        )
    return Running(step, process, log, claim, time.monotonic(), waited)


def _finish(store: Store, item: Running, timed_out: bool) -> Result:
    stop_group(item.process, item.process.pid)
    _release(store, item.claim)
    passed = item.process.returncode == 0 and not timed_out
    status = PASSED if passed else "timed out" if timed_out else f"exit {item.process.returncode}"
    return Result(item.step, status, time.monotonic() - item.started, item.log, item.started, waited=item.waited,
                  cores=item.claim.cores)


class Schedule:
    def __init__(self, plan: Plan, steps: list[Step], store: Store, jobs: int, logs: Path, changed: Path | None,
                 mode: str) -> None:
        self.plan = plan
        self.mode = mode
        self.store = store
        self.jobs = jobs
        self.logs = logs
        self.changed = changed
        self.waiting = sorted(steps, key=lambda step: not step.slow)
        self.rank = {step.name: number for number, step in enumerate(self.waiting)}
        self.asked: list[Asked] = []
        self.running: list[Running] = []
        self.results: list[Result] = []
        self.turns: dict[str, float] = {}
        self.told: dict[str, str] = {}
        self.broker = check_broker.discover(os.environ)
        self.delegated = bool(os.environ.get(DELEGATED_VARIABLE))

    def run(self) -> list[Result]:
        try:
            while self.waiting or self.asked or self.running:
                self._collect()
                self._begin()
                self._reap()
                time.sleep(POLL_SECONDS)
        finally:
            self._stop_all()
        return self.results

    def _tell(self, step: Step, for_what: str) -> None:
        if self.told.get(step.name) != for_what:
            print(f"Waiting: {step.name} waits for {for_what}.", flush=True)
            self.told[step.name] = for_what

    def _begin(self) -> None:
        for step in list(self.waiting):
            if len(self.running) + len(self.asked) >= self.jobs:
                return
            self.turns.setdefault(step.name, time.monotonic())
            lock = None
            if step.lock is not None:
                lock = self.store.take_lock(self.plan.root, step.lock)
                if lock is None:
                    self._tell(step, f"the lock {step.lock}")
                    continue
            if self.broker is not None:
                self.waiting.remove(step)
                hold = check_broker.ask(self.broker, step.cores, step.memory_gib, self.delegated, self.plan.root,
                                        f"{self.store.name}/{step.name}")
                self.asked.append(Asked(step, hold, lock))
                continue
            slots = self.store.take_cores(*step.cores)
            if slots is None:
                if lock is not None:
                    self.store.free_slot(lock)
                self._tell(step, f"{min(step.cores[0], self.store.core_count)} cores")
                return
            self.waiting.remove(step)
            self._launch(step, Claim(lock, slots, len(slots)))

    def _launch(self, step: Step, claim: Claim) -> None:
        try:
            self.running.append(_start(self.plan, step, self.logs / f"{step.name.replace('/', '-')}.log", claim,
                                       self.changed, time.monotonic() - self.turns[step.name]))
        except BaseException:
            _release(self.store, claim)
            raise

    def _collect(self) -> None:
        failures: list[check_broker.Failure] = []
        for asked in list(self.asked):
            outcome = asked.hold.outcome
            if outcome is None:
                if not asked.told:
                    print(f"Waiting: {asked.step.name} is waiting for the machine.", flush=True)
                    asked.told = True
            elif isinstance(outcome, check_broker.Failure):
                failures.append(outcome)
            else:
                self.asked.remove(asked)
                self._launch(asked.step, Claim(asked.lock, [], outcome.cores, outcome.env, asked.hold))
        if failures and self.broker is not None:
            print(failures[0].note(self.broker), flush=True)
            self.broker = None
            self._drop_asked()

    def _drop_asked(self) -> None:
        for asked in self.asked:
            asked.hold.release()
            if asked.lock is not None:
                self.store.free_slot(asked.lock)
            self.waiting.append(asked.step)
        self.asked.clear()
        self.waiting.sort(key=lambda step: self.rank[step.name])

    def _reap(self) -> None:
        for item in list(self.running):
            timed_out = time.monotonic() - item.started > item.step.timeout
            if item.process.poll() is None and not timed_out:
                continue
            ended = _finish(self.store, item, timed_out)
            self.running.remove(item)
            self.results.append(_settle(self.plan, self.store, self.mode, ended))

    def _stop_all(self) -> None:
        if not self.running and not self.asked:
            return
        handlers = {number: signal.signal(number, signal.SIG_IGN) for number in (signal.SIGINT, *STOP_SIGNALS)}
        try:
            for item in self.running:
                _finish(self.store, item, False)
            for asked in self.asked:
                asked.hold.release()
                if asked.lock is not None:
                    self.store.free_slot(asked.lock)
        finally:
            for number, handler in handlers.items():
                signal.signal(number, handler)


def busy_seconds(intervals: Iterable[tuple[float, float]]) -> float:
    total, reached = 0.0, float("-inf")
    for start, end in sorted(intervals):
        total += max(0.0, end - max(start, reached))
        reached = max(reached, end)
    return total


def run_steps(plan: Plan, steps: list[Step], store: Store, jobs: int, mode: str) -> list[Result]:
    logs = store.new_run()
    changed = None
    if plan.fast:
        changed = logs / CHANGED_FILE
        changed.write_text("".join(f"{path}\n" for path in plan.changed), encoding="utf-8", errors="surrogateescape")
    results = Schedule(plan, steps, store, jobs, logs, changed, mode).run()
    busy = busy_seconds((result.started, result.started + result.seconds) for result in results)
    store.record({"at": int(time.time()), "check": mode, "run_seconds": round(busy, 1),
                  "steps": [result.step.name for result in results]})
    return results


def _settle(plan: Plan, store: Store, mode: str, result: Result) -> Result:
    if result.status == PASSED and not result.step.always:
        edited = check_plan.edited_since(plan, result.step)
        if edited:
            result = dataclasses.replace(result, status=EDITED, edited=edited)
        else:
            store.prove(check_plan.key_of(plan, result.step, fast=plan.fast))
    elif result.status != PASSED:
        for fast in (False, True):
            store.forget(check_plan.key_of(plan, result.step, fast=fast))
    store.record({"at": int(time.time()), "step": result.step.name, "seconds": round(result.seconds, 1),
                  "status": result.status, "waited": round(result.waited, 1), "cores": result.cores, "mode": mode})
    print(f"{'ok' if result.status == PASSED else 'FAILED':<10} {result.step.name} "
          f"({result.seconds:.0f}s, waited {result.waited:.0f}s, {result.cores} cores)", flush=True)
    if result.step.name.startswith(check_plan.OWN_PREFIX):
        for note in _notes(result.log):
            print(f"           {note}", flush=True)
    return result


def _notes(log: Path) -> list[str]:
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [line for line in lines if line.startswith(NOTE)]


def _some(names: tuple[str, ...]) -> str:
    more = f" and {len(names) - SHOWN_FILES} more" if len(names) > SHOWN_FILES else ""
    return ", ".join(names[:SHOWN_FILES]) + more


def _report_failures(results: list[Result]) -> None:
    for result in results:
        if result.status == EDITED:
            print(f"\n== {result.step.name} passed, but these files changed while it ran, so the pass does not count: "
                  f"{_some(result.edited)}. If you edited them, run bkf check again; if the step writes them, have git "
                  "ignore them.")
            continue
        print(f"\n== {result.step.name}: {result.status}\n   command: {shown_command(result.step)}\n   whole log: {result.log}\n")
        print(tail_of(result.log, FAILURE_LINES))


def check(root: Path, declaration: Declaration, args: argparse.Namespace, landing_on: str | None = None) -> int:
    store = _open_store(root)
    plan = check_plan.build(root, declaration, landing_on, args.fast)
    chosen, notes, skipped = choose(plan, store, args)
    declares = any(not step.name.startswith(check_plan.OWN_PREFIX) for step in declaration.steps)
    if declares and plan.unclaimed and not (args.commit or args.steps):
        print(f"No step declares these changed files, so nothing counts as unchanged: {_some(plan.unclaimed)}. Add them to the inputs "
              "of the steps that read them, or to check.ignore in bkf.json when no step does.")
    for note in notes:
        print(note)
    if args.list:
        for step in chosen:
            print(f"would run  {step.name}: {shown_command(step)}")
        return EXIT_OK
    if landing_on and skipped:
        print(f"Nothing lands with a step it needs left out: {', '.join(skipped)}. Install what is missing.")
        return EXIT_RED
    if not chosen:
        print("Nothing to run.")
        return EXIT_OK
    started = time.monotonic()
    results = run_steps(plan, chosen, store, default_jobs(), mode_of(args))
    red = [result for result in results if result.status != PASSED]
    _report_failures(red)
    total = time.monotonic() - started
    if red:
        print(f"{len(red)} of {len(results)} steps failed in {total:.0f}s: {', '.join(result.step.name for result in red)}")
        return EXIT_RED
    print(f"{len(results)} steps passed in {total:.0f}s.")
    return EXIT_OK


def refresh_prepared(root: Path, args: argparse.Namespace) -> int | None:
    inputs, prepare = unit_checkout.inputs_and_prepare(root)
    if not inputs:
        return None
    why = prepare_record.reason(root, inputs)
    if why is None:
        return None
    if args.list:
        print(f"would run worktree.prepare first: {why}")
        return None
    print(f"worktree.prepare runs again before the checks: {why}", flush=True)
    folder = prepare_record.folder_of(root)
    red = unit_checkout.run_prepare(root, folder, prepare, inputs, session_prepare.prepare_timeout())
    if red:
        print(f"bkf check: worktree.prepare failed, so no check ran (see {folder}/prepare/gate.md): fix the cause, "
              "then run bkf prepare or bkf check again", file=sys.stderr)
        return EXIT_REFUSED
    print("worktree.prepare passed.")
    return None


def _median(entries: list[dict[str, Any]], key: str, unit: str) -> str:
    values = [entry[key] for entry in entries if key in entry]
    return f"{statistics.median(values):.0f}{unit}" if values else "-"


def show_times(store: Store, declaration: Declaration) -> int:
    by_step: dict[str, list[dict[str, Any]]] = {}
    by_mode: dict[str, list[dict[str, Any]]] = {}
    for entry in store.past():
        if "check" in entry:
            by_mode.setdefault(entry["check"], []).append(entry)
        else:
            by_step.setdefault(entry["step"], []).append(entry)
    if not by_step:
        print("No step has run here yet.")
        return EXIT_OK
    width = max(len(name) for name in by_step)
    print(f"{'step'.ljust(width)}  runs  median  slowest   total  waited  cores")
    for name, entries in sorted(by_step.items(), key=lambda item: -sum(entry["seconds"] for entry in item[1])):
        seconds = [entry["seconds"] for entry in entries]
        print(f"{name.ljust(width)}  {len(seconds):4}  {statistics.median(seconds):5.0f}s  {max(seconds):6.0f}s  "
              f"{sum(seconds) / 60:4.0f} min  {_median(entries, 'waited', 's'):>6}  {_median(entries, 'cores', ''):>5}")
    if declaration.budgets is not None:
        _show_budgets(declaration.budgets, declaration.steps, by_mode, by_step)
    return EXIT_OK


def _show_budgets(budgets: Budgets, steps: tuple[Step, ...], by_mode: dict[str, list[dict[str, Any]]],
                  by_step: dict[str, list[dict[str, Any]]]) -> None:
    print(f"\nRun time of the last {CHECKS_MEASURED} checks of each mode, waits left out:\ncheck   runs  median  budget")
    for mode in MODES:
        entries = by_mode.get(mode, [])[-CHECKS_MEASURED:]
        budget = getattr(budgets, mode, None)
        beside = "" if budget is None else f"  {budget:5g}s"
        print(f"{mode:<6}  {len(entries):4}  {_median(entries, 'run_seconds', 's'):>6}{beside}")
    for step in steps:
        if step.ci:
            continue
        level, lower = ("full", "ci") if step.slow else ("fast", "slow, ci")
        judged = [entry["seconds"] for entry in by_step.get(step.name, []) if entry.get("mode") == level]
        if not judged:
            continue
        budget = getattr(budgets, level)
        median = statistics.median(judged)
        if median > budget:
            print(f"Over budget: {step.name} takes {median:g}s at the median of its {level} runs, above "
                  f"budgets.{level} ({budget:g}s): split it, make it faster, or move it down a level ({lower}).")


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
        return Store(repo, {"BKF_STATE_DIR": tempfile.mkdtemp(prefix="bkf-check.")}, shared=False)
    return store


def main(argv: list[str] | None = None, directory: str | Path | None = None, landing_on: str | None = None) -> int:
    args = build_parser().parse_args(argv)
    refusal = unit_sandbox_refusal(
        "bkf check", "blocks what checks need, and a gate run here leaves no receipt", ".plan-porteiro/ponte gate")
    if refusal:
        print(refusal, file=sys.stderr)
        return EXIT_REFUSED
    if args.steps and (args.fast or args.commit or args.all):
        print("bkf check: name steps, or pass --fast, --commit or --all, not both", file=sys.stderr)
        return EXIT_REFUSED
    if args.again and not args.steps:
        print("bkf check: --again runs named steps once more, so name the steps, or pass --all for every step", file=sys.stderr)
        return EXIT_REFUSED
    if args.fast and (args.commit or args.all):
        print("bkf check: --fast runs some steps with less work, so it cannot be combined with --commit or --all", file=sys.stderr)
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
        declaration = check_plan.declared(root) or Declaration(())
        declaration = dataclasses.replace(declaration, steps=(*declaration.steps, *own_steps(args.all, landing_on, args.commit)))
        unknown = [name for name in args.steps if name not in {step.name for step in declaration.steps}]
        if unknown:
            print(f"bkf check: no step named {', '.join(unknown)}; the steps are "
                  f"{', '.join(step.name for step in declaration.steps)}", file=sys.stderr)
            return EXIT_REFUSED
        if args.times:
            return show_times(Store(bkf_store.repo_identity(root)), declaration)
        refused = refresh_prepared(root, args)
        if refused is not None:
            return refused
        return check(root, declaration, args, landing_on)
    except (CheckError, RunError, merge_git.GitError, session_prepare.PrepareError) as error:
        print(f"bkf check: {error}", file=sys.stderr)
        return EXIT_REFUSED
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
