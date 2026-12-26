from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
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
from typing import Any, Iterable, Iterator

import bkf_ci
import bkf_prod
import bkf_security
import bkf_store
import check_broker
import check_plan
import check_trust
import merge_git
import prepare_record
import session_prepare
import unit_checkout
from check_plan import Budgets, CheckError, Declaration, Plan, Step
from check_store import KEPT_HISTORY, HeldLock, Store
from check_trust import EDITED, PASSED, TIMED_OUT, Verdict
from failed_files import failed_files
from unit_errors import RunError
from unit_gate import DELEGATED_VARIABLE, stop_group, tail_of, unit_sandbox_refusal

EXIT_OK = 0
EXIT_RED = 1
EXIT_REFUSED = 2
POLL_SECONDS = 0.05
MOST_WAITING_THERE = 4
ANSWER_SECONDS = 5
HEAD_START_SECONDS = 5
ASK_THERE_AGAIN_SECONDS = 120
NEVER = float("inf")
SHOWN_FILES = 5
FAILURE_LINES = 60
MOST_JOBS = 6
SECURITY_TIMEOUT = 1200
NOTE = "Note: "
STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP)
CHANGED_VARIABLE = "BKF_CHANGED"
CORES_VARIABLE = "BKF_CORES"
LOCK_PLACE_VARIABLE = "BKF_LOCK_PLACE"
LOCK_VARIABLE = "BKF_LOCK"
LOCK_PLACES_VARIABLE = "BKF_LOCK_PLACES"
STARTED_VARIABLE = "BKF_STARTED"
RUN_VARIABLES = (CHANGED_VARIABLE, LOCK_PLACE_VARIABLE, LOCK_VARIABLE, LOCK_PLACES_VARIABLE, STARTED_VARIABLE)
PREPARE_VARIABLE = "BKF_PREPARE"
START_OR_EXIT_CODE = ("bash", "-c", 'exec -- "$@"', "bash")
CHANGED_FILE = "changed.txt"
MODES = ("fast", "full", "all", "steps", "commit")
CHECKS_MEASURED = 50


@dataclasses.dataclass
class Running:
    process: subprocess.Popen[bytes]
    log: Path
    launched: float
    load: float
    sign: Path | None = None
    started: float | None = None
    only: tuple[str, ...] = ()


@dataclasses.dataclass
class Claim:
    asked: float
    lock: HeldLock = HeldLock()
    hold: check_broker.Hold | None = None
    slots: list[int] = dataclasses.field(default_factory=list)
    cores: int = 1
    env: dict[str, str] = dataclasses.field(default_factory=dict)
    elsewhere: check_broker.Elsewhere | None = None
    run: Running | None = None

    def accept(self, grant: check_broker.Grant) -> None:
        self.cores, self.env, self.elsewhere = grant.cores, grant.env, grant.elsewhere


@dataclasses.dataclass
class Turn:
    number: int
    step: Step
    asks_there_at: float
    refused: bool = False
    came: float | None = None
    here: Claim | None = None
    here_for_files: Claim | None = None
    there: Claim | None = None
    tried: Result | None = None
    failed_there: tuple[str, ...] = ()
    files_passed: bool = False
    told: str = ""

    def may_go(self, now: float) -> bool:
        return now >= self.asks_there_at

    def running_here(self) -> Claim | None:
        return next((claim for claim in (self.here, self.here_for_files) if claim is not None and claim.run is not None), None)

    def cores_for_files(self) -> tuple[int, int] | None:
        least, most = self.step.cores
        return (1, min(most, len(self.failed_there))) if self.failed_there and least > 1 else None

    def may_wait_there(self) -> bool:
        return self.there is not None and (self.there.run is None or self.there.run.started is None)

    def needs_a_place_here(self, now: float) -> bool:
        if self.here is not None:
            return False
        if self.there is None:
            return True
        run = self.there.run
        if run is not None and run.started is not None:
            return False
        return self.refused or run is not None and now - run.launched >= HEAD_START_SECONDS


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
    machine: str | None = None
    load: float | None = None
    only: tuple[str, ...] = ()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bkf check",
        description="Run the checks this work needs: the steps of bkf.json whose inputs changed and that have not "
                    "already passed on the same content, and the security checks every repository gets. Run it without options when the work is finished.",
        epilog="While you write a test, use bkf test FILE...; before a land run nothing, because bkf merge verify runs "
               "this. A step declared ci runs only with --all or when named. If the check says the preparation of the "
               "folder failed, fix the cause and run bkf prepare or this check again before you rely on the result.",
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
        Step(check_plan.OWN_PREFIX + "ci", shlex.join([sys.executable, str(Path(bkf_ci.__file__).resolve()), "check"]),
             (check_plan.WHOLE_REPOSITORY,)),
        Step(check_plan.OWN_PREFIX + "prod", shlex.join([sys.executable, str(Path(bkf_prod.__file__).resolve()), "audit"]),
             (check_plan.WHOLE_REPOSITORY,), always=True),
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


