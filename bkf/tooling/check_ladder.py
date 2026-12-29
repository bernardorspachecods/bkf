from __future__ import annotations

import dataclasses
import posixpath
import shlex
from typing import Callable

import check_plan
from bkf_common import DECLARATION_NAME
from check_plan import Declaration, Kind, Rung, Step
from check_store import PASSED

TEST = "bkf test"
PIECE = "bkf check --fast"
LAND = "bkf merge"
UNIT_GATE = ".plan-porteiro/ponte gate"
IN_A_UNIT = {TEST: f".plan-porteiro/ponte {TEST}", PIECE: UNIT_GATE, LAND: UNIT_GATE}
JUDGED = {"check", "test", "merge"}
HELP = {"-h", "--help"}
ASKED = "--asked"
FREE_CHECKS = {"--fast", "--commit", "--list", "--times"}
AGAIN = {"--again"}
WHEN_ASKED = (f'`{ASKED} "WORDS"` on `bkf check` or `{TEST}` is only for the user\'s own words asking for this run.')
WHEN_A_UNIT_NEEDS_IT = "If the brief cannot hold without this run, end your turn with a `BLOCKED:` line."

Last = Callable[[str], str | None]
Touched = Callable[[str], bool]


@dataclasses.dataclass(frozen=True)
class Where:
    root: str
    folder: str = ""

    def path(self, word: str) -> str:
        if posixpath.isabs(word):
            return word.removeprefix(f"{self.root}/") if self.root else word
        return posixpath.normpath(posixpath.join(self.folder, word))


@dataclasses.dataclass(frozen=True)
class Part:
    name: str
    steps: tuple[Step, ...]
    file: bool

    @property
    def quick(self) -> bool:
        return any(check_plan.runs_at(step, Rung.PIECE) for step in self.steps)


def _split(words: list[str]) -> tuple[set[str], list[str]]:
    options: set[str] = set()
    names: list[str] = []
    rest = iter(words)
    for word in rest:
        if word == "--":
            names.extend(rest)
        elif word == ASKED:
            options.add(ASKED)
            next(rest, None)
        elif word.startswith("-"):
            options.add(ASKED if word.startswith(f"{ASKED}=") else word)
        else:
            names.append(word)
    return options, names


def _was_red(status: str | None) -> bool:
    return status is not None and status != PASSED


def part_of(declaration: Declaration, word: str, where: Where) -> Part | None:
    case = check_plan.case_of(declaration.tests, word)
    kind: Kind | None
    if case is not None:
        kind, name = case
    else:
        name = where.path(word)
        inside = not posixpath.isabs(name) and not name.startswith("../")
        kind = check_plan.kind_of(declaration.tests, name) if inside else None
    if kind is None:
        return None
    return Part(name, tuple(step for step in declaration.steps if step.kind == kind.name), case is None)


def _said(why: str, in_unit: bool) -> str:
    if in_unit:
        for command, inside in IN_A_UNIT.items():
            why = why.replace(f"`{command}`", f"`{inside}`")
    return f"{why} {WHEN_A_UNIT_NEEDS_IT if in_unit else WHEN_ASKED}"


def _through_a_flow(step: Step, what: str, name: str | None = None) -> str:
    if name is not None and name in dict(step.covers):
        return f"{what} is a flow of the step {step.name}: `{PIECE}` runs it when a path it covers changes."
    return (f"{what} belongs to the step {step.name}, of the {step.rung.key} rung. If your change needs it, declare it "
            f"as a flow in check.steps.{step.name}.covers of {DECLARATION_NAME}, with the paths whose change it proves: "
            f"`{PIECE}` then runs it.")


def _whole_step(step: Step) -> str:
    if check_plan.runs_at(step, Rung.PIECE):
        return f"When a piece is done, `{PIECE}` runs the step {step.name}."
    if check_plan.runs_at(step, Rung.MERGE):
        return f"The step {step.name} runs once, when the work lands: use `{LAND}`."
    return _through_a_flow(step, "The part that proves your change")


def _named(declaration: Declaration, name: str) -> str:
    only_reds = f"By name runs only what was red the last time it ran here, and {name} was not."
    found = check_plan.step_and_flow(declaration, name)
    if found is None:
        return f"{only_reds} When a piece is done, use `{PIECE}`."
    step, flow = found
    whole = flow is None or check_plan.runs_at(step, Rung.PIECE)
    return f"{only_reds} {_whole_step(step) if whole else _through_a_flow(step, name, flow)}"


