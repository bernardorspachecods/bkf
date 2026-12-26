from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import NamedTuple

import bkf_check
import insights_sessions
from insights_area import (Area, Measure, Number, Scope, Unit, Window, median, pair, section, share, short_names,
                           shown, table, tally, total)

LEVELS = ("fast", "full")
BY_NAME = "steps"
LONG_WAIT = 30
NOT_A_FAILURE = (bkf_check.PASSED, bkf_check.EDITED)
FULL_LOAD = 1
DAY = timedelta(days=1)
DAY_RUNS = 3
RECENT = 2 * DAY
RECENT_RUNS = 5
SLOWER_RATIO = 1.4
SLOWER_SECONDS = 15
SLOWER_TITLE = "Steps that got slower"
SLOWER_NOTE = "Only runs that passed on this machine while it had CPU to spare are compared, so a busy day is not the cause."


class StepRun(NamedTuple):
    project: str
    ts: str
    step: str
    seconds: float
    status: str | None
    waited: float | None
    mode: str | None
    cores: int | None
    load: float | None
    machine: str | None


class Comparison(NamedTuple):
    run: StepRun
    best_day: str
    best: float
    now: float

    @property
    def lost(self) -> float:
        return self.now - self.best

    @property
    def slower(self) -> bool:
        return self.now >= self.best * SLOWER_RATIO and self.lost >= SLOWER_SECONDS


class SlowerSteps(NamedTuple):
    rows: list[Comparison]
    compared: int


class CheckRun(NamedTuple):
    project: str
    ts: str
    level: str
    seconds: float


@dataclass(frozen=True)
class History:
    steps: tuple[StepRun, ...]
    checks: tuple[CheckRun, ...]

    def of(self, project: str) -> History:
        return History(tuple(s for s in self.steps if s.project == project),
                       tuple(c for c in self.checks if c.project == project))

    def level(self, level: str) -> Measure:
        return median([check.seconds for check in self.checks if check.level == level])

    def spent(self) -> Measure:
        return total([step.seconds for step in self.steps])

    def waited(self) -> Measure:
        return total([step.waited for step in self.steps if step.waited is not None])

    def waiting_share(self) -> Measure:
        known = [step for step in self.steps if step.waited is not None]
        waited = sum(step.waited for step in known)
        return share(waited, waited + sum(step.seconds for step in known))._replace(count=len(known))

    def named_that_waited(self) -> Measure:
        waits = [step.waited for step in self.steps if step.mode == BY_NAME and step.waited is not None]
        return share(sum(waited > LONG_WAIT for waited in waits), len(waits))

    def failed(self) -> Measure:
        return share(sum(step.status not in NOT_A_FAILURE for step in self.steps), len(self.steps))

    def by_mode(self) -> dict[tuple[str, str, str], list[float]]:
        groups = defaultdict(list)
        for step in self.steps:
            if step.mode is not None:
                groups[step.project, step.step, step.mode].append(step.seconds)
        return groups


def _read(scope: Scope, window: Window) -> History:
    def rows(columns, present):
        return [row for row in scope.con.execute(
            f"SELECT project, ts, {columns} FROM checks WHERE {present} IS NOT NULL AND whole IS NOT FALSE "
            "AND ts >= ? AND ts < ? ORDER BY ts",
            window.stamps).fetchall() if not scope.excluded(row[0])]

    return History(tuple(StepRun(*row) for row in rows("step, seconds, status, waited, mode, cores, load, machine", "step")),
                   tuple(CheckRun(*row) for row in rows("check_mode, run_seconds", "check_mode")))


def _budgets(scope: Scope) -> dict[tuple[str, str], float]:
    return {(project, mode): seconds for project, mode, seconds in
            scope.con.execute("SELECT project, mode, seconds FROM check_budgets").fetchall()}


def _judged(history: History, budgets: dict[tuple[str, str], float]) -> list[tuple[tuple[str, str, str], float, float]]:
    return [(key, statistics.median(seconds), budgets[key[0], key[2]])
            for key, seconds in history.by_mode().items() if (key[0], key[2]) in budgets]


def numbers(scope: Scope) -> list[Number]:
    now, before = (_read(scope, window) for window in scope.windows)
    budgets = _budgets(scope)

    def over(history: History) -> Measure:
        judged = _judged(history, budgets)
        return tally(sum(taken > budget for _, taken, budget in judged), len({key for key, _, _ in judged}))

    return [
        Number("run time of a fast check, median", Unit.SECONDS, "fast checks", now.level("fast"), before.level("fast")),
        Number("run time of a full check, median", Unit.SECONDS, "full checks", now.level("full"), before.level("full")),
        Number("time of the steps spent waiting", Unit.PERCENT, "step runs", now.waiting_share(), before.waiting_share()),
        Number("step runs that failed", Unit.PERCENT, "step runs", now.failed(), before.failed()),
        Number("steps over their budget at the median", Unit.COUNT, "steps with a budget", over(now), over(before)),
    ]


