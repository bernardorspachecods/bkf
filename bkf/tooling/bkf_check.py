from __future__ import annotations

import argparse
import contextlib
import dataclasses
import hashlib
import json
import os
import platform
import posixpath
import shlex
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

import bkf_ci
import bkf_store
import check_broker
import check_plan
import gate_lock
import merge_git
import merge_passes
import prepare_record
import session_prepare
import unit_checkout
from check_plan import Budgets, CheckError, Declaration, Plan, Rung, Step
from check_store import INTERMITTENT_DAYS, KEPT_HISTORY, PASSED, HeldLock, Intermittent, Start, Store
from unit_errors import RunError
from unit_gate import DELEGATED_VARIABLE, stop_group, tail_of, unit_sandbox_refusal

EXIT_OK = 0
EXIT_RED = 1
EXIT_REFUSED = 2
TIMED_OUT = "timed out"
EDITED = "files changed while it ran"
EXIT_PREFIX = "exit "
NOT_RUN_CODE = 125
NOT_RUN = f"{EXIT_PREFIX}{NOT_RUN_CODE}"
NO_SUCH_COMMAND = f"{EXIT_PREFIX}127"
CAUSED_OUTSIDE = (NOT_RUN, NO_SUCH_COMMAND)
POLL_SECONDS = 0.05
MOST_WAITING_THERE = 4
ANSWER_SECONDS = 5
HEAD_START_SECONDS = 20
ASK_THERE_AGAIN_SECONDS = 120
NEVER = float("inf")
SHOWN_FILES = 5
FAILURE_LINES = 60
MOST_JOBS = 6
NOTE = "Note: "
STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP)
CHANGED_VARIABLE = "BKF_CHANGED"
CORES_VARIABLE = "BKF_CORES"
LOCK_PLACE_VARIABLE = "BKF_LOCK_PLACE"
LOCK_VARIABLE = "BKF_LOCK"
LOCK_PLACES_VARIABLE = "BKF_LOCK_PLACES"
STARTED_VARIABLE = "BKF_STARTED"
RUN_VARIABLES = (CHANGED_VARIABLE, LOCK_PLACE_VARIABLE, LOCK_VARIABLE, LOCK_PLACES_VARIABLE, STARTED_VARIABLE,
                 check_broker.QUICK_VARIABLE)
PREPARE_VARIABLE = "BKF_PREPARE"
START_OR_EXIT_CODE = ("bash", "-c", 'exec -- "$@"', "bash")
MODES = ("fast", "full", "ci", "release", "all", "steps", "commit")
TOP_RUNGS = {"commit": Rung.COMMIT, "fast": Rung.PIECE, "full": Rung.MERGE, "ci": Rung.MAIN, "all": Rung.MAIN,
             "release": Rung.RELEASE}
LEFT_OUT = {Rung.MERGE: "slow, bkf check runs it", Rung.MAIN: "CI runs it",
            Rung.RELEASE: "bkf check --release runs it"}
LEFT_TO_THE_MERGE = "slow, bkf merge runs it"
CHECKS_MEASURED = 50
FLOW_MODES = ("fast", "full")
QUICK_PASSES_READ = 20
QUICK_LEAST_PASSES = 3
QUICK_SECONDS = 20
TEST_MODE = "test"
TEST_STEP_SECONDS = 15


@dataclasses.dataclass
class Running:
    process: subprocess.Popen[bytes]
    log: Path
    launched: float
    load: float
    sign: Path | None = None
    started: float | None = None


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
    quick: bool = False
    refused: bool = False
    came: float | None = None
    here: Claim | None = None
    there: Claim | None = None
    told: str = ""

    def may_go(self, now: float) -> bool:
        return now >= self.asks_there_at

    def runs_here(self) -> bool:
        return self.here is not None and self.here.run is not None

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
    remembered: float | None = None


