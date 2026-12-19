"""Create, approve, list and report the plan folders of agentic-work runs.

A pending plan waits under the pending root and a running one under the runs root, each below its repository's
folder name. The coordinator uses this command so it never builds these paths by hand. `status` and `progress` read
the folders only: they never run git or a gate. `status` is the agent's view of a plan, `progress` the user's. `decide` appends to the decision log, decisions.md, and sets or drops the rules
in force in the In force section of plan.md; `resume` writes the Resume section of plan.md and `models` the Models section.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import bkf_launch
import bkf_store
import context_hook
from unit_wave import is_wave_unit


PENDING_ENV = "BKF_PLAN_PENDING_DIR"
RUNS_ENV = "BKF_PLAN_RUNS_DIR"
NAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]*")
NUMBERED_PATTERN = re.compile(r"[0-9]+")
COORDINATOR_FILE = "coordinator"
LINE_WIDTH = 60
RULE_LIMIT = 600
HANDOFF_CONTEXT_TOKENS = 150_000
PLAN_NOTE_THRESHOLD = 20000
RULE_PATTERN = re.compile(rf"- \*\*({NAME_PATTERN.pattern})\*\*:")
COORDINATOR_PATTERN = re.compile(r"coordinator: (\S+)(?: (\S+))?")
PLAN_TEMPLATE = """# Plan: {name}

## Goal

_What the plan achieves, in one or two sentences._

## Done when

_The checks that show the goal is met._

## Models

_The models the user chose for this run, written with bkf plan models: the first line is coordinator: <model> [<effort>], then the models of the units. bkf unit launch refuses a unit of this plan while this section is empty. At most {limits[Models]} characters._

## In force

_Decisions, accepted limits and delivered facts that bind the rest of the run, one entry per key, a rule and its reason, written with bkf plan decide --rule, with the detail in a file of the plan folder. A rule that replaces another drops it in the same call. A rule has at most {rule_limit} characters and the section {limits[In force]}. The dated log of every decision is decisions.md._

## Waves

_The waves still to run and which units run together; a closed wave keeps one line, what it delivered; at most {limits[Waves]} characters._

## Gate lines

_The gate command of each unit, copied from its brief._

## Resume