def _repositories(names, now: History, before: History, budgets) -> str:
    rows = []
    for project, name in names.items():
        own, earlier = now.of(project), before.of(project)
        levels = []
        for level in LEVELS:
            budget = budgets.get((project, level))
            levels += [pair(own.level(level), earlier.level(level), Unit.SECONDS), "-" if budget is None else f"{budget:g}s"]
        rows.append((
            name, insights_sessions.span([step.ts for step in own.steps]), f"{len(own.steps)} / {len(earlier.steps)}",
            pair(own.spent(), earlier.spent(), Unit.HOURS), pair(own.waited(), earlier.waited(), Unit.HOURS),
            pair(own.named_that_waited(), earlier.named_that_waited(), Unit.PERCENT),
            pair(own.failed(), earlier.failed(), Unit.PERCENT), *levels))
    return section(
        "Repositories",
        "This window / the one before. Compare the totals only when the runs recorded cover both windows: a "
        "repository keeps a limited history, so what ran long before an ingest is missing. Medians leave waits out.",
        table(("repository", "recorded", "step runs", "spent", "waited", f"by name, waited over {LONG_WAIT}s", "failed",
               "fast", "budget", "full", "budget"), rows))


def _most_time(scope: Scope, names, now: History, before: History) -> str:
    groups = [defaultdict(list), defaultdict(list)]
    for history, group in zip((now, before), groups):
        for step in history.steps:
            group[step.project, step.step].append(step.seconds)
    rows = [(names[key[0]], key[1], f"{len(seconds)} / {len(groups[1][key])}",
             *(pair(measure(seconds), measure(groups[1][key]), unit)
               for measure, unit in ((median, Unit.SECONDS), (total, Unit.HOURS))),
             f"{max(seconds):.0f}s")
            for key, seconds in sorted(groups[0].items(), key=lambda g: -sum(g[1]))[: scope.top]]
    return section("Steps that take the most time", table(
        ("repository", "step", "runs", "median", "spent", "slowest"), rows))


def slower_steps(runs: Iterable[StepRun], until: datetime) -> SlowerSteps:
    alike = defaultdict(list)
    for run in sorted(runs, key=lambda run: run.ts):
        if run.status == bkf_check.PASSED and run.machine is None and run.load is not None and run.load < FULL_LOAD:
            alike[run.project, run.step, run.mode, run.cores].append(run)
    compared = set()
    worst: dict[tuple[str, str], Comparison] = {}
    for group in alike.values():
        found = _compare(group, until)
        if found is None:
            continue
        step = found.run.project, found.run.step
        compared.add(step)
        if found.slower and (step not in worst or found.lost > worst[step].lost):
            worst[step] = found
    return SlowerSteps(sorted(worst.values(), key=lambda found: -found.lost), len(compared))


def _compare(runs: list[StepRun], until: datetime) -> Comparison | None:
    def age(run: StepRun) -> timedelta:
        return until - datetime.fromisoformat(run.ts)

    recent = runs[-RECENT_RUNS:]
    if age(recent[0]) > RECENT:
        return None
    days = defaultdict(list)
    for run in runs[:-RECENT_RUNS]:
        days[age(run) // DAY].append(run)
    measured = [(statistics.median(run.seconds for run in day), day) for day in days.values() if len(day) >= DAY_RUNS]
    if not measured:
        return None
    best, day = min(measured, key=lambda one: one[0])
    return Comparison(recent[-1], day[len(day) // 2].ts[:10], best, statistics.median(run.seconds for run in recent))


def _slower(scope: Scope, now: History, before: History) -> tuple[str, str]:
    runs = (*before.steps, *now.steps)
    found = slower_steps(runs, scope.window.until)
    names = short_names(sorted({run.project for run in runs}))
    return f"{len(found.rows)} of {found.compared} compared. {SLOWER_NOTE}", table(
        ("repository", "step", "mode", "cores", "best day", "time that day", "time now"),
        [(names[row.run.project], row.run.step, row.run.mode, row.run.cores, row.best_day,
          f"{row.best:.0f}s", f"{row.now:.0f}s")
         for row in found.rows[: scope.top]])


def on_page(scope: Scope) -> str:
    now, before = (_read(scope, window) for window in scope.windows)
    summary, rows = _slower(scope, now, before)
    return f"{SLOWER_TITLE}: {summary}\n{rows}"


def _over_budget(scope: Scope, names, now: History, budgets) -> str:
    over = [(names[key[0]], key[1], key[2], f"{taken:.0f}s", f"{budget:g}s")
            for key, taken, budget in sorted(_judged(now, budgets), key=lambda j: j[2] - j[1]) if taken > budget]
    return section("Steps over their budget", table(("repository", "step", "mode", "median", "budget"), over[: scope.top]))


def detail(scope: Scope) -> str:
    now, before = (_read(scope, window) for window in scope.windows)
    budgets = _budgets(scope)
    names = short_names(sorted({run.project for run in (*now.steps, *now.checks)}))
    return "\n\n".join([
        _repositories(names, now, before, budgets),
        _most_time(scope, names, now, before),
        section(SLOWER_TITLE, *_slower(scope, now, before)),
        _over_budget(scope, names, now, budgets),
    ])


AREA = Area(
    name="checks",
    question="How long do agents run and wait for checks, and which step should be made faster?",
    numbers=numbers,
    detail=detail,
    on_page=on_page,
    when_it_moves=(
        "`bkf check --times` in the repository that moved",
        "`git log -- bkf.json` there, for a step added, split or moved between levels",
        "the waits: they grow with the sessions that run at the same time, not with the step",
    ),
)