def asked_words(value: str) -> str:
    words = " ".join(value.split())
    if not words:
        raise argparse.ArgumentTypeError("write the user's own words asking for this run")
    return words


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bkf check",
        description="Run the steps of bkf.json whose inputs changed and that have not already passed on the same "
                    "content.",
        epilog="When a piece is done, run bkf check --fast.",
    )
    parser.add_argument("steps", nargs="*", metavar="STEP",
                        help="run only these steps, or STEP:FLOW for one flow of the step's covers")
    parser.add_argument("--again", action="store_true",
                        help="run the named steps also when they already passed or are unchanged")
    parser.add_argument("--fast", action="store_true", help="only up to the piece rung: leave the slow steps out")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--commit", action="store_true", help="only the steps of the commit rung (the pre-commit hook runs it)")
    mode.add_argument("--ci", action="store_true",
                      help="every step that has not already passed on the same content, here or at a bkf merge that was "
                           "pushed; a step of the main rung only counts what passed here (CI of a push)")
    mode.add_argument("--release", action="store_true",
                      help="like --ci, and the steps of the release rung too")
    mode.add_argument("--all", action="store_true",
                      help="every step up to the main rung, whatever changed or already passed")
    parser.add_argument("--asked", metavar="WORDS", type=asked_words,
                        help="the user's own words asking for this run, kept in the history")
    parser.add_argument("--list", action="store_true", help="say what would run and why, and run nothing")
    parser.add_argument("--times", action="store_true", help="show how long steps and checks have taken in this repository, against its budgets")
    return parser


def own_steps() -> tuple[Step, ...]:
    return (
        Step(check_plan.OWN_PREFIX + "ci", shlex.join([sys.executable, str(Path(bkf_ci.__file__).resolve()), "check"]),
             (check_plan.WHOLE_REPOSITORY,)),
    )


def _declared(root: Path) -> Declaration:
    declaration = check_plan.declared(root) or Declaration(())
    return dataclasses.replace(declaration, steps=(*declaration.steps, *own_steps()))


def without_a_pass(root: Path, rung: Rung) -> list[str]:
    declaration = _declared(root)
    steps = [step for step in declaration.steps if step.rung == rung]
    if not steps:
        return []
    plan = check_plan.build(root, declaration)
    store = Store(bkf_store.repo_identity(root))
    return [step.name for step in steps if store.proof_age(check_plan.key_of(plan, step)) is None]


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
    return next((mode for mode in ("fast", "ci", "release", "all", "commit") if getattr(args, mode)), "full")


def is_crash(status: str) -> bool:
    if not status.startswith(EXIT_PREFIX):
        return status == TIMED_OUT
    return not 0 <= int(status.removeprefix(EXIT_PREFIX)) <= NOT_RUN_CODE


def _named_flows(declaration: Declaration, names: list[str]) -> dict[str, list[str]]:
    flows: dict[str, list[str]] = {}
    for name in dict.fromkeys(names):
        found = check_plan.step_and_flow(declaration, name)
        if found is not None and found[1] is not None:
            flows.setdefault(found[0].name, []).append(found[1])
    return flows


def _unknown_names(declaration: Declaration, names: list[str]) -> str | None:
    found = {name: check_plan.step_and_flow(declaration, name) for name in names}
    unknown = [name for name, named in found.items() if named is None]
    if unknown:
        return (f"no step named {', '.join(unknown)}; the steps are "
                f"{', '.join(step.name for step in declaration.steps)}")
    for step, flow in filter(None, found.values()):
        if flow is not None and flow not in dict(step.covers):
            return (f"the step {step.name} has no flow {flow} in its covers; its flows are "
                    f"{', '.join(name for name, _ in step.covers) or 'none'}")
    return None