def _check(declaration: Declaration, options: set[str], names: list[str], last: Last) -> str | None:
    if options & FREE_CHECKS:
        return None
    if names and options <= AGAIN:
        return next((_named(declaration, name) for name in names if not _was_red(last(name))), None)
    return f"No agent starts the whole check: it runs once, when the work lands. When a piece is done, use `{PIECE}`."


def _test(declaration: Declaration, names: list[str], last: Last, where: Where, touched: Touched) -> str | None:
    for name in names:
        part = part_of(declaration, name, where)
        if part is None or part.quick:
            continue
        results = (result for step in part.steps for result in (step.name, check_plan.flow_name(step, part.name)))
        if not any(_was_red(last(result)) for result in results) and not (part.file and touched(part.name)):
            return _through_a_flow(part.steps[0], part.name, part.name)
    return None


def refusal(declaration: Declaration, words: list[str], last: Last, where: Where, touched: Touched,
            in_unit: bool = False) -> str | None:
    if not declaration.placed or not words or words[0] not in JUDGED:
        return None
    command, *rest = words
    options, names = _split(rest)
    if options & HELP:
        return None
    if command == "merge":
        why = f"`{LAND}` runs the checks itself, and keeps the turn you have." if rest[:1] == ["verify"] else None
    elif ASKED in options:
        why = f"A unit has no {ASKED}: use `{TEST}`." if in_unit else None
    elif command == "check":
        why = _check(declaration, options, names, last)
    else:
        why = _test(declaration, names, last, where, touched)
    return None if why is None else _said(why, in_unit)


def by_hand(declaration: Declaration, owners: list[Step], words: list[str], where: Where, touched: Touched,
            in_unit: bool = False) -> str:
    belongs = f" This command belongs to {', '.join(f'step `{step.name}`' for step in owners)}." if owners else ""
    parts = [part for part in (part_of(declaration, word, where) for word in words) if part is not None]
    runners = {posixpath.normpath(posixpath.join(kind.dir, word))
               for kind in declaration.tests.kinds for word in kind.run.split()}
    slow = [part for part in parts if not part.quick]
    slow = [part for part in slow if part.name not in runners] or slow
    untouched = next((part for part in slow if not (part.file and touched(part.name))), None)
    owner = min(owners, key=lambda step: step.rung, default=None)
    if untouched is not None:
        use = _through_a_flow(untouched.steps[0], untouched.name, untouched.name)
    elif slow:
        files = shlex.join(posixpath.relpath(part.name, where.folder or ".") for part in slow)
        use = f"Use `{IN_A_UNIT[TEST] if in_unit else TEST} {files}`."
    elif owner is None or check_plan.runs_at(owner, Rung.PIECE):
        use = f"Use `{TEST}`: it picks the tests and quick steps nearest your change."
    elif _names_a_case(declaration, owner, words):
        use = _through_a_flow(owner, "The case")
    else:
        use = _whole_step(owner)
    return _said(f"This repository runs its tests through bkf, not by hand.{belongs} {use}", in_unit)


def _names_a_case(declaration: Declaration, owner: Step, words: list[str]) -> bool:
    of_cases = any(kind.name == owner.kind and kind.cases for kind in declaration.tests.kinds)
    return of_cases and any(check_plan.CASE_NAME.fullmatch(word) and word not in owner.run.split() for word in words)


def gate_refusal(declaration: Declaration, words: list[str], where: Where) -> str | None:
    options, names = _split(words[1:])
    if words[0] == "test":
        parts = (part_of(declaration, name, where) for name in names)
        slow = next((part for part in parts if part is not None and not part.quick), None)
        return None if slow is None else _gate_flow(slow.steps[0], slow.name)
    if options == {"--fast"}:
        return None
    for name in names:
        found = check_plan.step_and_flow(declaration, name)
        if found is None:
            return f"{DECLARATION_NAME} has no step {name}."
        step, flow = found
        if flow is None and check_plan.runs_at(step, Rung.PIECE):
            return f"`{PIECE}`, which every gate runs, already runs the step {name}: remove the line."
        if flow is None:
            return _gate_flow(step, "FLOW")
    return None


def _gate_flow(step: Step, flow: str) -> str:
    runs = f"`{LAND}` runs the step {step.name}" if check_plan.runs_at(step, Rung.MERGE) else (
        f"the step {step.name} runs at the {step.rung.key} rung")
    return (f"{runs}, never a gate. If the unit needs a part of it, name that flow of "
            f"check.steps.{step.name}.covers: `bkf check {check_plan.flow_name(step, flow)}`; otherwise remove the line.")