def _give_up(store: Store, claim: Claim) -> None:
    if claim.run is not None:
        stop_group(claim.run.process, claim.run.process.pid)
    store.free_slots(claim.slots)
    store.free_slots(claim.lock.handles)
    if claim.hold is not None:
        claim.hold.release()


def shown_command(step: Step) -> str:
    return step.run if step.dir == check_plan.WHOLE_REPOSITORY else f"cd {shlex.quote(step.dir)} && {step.run}"


def _no_file(step: Step, tests: check_plan.Tests) -> str:
    globs = next(kind.files for kind in tests.kinds if kind.name == step.kind)
    return (f"{check_plan.DECLARATION_NAME}: check.steps.{step.name}: no tracked file belongs to the kind {step.kind} "
            f"({', '.join(globs)}): fix its globs or those of an earlier kind that takes its files, or remove the step")


def _argv(plan: Plan, step: Step, only: tuple[str, ...]) -> tuple[list[str], Path]:
    files = only or plan.files.get(step.name)
    if files is None:
        return ["bash", "-c", step.run], plan.root / step.dir
    if not files:
        return ["bash", "-c", 'printf "%s\\n" "$1"; exit 1', "bash", _no_file(step, plan.declaration.tests)], plan.root
    command = check_plan.kind_command(step.run, [posixpath.relpath(path, step.dir) for path in files])
    return ["bash", "-c", command], plan.root / step.dir


def _start(plan: Plan, turn: Turn, logs: Path, claim: Claim, changed: Path | None,
           only: tuple[str, ...] = ()) -> Running:
    step = turn.step
    environ = {name: value for name, value in os.environ.items() if name not in RUN_VARIABLES}
    if changed is not None and step.changed:
        environ[CHANGED_VARIABLE] = str(changed)
    environ.update(claim.env)
    environ[CORES_VARIABLE] = str(claim.cores)
    if claim.lock.place is not None:
        environ[LOCK_PLACE_VARIABLE] = str(claim.lock.place)
    argv, folder = _argv(plan, step, only)
    log_name = f"{step.name}-failed-files" if only else step.name
    sign = None
    if claim.elsewhere is not None:
        log_name = f"{step.name}-{claim.elsewhere.machine}"
        sign = logs / f"{turn.number}.started"
        inputs, prepare = unit_checkout.inputs_and_prepare(plan.root)
        environ[PREPARE_VARIABLE] = json.dumps({"commands": prepare, "inputs": inputs})
        environ[STARTED_VARIABLE] = str(sign)
        if step.lock is not None:
            environ[LOCK_VARIABLE] = step.lock
        if step.lock_places is not None:
            environ[LOCK_PLACES_VARIABLE] = str(step.lock_places)
        argv = [*START_OR_EXIT_CODE, *claim.elsewhere.run, *argv]
    log = logs / f"{log_name.replace('/', '-')}.log"
    load = os.getloadavg()[0]
    with open(log, "wb") as output:
        process = subprocess.Popen(
            argv, cwd=folder, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
            start_new_session=True, env=environ,
        )
    launched = time.monotonic()
    return Running(process, log, launched, load, sign, launched if sign is None else None, only)


def _finish(store: Store, turn: Turn, claim: Claim, timed_out: bool) -> Result:
    run, claim.run = claim.run, None
    assert run is not None and run.started is not None and turn.came is not None
    stop_group(run.process, run.process.pid)
    passed = run.process.returncode == 0 and not timed_out
    status = PASSED if passed else TIMED_OUT if timed_out else f"exit {run.process.returncode}"
    result = Result(turn.step, status, time.monotonic() - run.started, run.log, run.started,
                    waited=run.started - turn.came, cores=claim.cores, only=run.only)
    if claim.elsewhere is not None:
        return dataclasses.replace(result, machine=claim.elsewhere.machine)
    return dataclasses.replace(result, load=round(max(run.load, os.getloadavg()[0]) / store.core_count, 2))


@contextlib.contextmanager
def _stop_signals_held() -> Iterator[list[int]]:
    came: list[int] = []
    heeded = [number for number in (signal.SIGINT, *STOP_SIGNALS) if signal.getsignal(number) is not signal.SIG_IGN]
    previous = {number: signal.signal(number, lambda signum, frame: came.append(signum)) for number in heeded}
    try:
        yield came
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
    if came:
        signal.raise_signal(came[0])