def choose(plan: Plan, store: Store, args: argparse.Namespace,
           merged: Mapping[str, merge_passes.Record]) -> tuple[list[Step], list[str], list[str], list[Result]]:
    skipped: list[str] = []
    red: list[Result] = []
    chosen: list[Step] = []
    notes: list[str] = []
    top = TOP_RUNGS.get(mode_of(args))
    named_flows = _named_flows(plan.declaration, args.steps)
    by_content = args.ci or args.release

    def result_is_of(name: str, status: str) -> None:
        if not args.list:
            store.keep_last(plan.root, name, status)

    def result_is(step: Step, status: str) -> None:
        result_is_of(step.name, status)

    def flows_of(step: Step, names: Iterable[str]) -> None:
        group: list[str] = []
        for name in names:
            label = check_plan.flow_name(step, name)
            age = None if args.again else store.proof_age(plan.flows[step.name][name].key)
            known = None if args.again else store.red(check_plan.flow_red_key(plan, step, name))
            if age is not None:
                notes.append(f"passed     {label}: on this content, {ago(age)}")
                result_is_of(label, PASSED)
            elif known is not None:
                notes.append(f"FAILED     {label}: on {known.machine} with this content ({known.status}), "
                             f"{ago(known.age)}, so it does not run again")
                red.append(Result(flows_step(step, (name,)), known.status, 0, known.log, 0, machine=known.machine,
                                  remembered=known.age))
                result_is_of(label, known.status)
            elif check_plan.missing_program(step):
                notes.append(f"SKIPPED    {label}: {step.requires} is not installed")
                skipped.append(label)
            else:
                group.append(name)
        if group:
            chosen.append(flows_step(step, tuple(group)))

    def flows_step(step: Step, flows: tuple[str, ...]) -> Step:
        command = check_plan.flow_command(plan.declaration.tests, step, flows)
        return dataclasses.replace(step, run=command, flows=flows, changed=False)

    for step in plan.declaration.steps:
        if args.steps and step.name not in args.steps:
            flows_of(step, named_flows.get(step.name, ()))
            continue
        if args.commit and not check_plan.runs_at(step, top):
            continue
        forced = args.all or args.again
        age = None if forced else store.proof_age(check_plan.key_of(plan, step))
        if age is None and plan.fast and not forced:
            age = store.proof_age(check_plan.key_of(plan, step, fast=True))
        known = None if forced else store.red(check_plan.key_of(plan, step))
        if not (forced or by_content) and step.name in plan.unchanged:
            notes.append(f"unchanged  {step.name}: same as {plan.unchanged[step.name]}")
        elif age is not None:
            notes.append(f"passed     {step.name}: on this content, {ago(age)}")
            result_is(step, PASSED)
        elif known is not None:
            notes.append(f"FAILED     {step.name}: on {known.machine} with this content ({known.status}), {ago(known.age)}, "
                         "so it does not run again")
            red.append(Result(step, known.status, 0, known.log, 0, machine=known.machine, remembered=known.age))
            result_is(step, known.status)
        elif merge_passes.may_carry(step) and (record := merged.get(check_plan.content_key_of(plan, step))) is not None:
            notes.append(f"passed     {step.name}: on this content at a merge, on {record.machine}, "
                         f"{ago(max(0, int(time.time()) - record.at))}")
            result_is(step, PASSED)
        elif not args.steps and not check_plan.runs_at(step, top):
            to_the_merge = plan.declaration.placed and step.rung == Rung.MERGE
            notes.append(f"left out   {step.name}: {LEFT_TO_THE_MERGE if to_the_merge else LEFT_OUT[step.rung]}")
        elif check_plan.missing_program(step):
            notes.append(f"SKIPPED    {step.name}: {step.requires} is not installed")
            skipped.append(step.name)
        else:
            chosen.append(step)
        if mode_of(args) in FLOW_MODES:
            runs_part_of_itself = plan.fast and step.changed
            whole = (step in chosen and not runs_part_of_itself or known is not None
                     or store.proof_age(check_plan.key_of(plan, step)) is not None)
            if not whole:
                flows_of(step, [name for name, flow in plan.flows.get(step.name, {}).items() if flow.changed])
    return chosen, notes, skipped, red