_Where the run is, the next step and the files a new session reads beyond plan.md; replaced at each wave, never added to; at most {limits[Resume]} characters._
"""


class PlanError(Exception):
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
    "Models": SectionLimit(600, "Models holds only the models the user chose: the coordinator line and the "
                                "models of the units"),
}


@dataclass(frozen=True)
class Scope:
    pending: Path
    runs: Path
    repo: str
    checkout: Path

    def folder(self, state: str, name: str) -> Path:
        root = self.pending if state == "pending" else self.runs
        return root / self.repo / name


def build_parser() -> argparse.ArgumentParser:
    limits = ", ".join(f"{name} {section.characters}" for name, section in SECTION_LIMITS.items())
    refused_over_limit = ("refused, with nothing written, while a limited section of plan.md is over its limit in "
                          f"characters: {limits}")
    parser = argparse.ArgumentParser(prog="bkf plan", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser(
        "new", help="create a pending plan folder",
        description="Create the plan folder under the pending root, with a plan.md template, briefs/ and units/. "
                    "It stays pending until bkf plan approve.")
    new.add_argument("name")
    approve = commands.add_parser(
        "approve", help="move a pending plan to running and hand it to a new coordinator session",
        description="Move the plan to the running root and open its coordinator in a new session, whose first "
                    "message says the plan is approved and to start with bkf plan status. This session closes "
                    "unless --stay. With --here no session opens: this session coordinates the plan, for a "
                    "coordinator whose own brief already approved it.")
    approve.add_argument("name")
    approve.add_argument("--model", metavar="M",
                         help="the new coordinator's model; without it, the coordinator line of the Models "
                              "section")
    approve.add_argument("--effort", metavar="E", help="the new coordinator's effort")
    approve.add_argument("--stay", action="store_true", help="keep this session open after the handoff")
    approve.add_argument("--here", action="store_true",
                         help="open no session: this session goes on coordinating the plan")
    handoff = commands.add_parser(
        "handoff", help="hand a running plan to a fresh coordinator session",
        description="Open the next coordinator of a running plan in a new session, with the coordinator line of its "
                    "Models section, and close this session. It refuses a stale Resume: write it with bkf plan "
                    "resume first.")
    handoff.add_argument("name", nargs="?")
    commands.add_parser("list", help="list the plans of this repository")
    status = commands.add_parser(
        "status", help="report one plan",
        description="Report a plan: the state of each unit not done, read from the unit folders, the number of "
                    "done units, which are counted and not listed, and the Resume section of plan.md. It never "
                    "runs git or a gate.")
    status.add_argument("name", nargs="?")
    status.add_argument("--json", action="store_true", help="print the report as JSON")
    progress = commands.add_parser(
        "progress", help="show the user how far a plan is",
        description="The user's view of a plan: the percent of its units done and what runs, for how long. "
                    "Without a name it takes the plan coordinated from this checkout, the newest if several. "
                    "bkf plan status is the agent's view. It never runs git or a gate.")
    progress.add_argument("name", nargs="?")
    progress.add_argument("--line", action="store_true",
                          help="print one short line for a status line, the plan's name and its units done of "
                               "planned; it prints nothing, and exits 0, when there is no plan or it cannot be read")
    decide = commands.add_parser(
        "decide", help="log a decision, and set or drop a rule in force",
        description="Append the decision, dated, to decisions.md. --rule KEY also sets KEY's entry in the In force "
                    "section of plan.md, replacing the old one; --drop KEY removes one. --drop is repeatable and "
                    "combines with --rule, so a rule replaces the ones it supersedes in one call. A rule's text is "
                    f"at most {RULE_LIMIT} characters. A --rule call is {refused_over_limit}.")
    decide.add_argument("text")
    decide.add_argument("--plan", metavar="NAME")
    decide.add_argument("--rule", metavar="KEY", help="set the rule KEY in the In force section")
    decide.add_argument("--drop", metavar="KEY", action="append", default=[],
                        help="remove the rule KEY from the In force section; repeatable")
    resume_parser = commands.add_parser(
        "resume", help="replace the Resume section of plan.md",
        description="Replace the Resume section of plan.md with the text given. The call is "
                    f"{refused_over_limit}.")
    resume_parser.add_argument("text")
    resume_parser.add_argument("--plan", metavar="NAME")
    models_parser = commands.add_parser(
        "models", help="set the Models section of plan.md",
        description="Replace the Models section of plan.md with the models the user chose: the first line is "
                    "coordinator: <model> [<effort>], then the models of the units. The choice is logged to "
                    f"decisions.md. The call is {refused_over_limit}.")
    models_parser.add_argument("text")
    models_parser.add_argument("--plan", metavar="NAME")
    return parser


def scope_for(environ: Mapping[str, str], cwd: Path) -> Scope:
    layout = bkf_store.checkout_layout(cwd)
    if layout is None:
        raise PlanError("not inside a git repository")
    checkout, root = layout
    pending = Path(environ.get(PENDING_ENV) or Path.home() / ".plan-runs-pending")
    runs = Path(environ.get(RUNS_ENV) or Path.home() / ".plan-runs")
    return Scope(pending=pending, runs=runs, repo=Path(root).name, checkout=Path(checkout))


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


def unit_folders(plan: Path) -> list[Path]:
    units = plan / "units"
    if not units.is_dir():
        return []
    return sorted(child for child in units.iterdir() if child.is_dir())


def _write_coordinator(scope: Scope, plan: Path) -> None:
    (plan / COORDINATOR_FILE).write_text(f"{scope.checkout}\n", encoding="utf-8")


def cmd_new(scope: Scope, name: str) -> str:
    check_name(name)
    for state in ("pending", "running"):
        if scope.folder(state, name).exists():
            raise PlanError(f"plan {name} already exists for {scope.repo} ({state})")
    path = scope.folder("pending", name)
    (path / "briefs").mkdir(parents=True)
    (path / "units").mkdir()
    limits = {heading: section.characters for heading, section in SECTION_LIMITS.items()}
    template = PLAN_TEMPLATE.format(name=name, rule_limit=RULE_LIMIT, limits=limits)
    (path / "plan.md").write_text(template, encoding="utf-8")
    _write_coordinator(scope, path)
    return (f"{path.resolve()}\n"
            f"next: write plan.md and the briefs, ask the user to approve the start checkpoint and to choose "
            f"the models, record them with bkf plan models --plan {name}, then bkf plan approve {name}\n")


def cmd_approve(scope: Scope, name: str) -> str:
    check_name(name)
    source = scope.folder("pending", name)
    target = scope.folder("running", name)
    if not source.is_dir():
        if target.is_dir():
            _write_coordinator(scope, target)
            return f"{target.resolve()}\n"
        raise PlanError(f"no pending plan {name} for {scope.repo}")
    if target.exists() or target.is_symlink():
        raise PlanError(f"plan {name} is already running for {scope.repo}")
    for unit in unit_folders(source):
        if (unit / "worktree-checkout").exists():
            raise PlanError(f"unit {unit.name} has a worktree-checkout, so the plan cannot move")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(target))
    _write_coordinator(scope, target)
    return f"{target.resolve()}\n"


def approve_model(scope: Scope, name: str, model: str | None, effort: str | None) -> tuple[str, str | None]:
    check_name(name)
    if model is not None:
        return model, effort
    plan_mds = [scope.folder(state, name) / "plan.md" for state in ("pending", "running")]
    plan_md = next((path for path in plan_mds if path.is_file()), None)
    coordinator = coordinator_of(_read(plan_md)) if plan_md is not None else None
    if coordinator is None:
        raise PlanError("--model is required, or a coordinator line in the plan's Models section (bkf plan models)")
    chosen, chosen_effort = coordinator
    return chosen, effort if effort is not None else chosen_effort


def coordinator_prompt(name: str) -> str:
    return (f"Coordinate plan {name} with the agentic-work skill: the user already approved it. "
            f"Start with `bkf plan status {name}`, then launch the next wave.\n")


def hand_off(scope: Scope, name: str, model: str, effort: str | None, *, stay: bool, retry: str) -> int:
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", prefix="bkf-plan-", suffix=".md",
                                     delete=False) as handle:
        handle.write(coordinator_prompt(name))
    arguments = ["claude", "--dir", str(scope.checkout), "--prompt-file", handle.name,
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


def cmd_handoff(scope: Scope, name: str | None) -> int:
    name, path = find_coordinated_plan(scope, name)
    if path != scope.folder("running", name):
        raise PlanError(f"plan {name} is not running: bkf plan approve hands a pending plan off")
    stale = _stale_unit(path)
    if stale is not None:
        raise PlanError(f"plan.md is older than the last change of unit {stale}: "
                        "write Resume with bkf plan resume first, at the end of the wave")
    plan_md = path / "plan.md"
    coordinator = coordinator_of(_read(plan_md)) if plan_md.is_file() else None
    if coordinator is None:
        raise PlanError(f"plan {name} has no coordinator line in Models: "
                        "ask the user and record it with bkf plan models")
    model, effort = coordinator
    return hand_off(scope, name, model, effort, stay=False, retry="bkf plan handoff")


def cmd_list(scope: Scope) -> str:
    lines = []
    for name, state, path in plans(scope):
        count = len(unit_folders(path))
        lines.append(f"{name}  {state}  {count} unit(s)  {path.resolve()}")
    return "".join(f"{line}\n" for line in lines)


def _latest_round(unit: Path) -> tuple[int, Path | None]:
    best: tuple[int, Path | None] = (0, None)
    rounds = unit / "rounds"
    if not rounds.is_dir():
        return best
    for child in rounds.iterdir():
        if child.is_dir() and NUMBERED_PATTERN.fullmatch(child.name) and int(child.name) > best[0]:
            best = (int(child.name), child)
    return best


def _receipt(unit: Path) -> str | None:
    try:
        data = json.loads((unit / "receipt" / "receipt.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    red = data.get("red") if isinstance(data, dict) else None
    if isinstance(red, bool) or not isinstance(red, int):
        return None
    if red == 0:
        return "pass"
    if red > 0:
        return "fail"
    return None


def _verdict(round_folder: Path | None) -> str | None:
    if round_folder is None:
        return None
    try:
        text = (round_folder / "verdict").read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None
    return text or None


def _has_text(path: Path) -> bool:
    try:
        return bool(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False


def unit_report(unit: Path) -> dict[str, Any]:
    round_number, round_folder = _latest_round(unit)
    return {
        "name": unit.name,
        "begun": (unit / "base").exists(),
        "worktree": (unit / "worktree-checkout").exists(),
        "receipt": _receipt(unit),
        "round": round_number,
        "verdict": _verdict(round_folder),
        "integrated": (unit / "pre-integration").exists(),
        "conflicts": _has_text(unit / "conflicts.txt"),
    }


def _change_times(unit: Path) -> list[float]:
    times = []
    integration = unit / "pre-integration"
    if integration.exists():
        times.append(integration.stat().st_mtime)
    if not (unit / "worktree-checkout").exists():
        _, round_folder = _latest_round(unit)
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
    for unit in unit_folders(plan):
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
    return f"  {unit['name']}: " + ", ".join(parts)


def find_plan(scope: Scope, name: str | None) -> tuple[str, str, Path]:
    if name is None:
        found = plans(scope)
        if not found:
            raise PlanError(f"no plan for {scope.repo}")
        if len(found) > 1:
            raise PlanError(f"several plans for {scope.repo}: " + ", ".join(item[0] for item in found))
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


def _coordinator_match(body: list[str]) -> re.Match[str] | None:
    return COORDINATOR_PATTERN.fullmatch(body[0].strip()) if body else None


def coordinator_of(plan_text: str) -> tuple[str, str | None] | None:
    match = _coordinator_match(_models_body(plan_text) or [])
    return None if match is None else (match[1], match[2])


def plan_has_models(plan_md: Path) -> bool:
    return plan_md.is_file() and bool(_models_body(_read(plan_md)))


def cmd_models(scope: Scope, text: str, name: str | None) -> str:
    body = _new_section_body(text, "models")
    if _coordinator_match(body) is None:
        raise PlanError("the first line of models must be coordinator: <model> [<effort>], "
                        "the coordinator model the user chose")
    plan_name, path = _plan_md(scope, name)
    plan_text = _read(path)
    lines = plan_text.splitlines(keepends=True)
    anchor = "## In force" if _section_span(lines, "## In force") is not None else _in_force_anchor(plan_text)
    new_text = _section_edit(plan_text, "## Models", lambda old: body, before=anchor)
    _check_limits(new_text)
    _store(path, new_text)
    log = path.parent / "decisions.md"
    summary = " / ".join(line.strip() for line in body if line.strip())
    _append_log(log, plan_name, [f"- {today()} [models]: {summary}"])
    return f"{log.resolve()}\n{path.resolve()}\n" + _size_note(new_text)


def cmd_resume(scope: Scope, text: str, name: str | None, environ: Mapping[str, str]) -> str:
    body = _new_section_body(text, "resume")
    found_name, path = _plan_md(scope, name)
    plan_text = _section_edit(_read(path), "## Resume", lambda old: body, before=None)
    _check_limits(plan_text)
    _store(path, plan_text)
    output = f"{path.resolve()}\n" + _size_note(plan_text)
    tokens = context_hook.session_tokens(environ.get(context_hook.SESSION_ENV, ""),
                                         Path(environ.get("HOME") or Path.home()))
    if tokens is not None and tokens > HANDOFF_CONTEXT_TOKENS:
        output += (f"next: bkf plan handoff {found_name} (this session holds {tokens} tokens of context; "
                   "a fresh coordinator starts from plan.md and Resume)\n")
    return output


def cmd_status(scope: Scope, name: str | None, as_json: bool) -> str:
    name, state, path = find_plan(scope, name)
    plan_text_path = path / "plan.md"
    plan_text = plan_text_path.read_text(encoding="utf-8") if plan_text_path.is_file() else None
    units = [unit_report(unit) for unit in unit_folders(path)]
    resume = resume_of(plan_text) if plan_text is not None else None
    stale = _stale_unit(path)
    if as_json:
        report = {"name": name, "state": state, "path": str(path.resolve()), "units": units, "resume": resume,
                  "plan_stale": stale is not None}
        return json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    lines = [f"plan {name} ({state}) {path.resolve()}"]
    open_units = [unit for unit in units if not is_done(unit)]
    lines.extend(unit_line(unit) for unit in open_units)
    done = len(units) - len(open_units)
    if done:
        lines.append(f"  done: {done} units (bkf plan status --json lists every unit)")
    if plan_text is None:
        lines.append("no plan.md")
    elif resume is not None:
        lines.extend(["", "Resume:", resume])
    if stale is not None:
        lines.append(f"warning: plan.md is older than the last unit change ({stale}); "
                     "update it with bkf plan resume")
    return "\n".join(lines) + "\n"


def _now() -> float:
    return time.time()


def _coordinated_here(scope: Scope, plan: Path) -> bool:
    try:
        return (plan / COORDINATOR_FILE).read_text(encoding="utf-8").strip() == str(scope.checkout)
    except OSError:
        return False


def _last_change(plan: Path) -> float:
    times = [changed for unit in unit_folders(plan) for changed in _change_times(unit)]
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


def is_done(unit: dict[str, Any]) -> bool:
    return unit["integrated"] or (unit["verdict"] == "pass" and not unit["worktree"])


def progress_of(plan: Path, now: float) -> dict[str, Any]:
    done = 0
    running: list[tuple[str, int]] = []
    names = planned_units(plan)
    for name in names:
        unit = plan / "units" / name
        report = unit_report(unit)
        if is_done(report):
            done += 1
        elif report["begun"] and report["verdict"] != "pass":
            running.append((name, max(0, int((now - (unit / "base").stat().st_mtime) // 60))))
    total = len(names)
    return {"done": done, "total": total, "percent": done * 100 // total if total else 0, "running": running}


def _long_duration(minutes: int) -> str:
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60:02d} min"


def _clip(text: str, room: int) -> str:
    return text if len(text) <= room else text[:max(room - 1, 0)] + "…"


def progress_text(name: str, progress: dict[str, Any]) -> str:
    lines = [f"{name}: {progress['percent']}% ({progress['done']} of {progress['total']} units)"]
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


def progress_line_or_nothing(environ: Mapping[str, str], cwd: Path, name: str | None) -> str:
    try:
        return cmd_progress(scope_for(environ, cwd), name, True)
    except Exception:
        return ""


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None,
         cwd: Path | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "approve":
        if args.here and (args.model or args.effort or args.stay):
            parser.error("--here opens no session, so it takes no --model, --effort or --stay")
    environ = os.environ if environ is None else environ
    cwd = Path.cwd() if cwd is None else cwd
    if args.command == "progress" and args.line:
        sys.stdout.write(progress_line_or_nothing(environ, cwd, args.name))
        return 0
    try:
        scope = scope_for(environ, cwd)
        if args.command == "new":
            output = cmd_new(scope, args.name)
        elif args.command == "approve":
            chosen = None if args.here else approve_model(scope, args.name, args.model, args.effort)
            sys.stdout.write(cmd_approve(scope, args.name))
            sys.stdout.flush()
            if chosen is None:
                print(f"this session coordinates plan {args.name}; start with bkf plan status {args.name}")
                return 0
            return hand_off(scope, args.name, *chosen, stay=args.stay, retry="bkf plan approve")
        elif args.command == "handoff":
            return cmd_handoff(scope, args.name)
        elif args.command == "list":
            output = cmd_list(scope)
        elif args.command == "decide":
            output = cmd_decide(scope, args.text, args.plan, args.rule, args.drop)
        elif args.command == "resume":
            output = cmd_resume(scope, args.text, args.plan, environ)
        elif args.command == "models":
            output = cmd_models(scope, args.text, args.plan)
        elif args.command == "progress":
            output = cmd_progress(scope, args.name, False)
        else:
            output = cmd_status(scope, args.name, args.json)
    except (PlanError, OSError) as error:
        print(f"bkf plan: {error}", file=sys.stderr)
        return 1
    sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