class Schedule:
    def __init__(self, plan: Plan, steps: list[Step], store: Store, jobs: int, logs: Path, changed: Path | None,
                 mode: str) -> None:
        self.plan = plan
        self.mode = mode
        self.store = store
        self.jobs = jobs
        self.logs = logs
        self.changed = changed
        self.turns = [Turn(number, step, NEVER if self._must_stay_here(step) else 0.0)
                      for number, step in enumerate(sorted(steps, key=lambda step: (not step.always, not step.slow)))]
        self.results: list[Result] = []
        self.broker = check_broker.discover(os.environ)
        self.broker_knows_there: bool | None = None
        self.delegated = bool(os.environ.get(DELEGATED_VARIABLE))

    def run(self) -> list[Result]:
        with _stop_signals_held() as came:
            try:
                while self.turns and not came:
                    for turn in list(self.turns):
                        self._follow_there(turn)
                        self._follow_here(turn)
                    self._ask_there()
                    self._ask_here()
                    time.sleep(POLL_SECONDS)
            finally:
                for turn in self.turns:
                    self._leave_there(turn)
                    self._leave_here(turn)
        return self.results

    def _must_stay_here(self, step: Step) -> bool:
        reads_this_machine = step.always or (self.plan.fast and step.changed)
        return reads_this_machine or os.environ.get(check_broker.PLACE_VARIABLE) == check_broker.HERE

    def _tell(self, turn: Turn, waits: str) -> None:
        if turn.told != waits:
            print(f"Waiting: {turn.step.name} {waits}.", flush=True)
            turn.told = waits

    def _leave_here(self, turn: Turn) -> None:
        self._leave_here_for_files(turn)
        claim, turn.here = turn.here, None
        if claim is not None:
            _give_up(self.store, claim)

    def _leave_here_for_files(self, turn: Turn) -> None:
        claim, turn.here_for_files = turn.here_for_files, None
        if claim is not None:
            _give_up(self.store, claim)

    def _leave_there(self, turn: Turn) -> None:
        claim, turn.there = turn.there, None
        if claim is not None:
            _give_up(self.store, claim)

    def _follow_there(self, turn: Turn) -> None:
        claim = turn.there
        if claim is None:
            return
        run = claim.run
        if run is None:
            self._hear_there(turn, claim)
            return
        code = run.process.poll()
        if run.started is None:
            assert run.sign is not None and claim.elsewhere is not None
            if run.sign.exists():
                run.started = time.monotonic()
            elif code == 0:
                run.started = run.launched
            elif code is None:
                return
            else:
                if not turn.refused:
                    print(_there_note(turn.step, f"did not start on {claim.elsewhere.machine} (exit {code}), so it goes on here",
                                      run.log), flush=True)
                self._refused_there(turn)
                return
            self._leave_here(turn)
        ended = self._ended(turn, claim)
        if ended is None:
            return
        self._leave_there(turn)
        if ended.status == PASSED:
            self._settle(turn, ended)
            return
        assert ended.machine is not None
        verdict = check_trust.judge(self.store.past(), turn.step.name, ended.machine, ended.status)
        if verdict is Verdict.TRUSTED:
            self._settle(turn, ended)
            return
        turn.tried = ended
        turn.failed_there = _to_run_first(self.plan, ended)
        what = f"the files that failed there run here first: {', '.join(turn.failed_there)}" if turn.failed_there else "it runs here"
        checked = " and is the one in ten trusted reds still checked" if verdict is Verdict.STILL_CHECKED else ""
        print(_there_note(turn.step, f"did not pass on {ended.machine} ({ended.status}){checked}, so {what}", ended.log),
              flush=True)

    def _hear_there(self, turn: Turn, claim: Claim) -> None:
        assert claim.hold is not None
        answer = claim.hold.outcome
        if answer is None and time.monotonic() - claim.asked < ANSWER_SECONDS:
            return
        takes_it = isinstance(answer, check_broker.Grant) and answer.elsewhere is not None
        if self.broker_knows_there is None:
            self.broker_knows_there = takes_it or isinstance(answer, check_broker.Nowhere)
        if takes_it:
            assert isinstance(answer, check_broker.Grant)
            self._send(turn, claim, answer)
        elif self.broker_knows_there:
            self._refused_there(turn)
        else:
            self._leave_there(turn)

    def _refused_there(self, turn: Turn) -> None:
        self._leave_there(turn)
        turn.refused = True
        turn.asks_there_at = time.monotonic() + ASK_THERE_AGAIN_SECONDS

    def _send(self, turn: Turn, claim: Claim, grant: check_broker.Grant) -> None:
        turn.asks_there_at = NEVER
        claim.accept(grant)
        claim.run = _start(self.plan, turn, self.logs, claim, self.changed)

    def _follow_here(self, turn: Turn) -> None:
        claim = turn.here
        if claim is None:
            return
        running = turn.running_here()
        if running is not None:
            ended = self._ended(turn, running)
            if ended is None:
                return
            if not ended.only or ended.status != PASSED:
                self._leave_here(turn)
                self._settle(turn, ended)
                return
            turn.files_passed = True
            print(f"{NOTE}{turn.step.name}: the files that failed there pass here, so the whole step runs here.", flush=True)
            if running is claim:
                self._start_here(turn, claim)
                return
            self._leave_here_for_files(turn)
        assert claim.hold is not None
        outcome = claim.hold.outcome
        for_files = turn.here_for_files
        if outcome is None and for_files is not None:
            assert for_files.hold is not None
            answer = for_files.hold.outcome
            if isinstance(answer, check_broker.Grant):
                for_files.accept(answer)
                for_files.run = _start(self.plan, turn, self.logs, for_files, self.changed, turn.failed_there)
                return
            outcome = answer
        if outcome is None:
            self._tell(turn, "is waiting for the machine")
        elif isinstance(outcome, check_broker.Failure):
            self._go_on_without_the_broker(outcome)
        elif isinstance(outcome, check_broker.Grant) and outcome.elsewhere is not None:
            turn.here, turn.there = None, claim
            lock, claim.lock = claim.lock, HeldLock()
            self.store.free_slots(lock.handles)
            self._send(turn, claim, outcome)
        elif isinstance(outcome, check_broker.Grant):
            claim.accept(outcome)
            self._start_here(turn, claim)

    def _start_here(self, turn: Turn, claim: Claim) -> None:
        self._leave_there(turn)
        self._leave_here_for_files(turn)
        files = () if turn.files_passed else turn.failed_there
        claim.run = _start(self.plan, turn, self.logs, claim, self.changed, files)

    def _go_on_without_the_broker(self, failure: check_broker.Failure) -> None:
        if self.broker is not None:
            print(failure.note(self.broker), flush=True)
        self.broker = None
        for turn in self.turns:
            if turn.running_here() is None:
                self._leave_here(turn)
            if turn.there is not None and turn.there.run is None:
                self._leave_there(turn)

    def _ended(self, turn: Turn, claim: Claim) -> Result | None:
        run = claim.run
        assert run is not None and run.started is not None
        timed_out = time.monotonic() - run.started > turn.step.timeout
        if run.process.poll() is None and not timed_out:
            return None
        return _finish(self.store, turn, claim, timed_out)

    def _settle(self, turn: Turn, ended: Result) -> None:
        self.turns.remove(turn)
        self.results.append(_settle(self.plan, self.store, self.mode, ended, turn.tried, turn.failed_there))

    def _request(self, turn: Turn, place: str | None, cores: tuple[int, int]) -> check_broker.Hold:
        assert self.broker is not None
        step = turn.step
        return check_broker.ask(self.broker, cores, step.memory_gib, self.delegated, self.plan.root, self.plan.tree,
                                place, f"{self.store.name}/{step.name}")

    def _come(self, turn: Turn) -> float:
        now = time.monotonic()
        if turn.came is None:
            turn.came = now
        return now

    def _ask_there(self) -> None:
        if self.broker is None or self.broker_knows_there is False:
            return
        for turn in sorted(self.turns, key=lambda turn: turn.refused):
            if not turn.may_go(time.monotonic()) or turn.there is not None or turn.running_here() is not None:
                continue
            if sum(other.may_wait_there() for other in self.turns) >= MOST_WAITING_THERE:
                return
            turn.there = Claim(self._come(turn))
            turn.there.hold = self._request(turn, check_broker.THERE, turn.step.cores)

    def _ask_here(self) -> None:
        for turn in self.turns:
            if not turn.needs_a_place_here(time.monotonic()):
                continue
            if self.broker is not None and turn.may_go(time.monotonic()) and self.broker_knows_there is None:
                continue
            if sum(other.here is not None for other in self.turns) >= self.jobs:
                return
            now = self._come(turn)
            lock: HeldLock | None = HeldLock()
            if turn.step.lock is not None:
                lock = self.store.take_lock(self.plan.root, turn.step.lock, turn.step.lock_places)
                if lock is None:
                    self._tell(turn, f"waits for the lock {turn.step.lock}")
                    continue
            claim = turn.here = Claim(now, lock)
            if self.broker is not None:
                as_an_older_broker_expects = turn.may_go(now) and self.broker_knows_there is False
                place = None if as_an_older_broker_expects else check_broker.HERE
                claim.hold = self._request(turn, place, turn.step.cores)
                if (cores := turn.cores_for_files()) is not None:
                    turn.here_for_files = Claim(now, HeldLock(place=lock.place), self._request(turn, place, cores))
                continue
            slots = self.store.take_cores(*turn.step.cores)
            if slots is None:
                self._leave_here(turn)
                self._tell(turn, f"waits for {min(turn.step.cores[0], self.store.core_count)} cores")
                return
            claim.slots, claim.cores = slots, len(slots)
            self._start_here(turn, claim)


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