def _whole_passes(entries: Iterable[Mapping[str, Any]], step: Step, fast: bool) -> list[float]:
    return [entry["seconds"] for entry in entries
            if entry.get("step") == step.name and entry["status"] == PASSED
            and "machine" not in entry and entry.get("whole", True)
            and (not step.changed or (entry.get("mode") in ("fast", TEST_MODE)) == fast)][-QUICK_PASSES_READ:]


def is_quick(entries: Iterable[Mapping[str, Any]], step: Step, fast: bool) -> bool:
    passes = _whole_passes(entries, step, fast)
    return len(passes) >= QUICK_LEAST_PASSES and statistics.median(passes) <= QUICK_SECONDS


def test_seconds(entries: Iterable[Mapping[str, Any]], step: Step) -> float | None:
    passes = _whole_passes(entries, step, True)
    median = statistics.median(passes) if passes else None
    return median if median is not None and median <= TEST_STEP_SECONDS else None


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


def _argv(plan: Plan, step: Step) -> tuple[list[str], Path]:
    files = None if step.flows else plan.files.get(step.name)
    if files is None:
        return ["bash", "-c", step.run], plan.root / step.dir
    if not files:
        return ["bash", "-c", 'printf "%s\\n" "$1"; exit 1', "bash", _no_file(step, plan.declaration.tests)], plan.root
    command = check_plan.kind_command(step.run, [posixpath.relpath(path, step.dir) for path in files])
    return ["bash", "-c", command], plan.root / step.dir


def _start(plan: Plan, turn: Turn, logs: Path, claim: Claim) -> Running:
    step = turn.step
    environ = {name: value for name, value in os.environ.items() if name not in RUN_VARIABLES}
    changes = None if step.flows else plan.changes.get(step.name)
    if changes is not None:
        listed = logs / f"{turn.number}.changed"
        listed.write_text("".join(f"{path}\n" for path in changes.paths), encoding="utf-8", errors="surrogateescape")
        environ[CHANGED_VARIABLE] = str(listed)
    environ.update(claim.env)
    environ[CORES_VARIABLE] = str(claim.cores)
    if claim.lock.place is not None:
        environ[LOCK_PLACE_VARIABLE] = str(claim.lock.place)
    argv, folder = _argv(plan, step)
    log_name = f"{step.name}.flows" if step.flows else step.name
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
    return Running(process, log, launched, load, sign, launched if sign is None else None)


