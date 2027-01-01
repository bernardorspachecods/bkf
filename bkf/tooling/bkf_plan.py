"""Create, approve, list and report the plan folders of agentic-work runs.

A pending plan waits under the pending root and a running one under the runs root, each below its repository's
folder name. The coordinator uses this command so it never builds these paths by hand. `status` and `progress` read
the folders only: they never run git or a gate. `status` is the agent's view of a plan, `progress` the user's. `decide` appends to the decision log, decisions.md, and sets or drops the rules
in force in the In force section of plan.md; `resume` writes the Resume section of plan.md and `models` the Models section.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import agent_models
import bkf_help
import bkf_launch
import bkf_models
import bkf_settings
import bkf_store
import context_hook
import plan_causes
import session_worktree
import unit_role
from unit_wave import (WaveState, is_done, is_wave_unit, latest_round, open_units, step_ahead, unit_folders, unit_report,
                       unsettled_wave)


PENDING_ENV = "BKF_PLAN_PENDING_DIR"
RUNS_ENV = "BKF_PLAN_RUNS_DIR"
NAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]*")
COORDINATOR_FILE = "coordinator"
LINE_WIDTH = 60
RULE_LIMIT = 600
HANDOFF_CONTEXT_TOKENS = 80_000
WAVE_CLOSED_FILE = "wave-closed"
PLAN_NOTE_THRESHOLD = 20000
RULE_PATTERN = re.compile(rf"- \*\*({NAME_PATTERN.pattern})\*\*:")
MODELS_LINE = re.compile(r"([A-Za-z0-9][\w.-]*): (\S+) (\S+)")
LEVEL_LINE = re.compile(rf"([A-Za-z0-9][\w.-]*): ({'|'.join(bkf_models.LEVELS)})(?: \(.+\))?")
MODELS_FORMAT = ("coordinator: <model> <effort>, then default: or <unit>: <model> <effort>, one per line; a unit's line "
                 f"can give a level ({', '.join(bkf_models.LEVELS)}) and a reason instead, <unit>: <level> (<reason>), "
                 "and with no coordinator line the coordinator follows bkf models too")
TEXT_SHAPES = {"decide": '"text"', "resume": '"text"', "models": '"lines"', "close-wave": '"delivered" "resume"',
               "settle": 'KEY "what closed it"'}
NAME_HELP = "the plan's name, or the path of its folder"
PLAN_TEMPLATE = """# Plan: {name}

## Goal

_What the plan achieves, in one or two sentences._

## Done when

_The checks that show the goal is met._

## Models

_The level of each unit, or the model the user chose, written with bkf plan models, one line each: {models_format}. bkf unit launch and bkf plan handoff read them from here, so no other section repeats them. At most {limits[Models]} characters._

## In force

_Decisions, accepted limits and delivered facts that bind the rest of the run, one entry per key, a rule and its reason, written with bkf plan decide --rule, with the detail in a file of the plan folder. A rule that replaces another drops it in the same call. A rule has at most {rule_limit} characters and the section {limits[In force]}. The dated log of every decision is decisions.md._

## Waves

_The waves still to run and which units run together; a closed wave keeps one line, what it delivered; at most {limits[Waves]} characters._

## Gate lines

_The gate command of each unit, copied from its brief._

## Resume