def _to_run_first(plan: Plan, there: Result) -> tuple[str, ...]:
    files = plan.files.get(there.step.name, ())
    tests = plan.declaration.tests
    if tests is None or not files or check_trust.is_crash(there.status):
        return ()
    failed = failed_files(_log_lines(there.log), files, there.step.dir)
    is_the_whole_step = len(failed) == len(files)
    return () if is_the_whole_step or len(failed) > tests.max_files else failed


def _there_note(step: Step, what: str, log: Path) -> str:
    last = next((line.strip() for line in reversed(_log_lines(log)) if line.strip()), "")
    said = f" Its last line: {last}" if last else ""
    return f"{NOTE}{step.name} {what}.{said}\n      whole log: {log}"


def _settle(plan: Plan, store: Store, mode: str, result: Result, tried: Result | None,
            failed_there: tuple[str, ...]) -> Result:
    if result.status == PASSED and not result.step.always:
        read_the_tree = result.machine is not None
        edited = () if read_the_tree else check_plan.edited_since(plan, result.step)
        if edited:
            result = dataclasses.replace(result, status=EDITED, edited=edited)
        else:
            store.prove(check_plan.key_of(plan, result.step, fast=plan.fast))
    elif result.status != PASSED:
        for fast in (False, True):
            store.forget(check_plan.key_of(plan, result.step, fast=fast))
    entry = {"at": int(time.time()), "step": result.step.name, "seconds": round(result.seconds, 1),
             "status": result.status, "waited": round(result.waited, 1), "cores": result.cores, "mode": mode}
    content = check_plan.key_of(plan, result.step)
    did_the_whole_work = not result.only and not (plan.fast and result.step.changed)
    if did_the_whole_work and (result.machine is None or result.status == PASSED):
        doubted = check_trust.doubted_red(store.past(), result.step.name, content, result.status)
        if doubted is not None:
            entry["red_there"], entry["content"] = doubted, content
    where = ""
    if result.load is not None:
        entry["load"] = result.load
    if result.machine is not None:
        entry["machine"] = result.machine
        where = f", on {result.machine}"
        if result.status != PASSED:
            entry["content"] = content
    if tried is not None:
        entry["tried"] = {"machine": tried.machine, "status": tried.status, "seconds": round(tried.seconds, 1)}
        if failed_there:
            entry["tried"]["files"] = list(failed_there)
    if result.only:
        entry["whole"] = False
        where = ", only the files that failed there"
    store.record(entry)
    print(f"{'ok' if result.status == PASSED else 'FAILED':<10} {result.step.name} "
          f"({result.seconds:.0f}s, waited {result.waited:.0f}s, {result.cores} cores{where})", flush=True)
    if result.step.name.startswith(check_plan.OWN_PREFIX):
        for note in _notes(result.log):
            print(f"           {note}", flush=True)
    return result


def _log_lines(log: Path) -> list[str]:
    try:
        return log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def _notes(log: Path) -> list[str]:
    return [line for line in _log_lines(log) if line.startswith(NOTE)]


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
        only = f"   only these files ran here: {', '.join(result.only)}\n" if result.only else ""
        trusted = "" if result.machine is None else (
            f"   This red came from {result.machine} and was not repeated here, because its last reds there were right. "
            f"When in doubt, run it here: {check_broker.PLACE_VARIABLE}={check_broker.HERE} bkf check "
            f"{shlex.quote(result.step.name)} --again\n")
        print(f"\n== {result.step.name}: {result.status}\n   command: {shown_command(result.step)}\n{only}{trusted}"
              f"   whole log: {result.log}\n")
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
    for entry in store.past()[-KEPT_HISTORY:]:
        if "check" in entry:
            by_mode.setdefault(entry["check"], []).append(entry)
        elif entry.get("whole", True):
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
        print(f"{refusal} Single steps are `.plan-porteiro/ponte bkf check STEP...`.", file=sys.stderr)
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