def _finish(store: Store, turn: Turn, claim: Claim, timed_out: bool) -> Result:
    run, claim.run = claim.run, None
    assert run is not None and run.started is not None and turn.came is not None
    stop_group(run.process, run.process.pid)
    passed = run.process.returncode == 0 and not timed_out
    status = PASSED if passed else TIMED_OUT if timed_out else f"exit {run.process.returncode}"
    result = Result(turn.step, status, time.monotonic() - run.started, run.log, run.started,
                    waited=run.started - turn.came, cores=claim.cores)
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
    def __init__(self, plan: Plan, steps: list[Step], store: Store, jobs: int, logs: Path, mode: str,
                 kept: Mapping[str, str] | None = None) -> None:
        self.plan = plan
        self.kept = kept or {}
        self.mode = mode
        self.store = store
        self.jobs = jobs
        self.logs = logs
        history = store.past()
        quick = {step.name for step in steps if is_quick(history, step, plan.fast)}
        ordered = sorted(steps, key=lambda step: (step.name not in quick, check_plan.runs_at(step, Rung.PIECE)))
        self.turns = [Turn(number, step, NEVER if step.name in quick or self._must_stay_here(step) else 0.0,
                           quick=step.name in quick)
                      for number, step in enumerate(ordered)]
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
        reads_this_machine = self.plan.fast and step.changed
        return reads_this_machine or os.environ.get(check_broker.PLACE_VARIABLE) == check_broker.HERE

    def _outside_the_jobs(self, turn: Turn) -> bool:
        return turn.quick and self.broker is not None

    def _tell(self, turn: Turn, waits: str) -> None:
        if turn.told != waits:
            print(f"Waiting: {turn.step.label} {waits}.", flush=True)
            turn.told = waits

    def _leave_here(self, turn: Turn) -> None:
        claim, turn.here = turn.here, None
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
        if ended.status != NOT_RUN:
            self._settle(turn, ended)
            return
        print(_there_note(turn.step, f"was not run to its end on {ended.machine} ({ended.status}), so it goes on here",
                          ended.log), flush=True)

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
        claim.run = _start(self.plan, turn, self.logs, claim)

    def _follow_here(self, turn: Turn) -> None:
        claim = turn.here
        if claim is None:
            return
        if claim.run is not None:
            ended = self._ended(turn, claim)
            if ended is not None:
                self._leave_here(turn)
                self._settle(turn, ended)
            return
        assert claim.hold is not None
        outcome = claim.hold.outcome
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
        claim.run = _start(self.plan, turn, self.logs, claim)

    def _go_on_without_the_broker(self, failure: check_broker.Failure) -> None:
        if self.broker is not None:
            print(failure.note(self.broker), flush=True)
        self.broker = None
        for turn in self.turns:
            if not turn.runs_here():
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
        self.results.append(_settle(self.plan, self.store, self.mode, ended, self.kept))

    def _request(self, turn: Turn, place: str | None, cores: tuple[int, int]) -> check_broker.Hold:
        assert self.broker is not None
        step = turn.step
        return check_broker.ask(self.broker, cores, step.memory_gib, self.delegated, self.plan.root, self.plan.tree,
                                turn.quick, place, f"{self.store.name}/{step.name}")

    def _come(self, turn: Turn) -> float:
        now = time.monotonic()
        if turn.came is None:
            turn.came = now
        return now

    def _ask_there(self) -> None:
        if self.broker is None or self.broker_knows_there is False:
            return
        for turn in sorted(self.turns, key=lambda turn: turn.refused):
            if not turn.may_go(time.monotonic()) or turn.there is not None or turn.runs_here():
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
            if not self._outside_the_jobs(turn):
                in_flight = sum(other.here is not None and not self._outside_the_jobs(other) for other in self.turns)
                if in_flight >= self.jobs:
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


def _history_names(step: Step) -> list[str]:
    return [check_plan.flow_name(step, flow) for flow in step.flows] or [step.name]


def asked_entry(asked: str | None) -> dict[str, str]:
    return {} if asked is None else {"asked": asked}


def _in_turns(plan: Plan, steps: list[Step], store: Store) -> list[list[Step]]:
    history = store.past()
    turns: list[list[Step]] = [[], [], []]
    for step in steps:
        soon = (is_quick(history, step, plan.fast)
                or any(store.last(plan.root, name) not in (None, PASSED) for name in _history_names(step)))
        turns[0 if soon else 2 if step.flows else 1].append(step)
    return turns


def run_steps(plan: Plan, steps: list[Step], store: Store, jobs: int, mode: str, asked: str | None = None,
              already_red: bool = False) -> tuple[list[Result], list[Step]]:
    logs = store.new_run()
    turns = _in_turns(plan, steps, store) if mode == "fast" else [steps]
    results = Schedule(plan, turns.pop(0), store, jobs, logs, mode).run()
    while turns and not already_red and all(result.status == PASSED for result in results):
        results += Schedule(plan, turns.pop(0), store, jobs, logs, mode).run()
    record_run(store, mode, results, asked=asked)
    return results, [step for turn in turns for step in turn]


def record_run(store: Store, mode: str, results: Iterable[Result],
               others: Iterable[tuple[str, float, float]] = (), asked: str | None = None) -> None:
    ran = [(name, result.started, result.seconds) for result in results for name in _history_names(result.step)]
    ran += others
    busy = busy_seconds((started, started + seconds) for _, started, seconds in ran)
    store.record({"at": int(time.time()), "check": mode, **asked_entry(asked), "run_seconds": round(busy, 1),
                  "steps": [name for name, _, _ in ran]})


def _there_note(step: Step, what: str, log: Path) -> str:
    last = next((line.strip() for line in reversed(_log_lines(log)) if line.strip()), "")
    said = f" Its last line: {last}" if last else ""
    return f"{NOTE}{step.label} {what}.{said}\n      whole log: {log}"