_Where the run is, the next step and the files a new session reads beyond plan.md, not the models (they are in Models); replaced at each wave by bkf plan close-wave, never added to; at most {limits[Resume]} characters._
"""


class PlanError(Exception):
    pass


class SeveralPlans(PlanError):
    pass


@dataclass(frozen=True)
class SectionLimit:
    characters: int
    hint: str


SECTION_LIMITS = {
    "In force": SectionLimit(8000, "drop the rules that no longer bind in the same call (--drop KEY, repeatable) or "
                                   "shorten one by setting its key again; each rule's full text stays in decisions.md"),
    "Waves": SectionLimit(4000, "a closed wave keeps one line, what it delivered; its detail is in its briefs and "
                                "units. Waves is edited by hand in plan.md"),
    "Resume": SectionLimit(2000, "Resume holds where the run is, the next step and the files to read beyond plan.md, "
                                 "and is replaced, not added to; what happened goes to bkf plan decide with no key"),
    "Models": SectionLimit(600, "Models holds only levels and the models the user chose, one line per role"),
}


@dataclass(frozen=True)
class Scope:
    pending: Path
    runs: Path
    repo: str
    checkout: Path
    models: Path
    cwd: Path

    def folder(self, state: str, name: str) -> Path:
        root = self.pending if state == "pending" else self.runs
        return root / self.repo / name


def shape(command: str) -> str:
    return " ".join(filter(None, ("bkf plan", command, "NAME", TEXT_SHAPES.get(command))))


def _add_name(command: argparse.ArgumentParser) -> None:
    command.add_argument("name", nargs="?", metavar="NAME", help=NAME_HELP)
    command.add_argument("--plan", help=argparse.SUPPRESS)


def _add_texts(command: argparse.ArgumentParser, *texts: str) -> None:
    command.add_argument("words", nargs="*", metavar="NAME text",
                         help=f"{NAME_HELP}, then {' and '.join(texts)}; a text given as - is read from standard input")
    command.add_argument("--plan", help=argparse.SUPPRESS)
    command.set_defaults(text_count=len(texts))


def build_parser() -> argparse.ArgumentParser:
    return _build_parsers()[0]


def _build_parsers() -> tuple[argparse.ArgumentParser, Mapping[str, argparse.ArgumentParser]]:
    limits = ", ".join(f"{name} {section.characters}" for name, section in SECTION_LIMITS.items())
    refused_over_limit = ("refused, with nothing written, while a limited section of plan.md is over its limit in "
                          f"characters: {limits}")
    parser = bkf_help.GroupParser(prog="bkf plan", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser(
        "new", help="create a pending plan folder",
        description="Create the plan folder under the pending root, with a plan.md template, briefs/ and units/. "
                    "It stays pending until bkf plan approve.")
    new.add_argument("name")
    approve = commands.add_parser(
        "approve", help="move a pending plan to running and hand it to a new coordinator session",
        usage=f"{shape('approve')} [--model M] [--effort E] [--stay | --here] [--no-review WORDS]",
        description="Move the plan to the running root and open its coordinator in a new session, in a worktree of its own "
                    "when run from the main checkout. Its first message says the plan is approved and to start with bkf plan status. Refused while the plan has "
                    f"no brief, or no report of a review launched on its {unit_role.PLAN_REVIEW_BRIEF}. "
                    "This session closes unless --stay, which leaves the plan to the new one all the same. "
                    "With --here no session opens: this session coordinates the plan, for a "
                    "coordinator whose own brief already approved it.")
    _add_name(approve)
    approve.add_argument("--model", metavar="M",
                         help="the new coordinator's model; without it, the coordinator line of the Models "
                              "section")
    approve.add_argument("--effort", metavar="E", help="the new coordinator's effort")
    approve.add_argument("--stay", action="store_true", help="keep this session open; the new one still coordinates the plan")
    approve.add_argument("--here", action="store_true",
                         help="open no session: this session goes on coordinating the plan")
    approve.add_argument("--no-review", metavar="WORDS",
                         help="the user's words waiving the plan's review")
    handoff = commands.add_parser(
        "handoff", help="hand a running plan to a fresh coordinator session", usage="bkf plan handoff [NAME]",
        description="Open the next coordinator of a running plan in a new session, with the coordinator line of its "
                    "Models section, and close this session. It runs only at a wave boundary: after bkf plan "
                    "close-wave, before any unit of the next wave begins, and not while the last wave's check "
                    "is running, which closing this session would kill.")
    _add_name(handoff)
    commands.add_parser("list", help="list the plans of this repository")
    status = commands.add_parser(
        "status", help="report one plan", usage="bkf plan status [NAME] [--json]",
        description="Report a plan: the state of each unit not done, read from the unit folders, the number of "
                    "done units, which are counted and not listed, and the Resume section of plan.md. Discarded "
                    "units are counted apart and not listed either. It never runs git or a gate.")
    _add_name(status)
    status.add_argument("--json", action="store_true", help="print the report as JSON")
    progress = commands.add_parser(
        "progress", help="show the user how far a plan is", usage="bkf plan progress [NAME] [--line]",
        description="The user's view of a plan: the percent of its units done and what runs, for how long. "
                    "A discarded unit leaves the count of planned units and is named apart. "
                    "Without a name it takes the plan coordinated from this checkout, the newest if several. "
                    "bkf plan status is the agent's view. It never runs git or a gate.")
    _add_name(progress)
    progress.add_argument("--line", action="store_true",
                          help="print one short line for a status line, the plan's name and its units done of "
                               "planned; it prints nothing, and exits 0, when there is no plan or it cannot be read")
    decide = commands.add_parser(
        "decide", help="log a decision, and set or drop a rule in force",
        usage=f"{shape('decide')} [--rule KEY] [--drop KEY] [--no-cause-review]",
        description="Append the decision, dated, to decisions.md. --rule KEY also sets KEY's entry in the In force "
                    "section of plan.md, replacing the old one; --drop KEY removes one. --drop is repeatable and "
                    "combines with --rule, so a rule replaces the ones it supersedes in one call. A rule's text is "
                    f"at most {RULE_LIMIT} characters. A --rule call is {refused_over_limit}.")
    _add_texts(decide, "the decision")
    decide.add_argument("--rule", metavar="KEY", help="set the rule KEY in the In force section")
    decide.add_argument("--drop", metavar="KEY", action="append", default=[],
                        help="remove the rule KEY from the In force section; repeatable")
    decide.add_argument("--no-cause-review", action="store_true",
                        help="the plan lands without its cause review: the text is the user's words waiving it")
    resume_parser = commands.add_parser(
        "resume", help="replace the Resume section of plan.md", usage=shape("resume"),
        description="Replace the Resume section of plan.md with the text given. The call is "
                    f"{refused_over_limit}.")
    _add_texts(resume_parser, "the new Resume")
    close_wave = commands.add_parser(
        "close-wave", help="close a wave: log what it delivered and replace Resume", usage=shape("close-wave"),
        description="Close the wave that just ended: log what it delivered to decisions.md and replace the Resume "
                    "section with the text given. While a unit is begun and neither done nor discarded, it refuses at "
                    "the steady pace; at the fast pace it closes, and the handoff waits for a close with none open. "
                    "When this session holds much context it names bkf plan handoff. The call is "
                    f"{refused_over_limit}.")
    _add_texts(close_wave, "what the wave delivered, one line",
               "the new Resume: the run's place, the next step, the files to read")
    models_parser = commands.add_parser(
        "models", help=f"set the Models section of plan.md: {MODELS_FORMAT}", usage=shape("models"),
        description=f"Replace the Models section of plan.md: {MODELS_FORMAT}. A new level is refused "
                    "while bkf models says ask. "
                    "bkf unit launch takes each unit's line, or default:, and bkf plan handoff the coordinator "
                    f"line. The choice is logged to decisions.md. The call is {refused_over_limit}.")
    _add_texts(models_parser, "the models")
    settle = commands.add_parser(
        "settle", help="say what closed a finding of the plan's cause review", usage=f"{shape('settle')} [--left]",
        description=f"The review launched on {unit_role.CAUSE_REVIEW_BRIEF} names what the plan left unfinished and "
                    "the causes of its weak points. bkf merge refuses the plan's branch until that review "
                    "reported and each finding of those two kinds is settled here.")
    _add_texts(settle, "the finding's key", "the unit or commit that closed it")
    settle.add_argument("--left", action="store_true", help="it stays open for the user, and the text says why")
    return parser, commands.choices


def parse_arguments(argv: list[str]) -> argparse.Namespace:
    parser, commands = _build_parsers()
    command = argv[0] if argv else None
    if command in TEXT_SHAPES:
        args = commands[command].parse_intermixed_args(argv[1:])
        args.command = command
        if not args.text_count <= len(args.words) <= args.text_count + 1:
            commands[command].error(f"quote each text and leave none out: {shape(command)}")
        return args
    args = parser.parse_args(argv)
    if args.command == "approve":
        if args.name is None and args.plan is None:
            parser.error(f"name the plan: {shape('approve')}")
        if args.here and (args.model or args.effort or args.stay):
            parser.error("--here opens no session, so it takes no --model, --effort or --stay")
    return args


def runs_dir(environ: Mapping[str, str]) -> Path:
    return Path(environ.get(RUNS_ENV) or Path.home() / ".plan-runs")


def scope_for(environ: Mapping[str, str], cwd: Path) -> Scope:
    layout = bkf_store.checkout_layout(cwd)
    if layout is None:
        raise PlanError("not inside a git repository")
    checkout, root = layout
    pending = Path(environ.get(PENDING_ENV) or Path.home() / ".plan-runs-pending")
    runs = runs_dir(environ)
    return Scope(pending=pending, runs=runs, repo=Path(root).name, checkout=Path(checkout), cwd=cwd,
                 models=bkf_settings.config_path(environ))


def check_name(name: str) -> None:
    if not NAME_PATTERN.fullmatch(name):
        raise PlanError(f"invalid plan name {name!r}: use lowercase letters, digits and hyphens")


def check_key(key: str) -> None:
    if not NAME_PATTERN.fullmatch(key):
        raise PlanError(f"invalid key {key}: use lowercase letters, digits and hyphens")


def plans(scope: Scope) -> list[tuple[str, str, Path]]:
    found = []
    for state in ("pending", "running"):
        base = scope.folder(state, "")
        if base.is_dir():
            found.extend((child.name, state, child) for child in base.iterdir() if child.is_dir())
    return sorted(found, key=lambda item: (item[0], item[1]))


def plan_name_of(scope: Scope, reference: str) -> str:
    if "/" not in reference and not reference.startswith("~"):
        return reference
    folder = Path(os.path.normpath(scope.cwd / os.path.expanduser(reference)))
    roots = [scope.folder(state, "") for state in ("pending", "running")]
    if any(folder.parent.resolve() == root.resolve() for root in roots):
        return folder.name
    raise PlanError(f"{reference} is not a plan folder of {scope.repo}: give the plan's name, or its folder under "
                    f"{roots[0]} or {roots[1]}")


def named_plan(scope: Scope, positional: str | None, option: str | None) -> str | None:
    names = [plan_name_of(scope, reference) for reference in (positional, option) if reference is not None]
    if len(set(names)) > 1:
        raise PlanError(f"two plans are named, {names[0]} and --plan {names[1]}: name one")
    return names[0] if names else None


def _is_a_plan(scope: Scope, text: str) -> bool:
    try:
        name = plan_name_of(scope, text.strip())
    except PlanError:
        return False
    return bool(NAME_PATTERN.fullmatch(name)) and any(
        os.path.isdir(scope.folder(state, name)) for state in ("pending", "running"))


def plan_and_texts(scope: Scope, command: str, words: list[str], count: int,
                   option: str | None) -> tuple[str | None, list[str]]:
    positional, texts = (words[0], words[1:]) if len(words) > count else (None, words)
    if positional is None:
        forgotten = next((text for text in texts if _is_a_plan(scope, text)), None)
        if forgotten is not None:
            raise PlanError(f"{forgotten} is a plan, given where a text goes, so a text is missing: {shape(command)}")
    name = named_plan(scope, positional, option)
    if texts.count("-") > 1:
        raise PlanError("standard input holds one text: give - once")
    return name, [sys.stdin.read() if text == "-" else text for text in texts]


def _write_coordinator(checkout: Path, plan: Path) -> None:
    (plan / COORDINATOR_FILE).write_text(f"{checkout}\n", encoding="utf-8")


def coordinate_from(environ: Mapping[str, str], cwd: Path, plan: Path) -> None:
    scope = scope_for(environ, cwd)
    plan = plan.resolve()
    roots = [scope.folder(state, "").resolve() for state in ("pending", "running")]
    if plan.parent in roots and not scope.checkout.is_relative_to(plan):
        _write_coordinator(scope.checkout, plan)


def cmd_new(scope: Scope, name: str) -> str:
    check_name(name)
    for state in ("pending", "running"):
        if scope.folder(state, name).exists():
            raise PlanError(f"plan {name} already exists for {scope.repo} ({state})")
    path = scope.folder("pending", name)
    (path / "briefs").mkdir(parents=True)
    (path / "units").mkdir()
    limits = {heading: section.characters for heading, section in SECTION_LIMITS.items()}
    template = PLAN_TEMPLATE.format(name=name, rule_limit=RULE_LIMIT, limits=limits,
                                    models_format=MODELS_FORMAT)
    (path / "plan.md").write_text(template, encoding="utf-8")
    _write_coordinator(scope.checkout, path)
    return (f"{path.resolve()}\n"
            f"next: write plan.md and the briefs, record each unit's level or model as bkf models says with "
            f'bkf plan models {name} "lines", have the plan reviewed by writing what to look at first in '
            f"{path.resolve() / unit_role.PLAN_REVIEW_BRIEF} and running bkf unit launch claude on it, ask the user "
            f"to approve the start checkpoint, then bkf plan approve {name}\n")


def review_first(name: str, plan: Path) -> str:
    brief = plan / unit_role.PLAN_REVIEW_BRIEF
    return (f"plan {name} was not reviewed, and every plan is before it runs: write in {brief} only what its "
            f"reviewer should look at first in this plan, run bkf unit launch claude {brief} in a background call, "
            "correct the briefs from its report, then approve again. Only the user waives it: "
            '--no-review "<their words>"')


def cmd_approve(scope: Scope, name: str, waiver: str | None = None) -> str:
    check_name(name)
    source = scope.folder("pending", name)
    target = scope.folder("running", name)
    if not source.is_dir():
        if target.is_dir():
            _write_coordinator(scope.checkout, target)
            return f"{target.resolve()}\n"
        raise PlanError(f"no pending plan {name} for {scope.repo}")
    if target.exists() or target.is_symlink():
        raise PlanError(f"plan {name} is already running for {scope.repo}")
    for unit in unit_folders(source / "units"):
        if (unit / "worktree-checkout").exists():
            raise PlanError(f"unit {unit.name} has a worktree-checkout, so the plan cannot move")
    waiver = " ".join((waiver or "").split())
    if not unit_role.plan_reviewed(source):
        if not waiver:
            raise PlanError(review_first(name, source))
        cmd_decide(scope, f"plan review waived by the user: {waiver}", name, None, [])
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(target))
    (target / plan_causes.DUE_FILE).touch()
    _write_coordinator(scope.checkout, target)
    return f"{target.resolve()}\n"


def approve_model(scope: Scope, name: str, model: str | None, effort: str | None) -> tuple[str, str]:
    check_name(name)
    if model is not None:
        if effort is None:
            raise PlanError("--model needs --effort: use the effort the user named, or ask the user which one")
        return model, effort
    plan_mds = [scope.folder(state, name) / "plan.md" for state in ("pending", "running")]
    plan_md = next((path for path in plan_mds if path.is_file()), None)
    coordinator = coordinator_of(_read(plan_md), scope.models) if plan_md is not None else None
    if coordinator is None:
        raise PlanError("--model is required, or the plan's Models section (bkf plan models)")
    chosen, chosen_effort = coordinator
    return chosen, effort if effort is not None else chosen_effort


def check_briefed(scope: Scope, name: str) -> None:
    path = next((folder for state in ("pending", "running") if (folder := scope.folder(state, name)).is_dir()), None)
    if path is not None and not planned_units(path):
        raise PlanError(f"plan {name} has no brief: write those of the first wave in {path / 'briefs'} before you hand it "
                        "to a new session, which has none of what you learned here")


def coordinator_prompt(name: str, left_behind: str) -> str:
    return (f"Coordinate plan {name} with the agentic-work skill: the user already approved it. "
            f"Start with `bkf plan status {name}`, then launch the next wave.\n{left_behind}")


def coordinator_checkout(scope: Scope, name: str) -> tuple[Path, str]:
    if not bkf_store.is_main_checkout(scope.checkout):
        return scope.checkout, ""
    title = f"plan {name}"
    key = hashlib.sha256(name.encode()).hexdigest()
    try:
        tree = Path(session_worktree.prepare(str(scope.checkout), title, key=key).path)
    except bkf_store.StoreError as error:
        raise PlanError(f"no worktree for the coordinator of plan {name}: {error}") from error
    changes = subprocess.run(["git", "-C", str(scope.checkout), "status", "--short"],
                             capture_output=True, text=True, check=True).stdout
    if not changes:
        return tree, ""
    return tree, (f"\nThis worktree starts from the last commit. The main checkout {scope.checkout} has changes that are "
                  f"not committed, so they are not here; find out first whether the plan needs them:\n\n{changes}")


def hand_off(scope: Scope, name: str, model: str, effort: str | None, *, stay: bool, retry: str) -> int:
    checkout, left_behind = coordinator_checkout(scope, name)
    _write_coordinator(checkout, scope.folder("running", name))
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", prefix="bkf-plan-", suffix=".md",
                                     delete=False) as handle:
        handle.write(coordinator_prompt(name, left_behind))
    arguments = ["claude", "--dir", str(checkout), "--prompt-file", handle.name,
                 "--title", f"plan {name}", "--model", model, "--worktree", "none"]
    if effort is not None:
        arguments += ["--effort", effort]
    if not stay:
        arguments.append("--handoff")
    status = bkf_launch.main(arguments)
    if status != 0:
        print(f"bkf plan: the coordinator of plan {name} did not open; "
              f"run {retry} {name} again to open it", file=sys.stderr)
    elif stay:
        print("handoff: this session stays open; the new session coordinates the plan, so do not act on it here.")
    return status


def _works_ahead(scope: Scope) -> bool:
    return bkf_settings.read(scope.models).pace is bkf_settings.Pace.FAST


def capped_coordinator(name: str, choice: tuple[str, str], environ: Mapping[str, str]) -> tuple[str, str]:
    try:
        return agent_models.cap(f"coordinator of plan {name}", choice, environ)
    except agent_models.CapError as error:
        raise PlanError(str(error)) from error


def cmd_handoff(scope: Scope, name: str | None, environ: Mapping[str, str]) -> int:
    name, path = find_coordinated_plan(scope, name)
    if path != scope.folder("running", name):
        raise PlanError(f"plan {name} is not running: bkf plan approve hands a pending plan off")
    closed = path / WAVE_CLOSED_FILE
    if not closed.is_file():
        raise PlanError(f"plan {name} has no closed wave: hand off at a wave boundary, after bkf plan close-wave")
    begun_since = [unit.name for unit in unit_folders(path / "units")
                   if (unit / "base").is_file() and (unit / "base").stat().st_mtime > closed.stat().st_mtime]
    if begun_since:
        raise PlanError(f"unit(s) {', '.join(begun_since)} began after the last bkf plan close-wave, so a wave is "
                        "running: hand off after it closes")
    unsettled = unsettled_wave(path / "units")
    if unsettled is not None and unsettled[1] is WaveState.RUNNING:
        raise PlanError(f"the check of {unsettled[0].name} is running, and closing this session would kill it: run "
                        f"bkf plan handoff {name} when it ends")
    plan_md = path / "plan.md"
    coordinator = coordinator_of(_read(plan_md), scope.models) if plan_md.is_file() else None
    if coordinator is None:
        raise PlanError(f"plan {name} has no Models: record them with bkf plan models, as bkf models says")
    model, effort = capped_coordinator(name, coordinator, environ)
    return hand_off(scope, name, model, effort, stay=False, retry="bkf plan handoff")


def cmd_list(scope: Scope) -> str:
    lines = []
    for name, state, path in plans(scope):
        count = len(unit_folders(path / "units"))
        lines.append(f"{name}  {state}  {count} unit(s)  {path.resolve()}")
    return "".join(f"{line}\n" for line in lines)


def _change_times(unit: Path) -> list[float]:
    times = []
    integration = unit / "pre-integration"
    if integration.exists():
        times.append(integration.stat().st_mtime)
    if not (unit / "worktree-checkout").exists():
        _, round_folder = latest_round(unit)
        verdict = round_folder / "verdict" if round_folder is not None else None
        if verdict is not None and verdict.is_file():
            times.append(verdict.stat().st_mtime)
    return times


def _stale_unit(plan: Path) -> str | None:
    plan_md = plan / "plan.md"
    if not plan_md.is_file():
        return None
    newest_time: float | None = None
    newest_unit: str | None = None
    for unit in unit_folders(plan / "units"):
        for changed in _change_times(unit):
            if newest_time is None or changed > newest_time:
                newest_time, newest_unit = changed, unit.name
    if newest_time is None or plan_md.stat().st_mtime >= newest_time:
        return None
    return newest_unit


def resume_of(text: str) -> str | None:
    lines = text.splitlines()
    found = False
    collected: list[str] = []
    for index, line in enumerate(lines):
        if line.rstrip() == "## Resume":
            found = True
            for following in lines[index + 1:]:
                if following.startswith("## "):
                    break
                collected.append(following)
            break
    if not found:
        return None
    return "\n".join(collected).strip()


def unit_line(unit: dict[str, Any]) -> str:
    if not unit["begun"]:
        return f"  {unit['name']}: not begun"
    parts = [f"round {unit['round']}" if unit["round"] else "no round"]
    if unit["verdict"] is not None:
        parts.append(f"verdict {unit['verdict']}")
    elif unit["round"] > 0:
        parts.append("review not recorded")
    parts.append(f"receipt {unit['receipt']}" if unit["receipt"] else "no receipt")
    if unit["worktree"]:
        parts.append("worktree live")
    if unit["discarded"]:
        parts.append("discarded")
    return f"  {unit['name']}: " + ", ".join(parts)


def find_plan(scope: Scope, name: str | None) -> tuple[str, str, Path]:
    if name is None:
        found = plans(scope)
        if not found:
            raise PlanError(f"no plan for {scope.repo}")
        if len(found) > 1:
            raise SeveralPlans(f"several plans for {scope.repo}: " + ", ".join(item[0] for item in found))
        return found[0]
    check_name(name)
    match = [(state, scope.folder(state, name)) for state in ("running", "pending")
             if scope.folder(state, name).is_dir()]
    if not match:
        raise PlanError(f"no plan {name} for {scope.repo}")
    state, path = match[0]
    return name, state, path


def today() -> str:
    return date.today().isoformat()


def _is_placeholder(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith("_") and stripped.endswith("_")


def _section_span(lines: list[str], heading: str) -> tuple[int, int] | None:
    for start, line in enumerate(lines):
        if line.rstrip() == heading:
            end = start + 1
            while end < len(lines) and not lines[end].startswith("## "):
                end += 1
            return start, end
    return None


def _clean(lines: list[str]) -> list[str]:
    body = [line.rstrip("\r\n") for line in lines if not _is_placeholder(line)]
    while body and not body[-1].strip():
        body.pop()
    while body and not body[0].strip():
        body.pop(0)
    return body


def _section_text(heading: str, body: list[str], last: bool) -> str:
    lines = [heading]
    if body:
        lines.extend(["", *body])
    if not last:
        lines.append("")
    return "\n".join(lines) + "\n"


def _read(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def _store(path: Path, text: str) -> None:
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else None
    bkf_store.write_atomic(path, text)
    if mode is not None:
        os.chmod(path, mode)


def _section_edit(text: str, heading: str, body_of: Callable[[list[str]], list[str]], before: str | None) -> str:
    lines = text.splitlines(keepends=True)
    span = _section_span(lines, heading)
    if span is not None:
        start, end = span
        body = body_of(_clean(lines[start + 1:end]))
        new = "".join(lines[:start]) + _section_text(heading, body, last=end == len(lines)) + "".join(lines[end:])
    else:
        marker = _section_span(lines, before) if before is not None else None
        if marker is not None:
            index = marker[0]
            section = _section_text(heading, body_of([]), last=False)
            new = "".join(lines[:index]) + section + "".join(lines[index:])
        else:
            prefix = text if not text or text.endswith("\n") else text + "\n"
            if prefix and not prefix.endswith("\n\n"):
                prefix += "\n"
            new = prefix + _section_text(heading, body_of([]), last=True)
    return new


def _sections(text: str) -> list[tuple[str, list[str]]]:
    sections: list[tuple[str, list[str]]] = []
    for line in text.splitlines(keepends=True):
        if line.startswith("## "):
            sections.append((line[3:].strip(), []))
        elif sections:
            sections[-1][1].append(line)
    return sections


def _section_size(body: list[str]) -> int:
    return sum(map(len, body))


def _size_note(text: str) -> str:
    if len(text) <= PLAN_NOTE_THRESHOLD:
        return ""
    sizes = [(name, _section_size(body)) for name, body in _sections(text)]
    largest_first = sorted(sizes, key=lambda section: section[1], reverse=True)
    listing = ", ".join(f"{name} {size}" for name, size in largest_first)
    return (f"note: plan.md is {len(text)} characters, over {PLAN_NOTE_THRESHOLD}; its sections, largest first: "
            f"{listing}; a closed wave keeps one line in Waves, and rules that no longer bind are dropped with "
            "bkf plan decide --drop\n")


def _plan_md(scope: Scope, name: str | None) -> tuple[str, Path]:
    found_name, _, folder = find_plan(scope, name)
    path = folder / "plan.md"
    if not path.is_file():
        raise PlanError(f"plan {found_name} has no plan.md")
    return found_name, path


def _take_decisions(text: str) -> tuple[list[str] | None, str]:
    lines = text.splitlines(keepends=True)
    span = _section_span(lines, "## Decisions")
    if span is None:
        return None, text
    start, end = span
    entries = [line.rstrip("\r\n") for line in lines[start + 1:end] if line.strip() and not _is_placeholder(line)]
    return entries, "".join(lines[:start] + lines[end:])


def _in_force_anchor(text: str) -> str:
    lines = text.splitlines(keepends=True)
    return "## Waves" if _section_span(lines, "## Waves") is not None else "## Resume"


def _with_rule(key: str, entry: str) -> Callable[[list[str]], list[str]]:
    prefix = f"- **{key}**:"

    def body_of(old: list[str]) -> list[str]:
        if any(line.startswith(prefix) for line in old):
            return [entry if line.startswith(prefix) else line for line in old]
        return [*old, entry]

    return body_of


def _without_rule(key: str) -> Callable[[list[str]], list[str]]:
    prefix = f"- **{key}**:"

    def body_of(old: list[str]) -> list[str]:
        kept = [line for line in old if not line.startswith(prefix)]
        if len(kept) == len(old):
            raise PlanError(f"no rule {key} in force")
        return kept

    return body_of


def _check_limits(plan_text: str) -> None:
    refusals = []
    for name, body in _sections(plan_text):
        section = SECTION_LIMITS.get(name)
        size = _section_size(body)
        if section is None or size <= section.characters:
            continue
        keys = "".join(f"\n  {match[1]}: {len(line.rstrip())}" for line in body if (match := RULE_PATTERN.match(line)))
        refusals.append(f"{name} would be {size} characters, over {section.characters}: {section.hint}{keys}")
    if refusals:
        raise PlanError("\n".join(refusals))


def _log_line(day: str, rule: str | None, drops: list[str], line: str) -> str:
    dropped = ", ".join(f"[{key}]" for key in drops)
    if rule is not None:
        replaced = f" replaces {dropped}" if drops else ""
        return f"- {day} [{rule}]{replaced}: {line}"
    if drops:
        return f"- {day} {dropped} dropped: {line}"
    return f"- {day}: {line}"


def _append_log(path: Path, plan_name: str, entries: list[str]) -> None:
    current = _read(path) if path.exists() else f"# Decisions: {plan_name}\n\n"
    if current and not current.endswith("\n"):
        current += "\n"
    _store(path, current + "".join(f"{entry}\n" for entry in entries))


def cmd_decide(scope: Scope, text: str, name: str | None, rule: str | None, drops: list[str]) -> str:
    line = text.strip()
    if not line:
        raise PlanError("decision is empty")
    if "\n" in line:
        raise PlanError("decision must be one line")
    drops = list(dict.fromkeys(drops))
    keys = drops if rule is None else [rule, *drops]
    for key in keys:
        check_key(key)
    if rule in drops:
        raise PlanError(f"--drop {rule} names the rule being set: setting a key again already replaces it, "
                        "so leave that --drop out")
    if rule is not None and len(line) > RULE_LIMIT:
        raise PlanError(f"rule is {len(line)} characters, over {RULE_LIMIT}: keep the rule and its reason, "
                        "and put the detail in a file of the plan folder that the rule names")
    plan_name, path = _plan_md(scope, name)
    log = path.parent / "decisions.md"
    migrated, old_text = _take_decisions(_read(path))
    anchor = _in_force_anchor(old_text)
    plan_text = old_text
    for key in drops:
        plan_text = _section_edit(plan_text, "## In force", _without_rule(key), anchor)
    if rule is not None:
        plan_text = _section_edit(plan_text, "## In force", _with_rule(rule, f"- **{rule}**: {line}"), anchor)
        _check_limits(plan_text)
    entries = [*(migrated or []), _log_line(today(), rule, drops, line)]
    _append_log(log, plan_name, entries)
    output = f"{log.resolve()}\n"
    writes_plan = migrated is not None or bool(keys)
    if writes_plan:
        _store(path, plan_text)
        output += f"{path.resolve()}\n"
    if migrated is not None:
        output += (
            f"moved {len(migrated)} decision(s) to decisions.md; plan.md now keeps only In force: "
            "set each one that still binds the run with bkf plan decide --rule <key>\n"
        )
    if writes_plan:
        output += _size_note(plan_text)
    return output


def _new_section_body(text: str, what: str) -> list[str]:
    if not text.strip():
        raise PlanError(f"{what} is empty")
    body = _clean(text.strip().split("\n"))
    heading_line = next((line for line in body if line.startswith("## ")), None)
    if heading_line is not None:
        raise PlanError(f"{what} has the line {heading_line!r}, which would start a new section of plan.md: "
                        "write it without the ##")
    return body


def _models_body(plan_text: str) -> list[str] | None:
    lines = plan_text.splitlines(keepends=True)
    span = _section_span(lines, "## Models")
    return None if span is None else _clean(lines[span[0] + 1:span[1]])


def _parse_models(body: list[str]) -> dict[str, tuple[str, str] | str] | None:
    lines = [line.strip() for line in body if line.strip()]
    if not lines or lines[0].startswith("_"):
        return None
    models: dict[str, tuple[str, str] | str] = {}
    for line in lines:
        level = LEVEL_LINE.fullmatch(line)
        if level is not None and level[1] != bkf_models.COORDINATOR:
            models[level[1]] = level[2]
            continue
        match = MODELS_LINE.fullmatch(line)
        if match is None or level is not None:
            raise PlanError(f"the Models line {line!r} is not {MODELS_FORMAT}: write them with bkf plan models")
        models[match[1]] = (match[2], match[3])
    models.setdefault(bkf_models.COORDINATOR, bkf_models.COORDINATOR)
    return models


def _resolved(choice: tuple[str, str] | str, path: Path) -> tuple[str, str]:
    return bkf_settings.read(path).models.agreed(choice) if isinstance(choice, str) else choice


def models_of(plan_text: str) -> dict[str, tuple[str, str] | str] | None:
    return _parse_models(_models_body(plan_text) or [])


def coordinator_of(plan_text: str, models_path: Path) -> tuple[str, str] | None:
    models = models_of(plan_text)
    return None if models is None else _resolved(models[bkf_models.COORDINATOR], models_path)


def unit_models(plan_md: Path, unit: str, models_path: Path, agent: str) -> tuple[str, str]:
    plan_name = plan_md.parent.name
    models = models_of(_read(plan_md)) if plan_md.is_file() else None
    if models is None:
        raise PlanError(f"plan {plan_name} has no models: record them with "
                        f'bkf plan models {plan_name} "lines", as bkf models says, then launch again')
    chosen = models.get(unit) or models.get("default")
    if chosen is None:
        raise PlanError(f"Models of plan {plan_name} has no line for {unit} and no default line: "
                        f'record it with bkf plan models {plan_name} "lines", as bkf models says')
    if isinstance(chosen, str) and agent != "claude":
        raise PlanError(f"{unit} has the level {chosen}, and levels name Claude models: give it the {agent} model the "
                        f'user chose with bkf plan models {plan_name} "lines"')
    return _resolved(chosen, models_path)


def _refuse_new_levels(models: dict[str, tuple[str, str] | str], before: str, path: Path) -> None:
    if bkf_settings.read(path).models.on:
        return
    try:
        known = models_of(before) or {}
    except PlanError:
        known = {}
    new = [name for name, choice in models.items() if isinstance(choice, str) and known.get(name) != choice]
    if new:
        raise PlanError(f"bkf models says ask, so {', '.join(new)} cannot follow it: propose a model and effort to the "
                        "user, then write the ones they choose, the coordinator's included")


def cmd_models(scope: Scope, text: str, name: str | None) -> str:
    body = _new_section_body(text, "models")
    models = _parse_models(body)
    if models is None:
        raise PlanError(f"models must be {MODELS_FORMAT}")
    coordinator = models[bkf_models.COORDINATOR]
    problem = None if isinstance(coordinator, str) else agent_models.claude_problem(*coordinator)
    if problem is not None:
        raise PlanError(f"coordinator: {problem}")
    plan_name, path = _plan_md(scope, name)
    plan_text = _read(path)
    _refuse_new_levels(models, plan_text, scope.models)
    lines = plan_text.splitlines(keepends=True)
    anchor = "## In force" if _section_span(lines, "## In force") is not None else _in_force_anchor(plan_text)
    new_text = _section_edit(plan_text, "## Models", lambda old: body, before=anchor)
    _check_limits(new_text)
    _store(path, new_text)
    log = path.parent / "decisions.md"
    summary = " / ".join(line.strip() for line in body if line.strip())
    _append_log(log, plan_name, [f"- {today()} [models]: {summary}"])
    return f"{log.resolve()}\n{path.resolve()}\n" + _size_note(new_text)


def _write_resume(path: Path, text: str) -> str:
    body = _new_section_body(text, "resume")
    plan_text = _section_edit(_read(path), "## Resume", lambda old: body, before=None)
    _check_limits(plan_text)
    _store(path, plan_text)
    return f"{path.resolve()}\n" + _size_note(plan_text)


def cmd_resume(scope: Scope, text: str, name: str | None) -> str:
    return _write_resume(_plan_md(scope, name)[1], text)


def cmd_close_wave(scope: Scope, delivered: str, resume: str, name: str | None,
                   environ: Mapping[str, str]) -> str:
    line = delivered.strip()
    if not line or "\n" in line:
        raise PlanError("what the wave delivered must be one line")
    found_name, path = _plan_md(scope, name)
    still_open = ", ".join(unit["name"] for unit in open_units(path.parent / "units"))
    if still_open and not _works_ahead(scope):
        raise PlanError(f"unit(s) {still_open} are begun and neither done nor discarded: integrate them, "
                        "or drop them with bkf unit discard, then close the wave")
    unsettled = unsettled_wave(path.parent / "units")
    without_green = ""
    if unsettled is not None and _works_ahead(scope):
        without_green = f"{unsettled[0].name} closed without a green gate: {unsettled[1].value}"
    output = _write_resume(path, resume)
    log = path.parent / "decisions.md"
    _append_log(log, found_name, [_log_line(today(), None, [], f"wave closed: {line}" +
                                                (f" ({without_green})" if without_green else ""))])
    output = f"{log.resolve()}\n" + output + (f"{without_green}\n" if without_green else "")
    if still_open:
        (path.parent / WAVE_CLOSED_FILE).unlink(missing_ok=True)
        return output + (f"still open: {still_open}; a handoff waits for a close with none open\n")
    bkf_store.write_atomic(path.parent / WAVE_CLOSED_FILE, f"{today()}\n")
    tokens = context_hook.session_tokens(environ.get(context_hook.SESSION_ENV, ""),
                                         Path(environ.get("HOME") or Path.home()))
    if tokens is not None and tokens > HANDOFF_CONTEXT_TOKENS:
        output += (f"next: bkf plan handoff {found_name}: run it now, unless the user asked you to stop at this "
                   f"point; this session holds {tokens} tokens of context and a fresh coordinator starts from "
                   "plan.md and Resume\n")
    return output


def cmd_settle(scope: Scope, key: str, text: str, name: str | None, left: bool) -> str:
    plan = find_plan(scope, name)[2]
    try:
        path = plan_causes.settle(plan, key, text, left=left)
    except plan_causes.CauseError as error:
        raise PlanError(str(error)) from error
    still_open = ", ".join(finding.key for finding in plan_causes.open_findings(plan))
    return f"{path.resolve()}\nopen: {still_open or 'none'}\n"


def unit_left(plan: Path) -> bool:
    reports = [unit_report(plan / "units" / name) for name in planned_units(plan)]
    return any(not is_done(report) and not report["discarded"] for report in reports)


def landing_refusal(plan: Path) -> str | None:
    return plan_causes.refusal(plan, units_left=unit_left(plan))


def coordinated_plans(scope: Scope) -> list[Path]:
    return [path for _, state, path in plans(scope) if state == "running" and _coordinated_here(scope, path)]


def cmd_status(scope: Scope, name: str | None, as_json: bool) -> str:
    name, state, path = find_plan(scope, name)
    plan_text_path = path / "plan.md"
    plan_text = plan_text_path.read_text(encoding="utf-8") if plan_text_path.is_file() else None
    units = [unit_report(unit) for unit in unit_folders(path / "units")]
    resume = resume_of(plan_text) if plan_text is not None else None
    stale = _stale_unit(path)
    unsettled = unsettled_wave(path / "units")
    if as_json:
        report = {"name": name, "state": state, "path": str(path.resolve()), "units": units, "resume": resume,
                  "plan_stale": stale is not None,
                  "unsettled_wave": unsettled and {"name": unsettled[0].name, "state": unsettled[1].value}}
        return json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    lines = [f"plan {name} ({state}) {path.resolve()}"]
    lines.extend(unit_line(unit) for unit in units if not is_done(unit) and not unit["discarded"])
    done = sum(1 for unit in units if is_done(unit))
    discarded = sum(1 for unit in units if unit["discarded"] and not is_done(unit))
    if done:
        lines.append(f"  done: {done} units (bkf plan status --json lists every unit)")
    if discarded:
        lines.append(f"  discarded: {discarded} units")
    if unsettled is not None:
        lines.append(f"  last wave {unsettled[0].name}: {unsettled[1].value}")
    if plan_text is None:
        lines.append("no plan.md")
    elif resume is not None:
        lines.extend(["", "Resume:", resume])
    if stale is not None:
        lines.append(f"warning: plan.md is older than the last unit change ({stale}); "
                     "update it with bkf plan resume")
    refusal = landing_refusal(path) if unsettled is None else None
    if refusal is not None:
        lines.append(f"before it lands: {refusal}")
    if unsettled is not None and _works_ahead(scope):
        wave, wave_found = unsettled
        lines.append(f"next: for {wave.name}, " + step_ahead(wave.resolve(), wave_found, path.resolve() / "briefs"))
    return "\n".join(lines) + "\n"


def _now() -> float:
    return time.time()


def _coordinated_here(scope: Scope, plan: Path) -> bool:
    try:
        return (plan / COORDINATOR_FILE).read_text(encoding="utf-8").strip() == str(scope.checkout)
    except OSError:
        return False


def _last_change(plan: Path) -> float:
    times = [changed for unit in unit_folders(plan / "units") for changed in _change_times(unit)]
    plan_md = plan / "plan.md"
    if plan_md.is_file():
        times.append(plan_md.stat().st_mtime)
    return max(times, default=0.0)


def find_coordinated_plan(scope: Scope, name: str | None) -> tuple[str, Path]:
    if name is not None:
        found_name, _, path = find_plan(scope, name)
        return found_name, path
    mine = [(plan_name, path) for plan_name, _, path in plans(scope) if _coordinated_here(scope, path)]
    if not mine:
        raise PlanError(f"no plan is coordinated from {scope.checkout}; name one")
    return max(mine, key=lambda item: _last_change(item[1]))


def planned_units(plan: Path) -> list[str]:
    briefs = plan / "briefs"
    if not briefs.is_dir():
        return []
    names = sorted(child.stem for child in briefs.iterdir() if child.is_file() and child.suffix == ".md")
    return [name for name in names if not is_wave_unit(plan / "units" / name)]


def progress_of(plan: Path, now: float) -> dict[str, Any]:
    done = 0
    discarded = 0
    running: list[tuple[str, int]] = []
    names = planned_units(plan)
    for name in names:
        unit = plan / "units" / name
        report = unit_report(unit)
        if is_done(report):
            done += 1
        elif report["discarded"]:
            discarded += 1
        elif report["begun"] and report["verdict"] != "pass":
            running.append((name, max(0, int((now - (unit / "base").stat().st_mtime) // 60))))
    total = len(names) - discarded
    return {"done": done, "total": total, "percent": done * 100 // total if total else 0, "running": running,
            "discarded": discarded}


def _long_duration(minutes: int) -> str:
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60:02d} min"


def _clip(text: str, room: int) -> str:
    return text if len(text) <= room else text[:max(room - 1, 0)] + "…"


def progress_text(name: str, progress: dict[str, Any]) -> str:
    discarded = f"; {progress['discarded']} discarded" if progress["discarded"] else ""
    lines = [f"{name}: {progress['percent']}% ({progress['done']} of {progress['total']} units{discarded})"]
    if progress["running"]:
        lines.append("running: " + ", ".join(f"{unit} {_long_duration(minutes)}"
                                             for unit, minutes in progress["running"]))
    return "\n".join(lines) + "\n"


def progress_line(name: str, progress: dict[str, Any]) -> str:
    count = f" {progress['done']}/{progress['total']}"
    return _clip(name, LINE_WIDTH - len(count)) + count


def cmd_progress(scope: Scope, name: str | None, line: bool) -> str:
    plan_name, path = find_coordinated_plan(scope, name)
    progress = progress_of(path, _now())
    if line:
        return progress_line(plan_name, progress) + "\n"
    return progress_text(plan_name, progress)


def progress_line_or_nothing(environ: Mapping[str, str], cwd: Path, name: str | None, option: str | None) -> str:
    try:
        scope = scope_for(environ, cwd)
        return cmd_progress(scope, named_plan(scope, name, option), True)
    except Exception:
        return ""


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None,
         cwd: Path | None = None) -> int:
    args = parse_arguments(list(sys.argv[1:] if argv is None else argv))
    environ = os.environ if environ is None else environ
    cwd = Path.cwd() if cwd is None else cwd
    if args.command == "progress" and args.line:
        sys.stdout.write(progress_line_or_nothing(environ, cwd, args.name, args.plan))
        return 0
    try:
        scope = scope_for(environ, cwd)
        name, texts = None, []
        if args.command in TEXT_SHAPES:
            name, texts = plan_and_texts(scope, args.command, args.words, args.text_count, args.plan)
        elif args.command not in ("new", "list"):
            name = named_plan(scope, args.name, args.plan)
        if args.command == "new":
            output = cmd_new(scope, args.name)
        elif args.command == "approve":
            chosen = None
            if not args.here:
                check_briefed(scope, name)
                chosen = capped_coordinator(name, approve_model(scope, name, args.model, args.effort), environ)
            sys.stdout.write(cmd_approve(scope, name, args.no_review))
            sys.stdout.flush()
            if chosen is None:
                print(f"this session coordinates plan {name}; start with bkf plan status {name}")
                return 0
            return hand_off(scope, name, *chosen, stay=args.stay, retry="bkf plan approve")
        elif args.command == "handoff":
            return cmd_handoff(scope, name, environ)
        elif args.command == "list":
            output = cmd_list(scope)
        elif args.command == "decide":
            output = cmd_decide(scope, *texts, name, args.rule, args.drop)
            if args.no_cause_review:
                (find_plan(scope, name)[2] / plan_causes.DUE_FILE).unlink(missing_ok=True)
        elif args.command == "resume":
            output = cmd_resume(scope, *texts, name)
        elif args.command == "close-wave":
            output = cmd_close_wave(scope, *texts, name, environ)
        elif args.command == "models":
            output = cmd_models(scope, *texts, name)
        elif args.command == "progress":
            output = cmd_progress(scope, name, False)
        elif args.command == "settle":
            output = cmd_settle(scope, *texts, name, args.left)
        else:
            output = cmd_status(scope, name, args.json)
    except SeveralPlans as error:
        print(f"bkf plan: {error}; name one: {shape(args.command)}", file=sys.stderr)
        return 1
    except (PlanError, bkf_models.ModelsError, bkf_settings.SettingsError, OSError) as error:
        print(f"bkf plan: {error}", file=sys.stderr)
        return 1
    sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