def _record_pass(plan: Plan, store: Store, step: Step, machine: str) -> None:
    changes = plan.changes.get(step.name)
    at = changes.since.at if changes and changes.since else time.time()
    proof = check_plan.key_of(plan, step, fast=plan.fast)
    store.prove(proof, machine, at)
    if not step.changed:
        return
    start = Start(check_plan.start_identity(plan.root, step, plan.tools), plan.tree, at, proof)
    if changes is None:
        store.keep_start(plan.root, step.name, start)
    else:
        store.replace_start(plan.root, step.name, changes.read, start)


def _keep_step(plan: Plan, store: Store, result: Result) -> None:
    content = check_plan.key_of(plan, result.step)
    if result.status == PASSED:
        _record_pass(plan, store, result.step, result.machine or platform.node())
        store.forget_red(content)
        return
    changes = plan.changes.get(result.step.name)
    if changes is None or changes.since is None:
        store.forget_start(plan.root, result.step.name)
    for fast in (False, True):
        store.forget(check_plan.key_of(plan, result.step, fast=fast))
    for flow in plan.flows.get(result.step.name, {}).values():
        store.forget(flow.key)
    merge_passes.drop_unsent(store, check_plan.content_key_of(plan, result.step))
    if result.machine is not None:
        store.remember_red(content, result.machine, result.status, result.log)


def _keep_flows(plan: Plan, store: Store, result: Result) -> None:
    for name in result.step.flows:
        key = plan.flows[result.step.name][name].key
        red_key = check_plan.flow_red_key(plan, result.step, name)
        if result.status == PASSED:
            store.prove(key, result.machine or platform.node())
            store.forget_red(red_key)
        else:
            store.forget(key)
            if result.machine is not None:
                store.remember_red(red_key, result.machine, result.status, result.log)


def _red_then_green(plan: Plan, store: Store, result: Result) -> Intermittent | None:
    step = result.step
    changes = None if step.flows else plan.changes.get(step.name)
    subset = None if changes is None else hashlib.sha256(
        "\0".join(changes.paths).encode(errors="surrogateescape")).hexdigest()
    keys = [check_plan.flow_red_key(plan, step, name) for name in step.flows or plan.flows.get(step.name, {})]
    if not step.flows:
        whole = check_plan.key_of(plan, step)
        keys = [whole, *keys] if result.status == PASSED else [whole]
    machine = result.machine or platform.node()
    if result.status == PASSED:
        return store.close_failures(step.name, keys, subset, machine, merge_git.branch_of(plan.root))
    edited = result.machine is None and check_plan.edited_since(plan, step)
    if result.status not in CAUSED_OUTSIDE and not edited:
        store.keep_failure(step.name, keys, subset, machine, result.status, merge_git.branch_of(plan.root), result.log)
    return None


def _intermittent_line(step: Step, found: Intermittent) -> str:
    times = "once" if found.times == 1 else f"{found.times} times"
    others = (f", and it has records from other branches, where the cause may be fixed: "
              f"{_some(found.other_branches)}") if found.other_branches else ""
    return (f"INTERMITTENT {step.label}: red on this same content before this pass ({found.status} on {found.machine}, "
            f"{ago(time.time() - found.at)}); {step.name} did this {times} in {INTERMITTENT_DAYS} days{others}. "
            f"Find the cause instead of running it again. Red log: {found.log}")


def _settle(plan: Plan, store: Store, mode: str, result: Result, kept: Mapping[str, str]) -> Result:
    if result.status == PASSED and result.machine is None:
        edited = check_plan.edited_since(plan, result.step)
        if edited:
            result = dataclasses.replace(result, status=EDITED, edited=edited)
    intermittent = None
    if result.status != EDITED:
        (_keep_flows if result.step.flows else _keep_step)(plan, store, result)
        intermittent = _red_then_green(plan, store, result)
    entry = {"at": int(time.time()), "seconds": round(result.seconds, 1),
             "status": result.status, "waited": round(result.waited, 1), "cores": result.cores, "mode": mode, **kept}
    where = ""
    if result.load is not None:
        entry["load"] = result.load
    if result.machine is not None:
        entry["machine"] = result.machine
        where = f", on {result.machine}"
    if intermittent is not None:
        entry["intermittent"] = str(intermittent.log)
    for name in _history_names(result.step):
        store.record({**entry, "step": name, **({"whole": False} if result.step.flows else {})})
        store.keep_last(plan.root, name, result.status)
    print(f"{'ok' if result.status == PASSED else 'FAILED':<10} {result.step.label} "
          f"({result.seconds:.0f}s, waited {result.waited:.0f}s, {result.cores} cores{where})", flush=True)
    if intermittent is not None:
        print(_intermittent_line(result.step, intermittent), flush=True)
    return result


def _log_lines(log: Path) -> list[str]:
    try:
        return log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def _some(names: tuple[str, ...]) -> str:
    more = f" and {len(names) - SHOWN_FILES} more" if len(names) > SHOWN_FILES else ""
    return ", ".join(names[:SHOWN_FILES]) + more


def _final_there(result: Result) -> str:
    crash = ("   The step was killed or never ended there: find out why (memory, time, a missing program) "
             "instead of retrying it.\n") if is_crash(result.status) else ""
    return (f"   This red came from {result.machine} and is final: nothing repeats it here. Read the log and fix the "
            f"cause.\n{crash}   After a fix outside the repository, bkf check {shlex.join(_history_names(result.step))} --again "
            "runs it anew.\n")


def _whose(step: Step) -> str:
    if check_plan.runs_at(step, Rung.MERGE):
        return ("   Main was green on it when it landed, so the cause is in this branch or in something outside the "
                "repository.\n")
    return (f"   Main may not have run it: the step {step.name} is of the {step.rung.key} rung, so the cause may be "
            "older than this branch.\n") if step.flows else ""


def _report_failures(results: list[Result], placed: bool) -> None:
    for result in results:
        if result.status == EDITED:
            print(f"\n== {result.step.label} passed, but these files changed while it ran, so the pass does not count: "
                  f"{_some(result.edited)}. If you edited them, run the same command again; if the step writes them, have git "
                  "ignore them.")
            continue
        status, final, gone = result.status, "", ""
        if result.machine is not None:
            if result.remembered is not None:
                status = f"{status}, on {result.machine} {ago(result.remembered)}, not run again"
            final = _final_there(result)
            gone = "" if result.log.is_file() else " (already gone)"
        whose = _whose(result.step) if placed else ""
        print(f"\n== {result.step.label}: {status}\n   command: {shown_command(result.step)}\n{whose}{final}"
              f"   whole log: {result.log}{gone}\n")
        if not gone:
            print(tail_of(result.log, FAILURE_LINES))


def run_for_test(root: Path, declaration: Declaration, names: list[str], store: Store,
                 asked: str | None = None) -> tuple[bool, list[Result]]:
    args = build_parser().parse_args(["--fast", *names])
    if refresh_prepared(root, args) is not None:
        return False, []
    declaration = dataclasses.replace(declaration, steps=(*declaration.steps, *own_steps()))
    plan = check_plan.build(root, declaration, None, True, store)
    chosen, notes, _, known = choose(plan, store, args, {})
    for note in notes:
        print(note)
    ran = Schedule(plan, chosen, store, default_jobs(), store.new_run(), TEST_MODE,
                   asked_entry(asked)).run() if chosen else []
    red = [result for result in (*known, *ran) if result.status != PASSED]
    _report_failures(red, declaration.placed)
    return not red, ran


def check(root: Path, declaration: Declaration, args: argparse.Namespace, landing_on: str | None = None) -> int:
    if not (args.commit or args.steps):
        check_plan.require_placed_suites(root, declaration)
    store = open_store(root)
    plan = check_plan.build(root, declaration, landing_on, args.fast, store, forced=args.again or args.all)
    chosen, notes, skipped, known = choose(plan, store, args, merge_passes.passed_at_a_merge(root) if args.ci or args.release else {})
    declares = any(not step.name.startswith(check_plan.OWN_PREFIX) for step in declaration.steps)
    if declares and plan.unclaimed and not (args.commit or args.ci or args.release or args.steps):
        print(f"No step declares these changed files, so nothing counts as unchanged: {_some(plan.unclaimed)}. Add them to the inputs "
              "of the steps that read them, or to check.ignore in bkf.json when no step does.")
    for note in notes:
        print(note)
    if landing_on:
        for name, paths in plan.uncovered.items():
            print(f"For information: no flow of {name} covers these changed files it reads: {_some(paths)}.")
    heavier = [] if args.commit or args.steps else gate_lock.unapproved(root, declaration, store.past(), landing_on)
    if heavier:
        print(gate_lock.message(heavier))
        if landing_on:
            return EXIT_RED
    if args.list:
        for step in chosen:
            for flow in step.flows:
                print(f"would run  {step.name}:{flow}, for the change in {_some(plan.flows[step.name][flow].changed)}: "
                      f"{shown_command(step)}")
            if not step.flows:
                print(f"would run  {step.name}: {shown_command(step)}")
        return EXIT_OK
    if landing_on and skipped:
        print(f"Nothing lands with a step it needs left out: {', '.join(skipped)}. Install what is missing.")
        return EXIT_RED
    if not chosen and not known:
        print("Nothing to run.")
        return EXIT_OK
    started = time.monotonic()
    ran, held = (run_steps(plan, chosen, store, default_jobs(), mode_of(args), args.asked, already_red=bool(known))
                 if chosen else ([], []))
    results = [*known, *ran]
    red = [result for result in results if result.status != PASSED]
    _report_failures(red, declaration.placed)
    total = time.monotonic() - started
    if held:
        print(f"Not run, because of what failed above: {', '.join(step.label for step in held)}. Fix it and run the same "
              "command again: they run once it passes.")
    if red:
        print(f"{len(red)} of {len(results)} steps failed in {total:.0f}s: {', '.join(result.step.label for result in red)}")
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
              "then run bkf prepare or the same command again", file=sys.stderr)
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
        if not check_plan.runs_at(step, Rung.MERGE):
            continue
        level = "fast" if check_plan.runs_at(step, Rung.PIECE) else "full"
        later = " or ".join(f'"{rung.key}"' for rung in (Rung.MERGE, Rung.MAIN)
                            if rung > max(step.rung, Rung.PIECE))
        judged = [entry["seconds"] for entry in by_step.get(step.name, []) if entry.get("mode") == level]
        if not judged:
            continue
        budget = getattr(budgets, level)
        median = statistics.median(judged)
        if median > budget:
            print(f"Over budget: {step.name} takes {median:g}s at the median of its {level} runs, above "
                  f"budgets.{level} ({budget:g}s): split it, make it faster, or give it \"rung\": {later}.")


def _interrupted(signum: int, frame: object) -> None:
    raise SystemExit(128 + signum)


def open_store(root: Path) -> Store:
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
    if args.steps and (args.fast or args.commit or args.ci or args.release or args.all):
        print("bkf check: name steps, or pass --fast, --commit, --ci, --release or --all, not both", file=sys.stderr)
        return EXIT_REFUSED
    if args.again and not args.steps:
        print("bkf check: --again runs named steps once more, so name the steps, or pass --all for every step", file=sys.stderr)
        return EXIT_REFUSED
    if args.fast and (args.commit or args.ci or args.release or args.all):
        print("bkf check: --fast runs some steps with less work, so it cannot be combined with --commit, --ci, "
              "--release or --all", file=sys.stderr)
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
        declaration = _declared(root)
        unknown = _unknown_names(declaration, args.steps)
        if unknown is not None:
            print(f"bkf check: {unknown}", file=sys.stderr)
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
