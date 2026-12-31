from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cached_property
from typing import NamedTuple

import bkf_check
import insights_sessions
from check_store import INTERMITTENT_DAYS
from insights_area import (Area, Measure, Number, Scope, Unit, Window, clip, median, p90, pair, section, share,
                           short_names, shown, table, tally, total)

BY_NAME = "steps"
RUNGS = (("write", bkf_check.TEST_MODE), ("commit", "commit"), ("piece", "fast"), ("merge", "full"), ("main", "ci"),
         ("release", "release"), ("by name", BY_NAME), ("every step again", "all"), ("mode not recorded", None))
ALWAYS_SHOWN = ("write", "piece", "merge", "main", "release", "by name")
ELSEWHERE = ("main", "release")
NOT_RECORDED = "not recorded here"
ELSEWHERE_NOTE = (f"CI keeps its history on its own machine, which no ingest reads: {' and '.join(ELSEWHERE)} count "
                  "only what ran on this Mac.")
LIMITS = {"write": 60, "piece": 180, "merge": 600}
BUDGETED = {"piece": "fast", "merge": "full"}
CAUGHT_ABOVE = ("ci", "release", BY_NAME)
FLOW_CHECKS = ("fast", "full")
QUOTE = 60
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
    whole: bool | None
    intermittent: str | None

    @property
    def flow(self) -> bool:
        return self.whole is False and ":" in self.step

    @property
    def suite(self) -> str:
        return self.step.partition(":")[0] if self.flow else self.step

    @property
    def caught(self) -> bool:
        return self.status not in NOT_A_FAILURE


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
    steps: list[str] | None
    asked: str | None


@dataclass(frozen=True)
class History:
    lines: tuple[StepRun, ...]
    checks: tuple[CheckRun, ...]

    def of(self, project: str) -> History:
        return History(tuple(s for s in self.lines if s.project == project),
                       tuple(c for c in self.checks if c.project == project))

    @cached_property
    def runs(self) -> tuple[StepRun, ...]:
        # ext: flows run by one command each have a line with that command's time and result
        return tuple({(run.project, run.ts, run.suite, run.mode, run.seconds, run.status, run.waited, run.cores,
                       run.load, run.machine, run.intermittent) if run.flow else number: run
                      for number, run in enumerate(self.lines)}.values())

    @property
    def whole(self) -> tuple[StepRun, ...]:
        return tuple(run for run in self.lines if run.whole is not False and run.mode != bkf_check.TEST_MODE)

    def level(self, level: str) -> list[float]:
        return [check.seconds for check in self.checks if check.level == level]

    def by_hand(self) -> list[CheckRun]:
        return [check for check in self.checks if check.asked is not None]

    def spent(self) -> Measure:
        return total([run.seconds for run in self.runs])

    def waited(self) -> Measure:
        return total([run.waited for run in self.runs if run.waited is not None])

    def waiting_share(self) -> Measure:
        known = [run for run in self.runs if run.waited is not None]
        waited = sum(run.waited for run in known)
        return share(waited, waited + sum(run.seconds for run in known))._replace(count=len(known))

    def named_that_waited(self) -> Measure:
        waits = [run.waited for run in self.runs if run.mode == BY_NAME and run.waited is not None]
        return share(sum(waited > LONG_WAIT for waited in waits), len(waits))

    def failed(self) -> Measure:
        return share(sum(run.caught for run in self.runs), len(self.runs))

    def by_mode(self) -> dict[tuple[str, str, str], list[float]]:
        groups = defaultdict(list)
        for step in self.whole:
            if step.mode is not None:
                groups[step.project, step.step, step.mode].append(step.seconds)
        return groups


def _read(scope: Scope, window: Window) -> History:
    def rows(columns, present):
        return [row for row in scope.con.execute(
            f"SELECT project, ts, {columns} FROM checks WHERE {present} IS NOT NULL AND ts >= ? AND ts < ? ORDER BY ts",
            window.stamps).fetchall() if not scope.excluded(row[0])]

    return History(
        tuple(StepRun(*row) for row in rows("step, seconds, status, waited, mode, cores, load, machine, whole, intermittent", "step")),
        tuple(CheckRun(*row) for row in rows("check_mode, run_seconds, steps, asked", "check_mode")))


def _budgets(scope: Scope) -> dict[tuple[str, str], float]:
    return {(project, mode): seconds for project, mode, seconds in
            scope.con.execute("SELECT project, mode, seconds FROM check_budgets").fetchall()}


def _judged(history: History, budgets: dict[tuple[str, str], float]) -> list[tuple[tuple[str, str, str], float, float]]:
    return [(key, statistics.median(seconds), budgets[key[0], key[2]])
            for key, seconds in history.by_mode().items() if (key[0], key[2]) in budgets]


def numbers(scope: Scope) -> list[Number]:
    now, before = (_read(scope, window) for window in scope.windows)
    budgets = _budgets(scope)
    first_asked = scope.con.execute("SELECT min(ts) FROM checks WHERE asked IS NOT NULL").fetchone()[0]

    def over(history: History) -> Measure:
        judged = _judged(history, budgets)
        return tally(sum(taken > budget for _, taken, budget in judged), len({key for key, _, _ in judged}))

    def by_hand(history: History, window: Window) -> tuple[Measure, Measure]:
        if first_asked is None or first_asked >= window.stamps[1]:
            return Measure(None, 0), Measure(None, 0)
        asked = [check.seconds for check in history.by_hand()]
        return tally(len(asked), len(history.checks)), Measure(sum(asked) if history.checks else None, len(asked))

    asked, asked_before = (by_hand(history, window) for history, window in zip((now, before), scope.windows))
    return [
        Number("time in checks", Unit.HOURS, "step runs", now.spent(), before.spent()),
        Number("time of the steps spent waiting", Unit.PERCENT, "step runs", now.waiting_share(), before.waiting_share()),
        Number("runs asked for by hand", Unit.COUNT, "runs", asked[0], asked_before[0]),
        Number("time of the runs asked for by hand", Unit.HOURS, "runs asked for", asked[1], asked_before[1]),
        Number("steps over their budget at the median", Unit.COUNT, "steps with a budget", over(now), over(before)),
    ]


def _ladder(now: History, before: History) -> str:
    def cells(history: History, mode: str | None) -> tuple[Measure, Measure]:
        runs = [run for run in history.runs if run.mode == mode]
        return total([run.seconds for run in runs]), tally(sum(run.caught for run in runs), len(runs))

    rows = []
    for name, mode in RUNGS:
        hours, caught = cells(now, mode)
        hours_before, caught_before = cells(before, mode)
        seconds, seconds_before = ([] if mode is None else history.level(mode) for history in (now, before))
        recorded = hours.count or hours_before.count or seconds or seconds_before
        if not recorded and name not in ALWAYS_SHOWN:
            continue
        limit = f"{LIMITS[name] // 60} min" if name in LIMITS else "-"
        if not recorded and name in ELSEWHERE:
            rows.append((name, *[NOT_RECORDED] * 4, limit))
            continue
        rows.append((name, pair(hours, hours_before, Unit.HOURS), pair(caught, caught_before, Unit.COUNT),
                     pair(median(seconds), median(seconds_before), Unit.SECONDS),
                     pair(p90(seconds), p90(seconds_before), Unit.SECONDS), limit))
    caught, caught_before = (tally(sum(run.caught for run in history.runs), len(history.runs))
                             for history in (now, before))
    rows.append(("total", pair(now.spent(), before.spent(), Unit.HOURS), pair(caught, caught_before, Unit.COUNT),
                 "-", "-", "-"))
    return table(("rung", "hours", "failures caught", "run, median", "run, p90", "limit"), rows)


LADDER_TITLE = "The ladder"
LADDER_NOTE = ("This window / the one before. Hours add up the step runs, waits left out; a run is one bkf check or "
               f"bkf test, so hours that left by name show in another row, or the total falls. {ELSEWHERE_NOTE}")


def _repositories(names, now: History, before: History) -> str:
    rows = []
    for project, name in names.items():
        own, earlier = now.of(project), before.of(project)
        rows.append((
            name, insights_sessions.span([run.ts for run in own.runs]), f"{len(own.runs)} / {len(earlier.runs)}",
            pair(own.spent(), earlier.spent(), Unit.HOURS), pair(own.waited(), earlier.waited(), Unit.HOURS),
            pair(own.named_that_waited(), earlier.named_that_waited(), Unit.PERCENT),
            pair(own.failed(), earlier.failed(), Unit.PERCENT)))
    return section(
        "Repositories",
        "This window / the one before. Compare the totals only when the runs recorded cover both windows: a "
        "repository keeps a limited history, so what ran long before an ingest is missing.",
        table(("repository", "recorded", "step runs", "spent", "waited", f"by name, waited over {LONG_WAIT}s", "failed"),
              rows))


def _run_times(names, now: History, before: History, budgets) -> str:
    rows = []
    for project, name in names.items():
        own, earlier = now.of(project), before.of(project)
        for rung, mode in RUNGS:
            seconds, seconds_before = ([] if mode is None else history.level(mode) for history in (own, earlier))
            if not (seconds or seconds_before):
                continue
            budget = budgets.get((project, BUDGETED.get(rung)))
            rows.append((name, rung, f"{len(seconds)} / {len(seconds_before)}",
                         pair(median(seconds), median(seconds_before), Unit.SECONDS),
                         pair(p90(seconds), p90(seconds_before), Unit.SECONDS),
                         "-" if budget is None else f"{budget:g}s"))
    return section("Run times by repository", "Waits left out.",
                   table(("repository", "rung", "runs", "median", "p90", "budget"), rows))


def _by_suite(scope: Scope, names, now: History) -> str:
    suites = defaultdict(list)
    for run in now.runs:
        suites[run.project, run.suite].append(run)
    modes = [(name, mode) for name, mode in RUNGS if any(run.mode == mode for run in now.runs)]

    def cell(runs: list[StepRun]) -> str:
        if not runs:
            return "-"
        return f"{shown(total([r.seconds for r in runs]), Unit.HOURS)}, {len(runs)}, {sum(r.caught for r in runs)}"

    costliest = sorted(suites.items(), key=lambda item: -sum(run.seconds for run in item[1]))[: scope.top]
    return section("By suite", "Hours, runs, failures caught, in this window.", table(
        ("repository", "suite", "all", *(name for name, _ in modes)),
        [(names[project], suite, cell(runs), *(cell([r for r in runs if r.mode == mode]) for _, mode in modes))
         for (project, suite), runs in costliest]))


def _asked(scope: Scope, names, now: History) -> str:
    longest = sorted(now.by_hand(), key=lambda check: -check.seconds)[: scope.top]

    def quote(words: str) -> str:
        words = clip(words)
        return words if len(words) <= QUOTE else words[: QUOTE - 1] + "…"

    return section("Asked for by hand", table(
        ("repository", "what ran", "hours", "the words"),
        [(names[check.project], f"{next(n for n, mode in RUNGS if mode == check.level)}: {', '.join(check.steps or [])}",
          shown(Measure(check.seconds, 1), Unit.HOURS), quote(check.asked)) for check in longest]))


def _flows_too_wide(scope: Scope, names, now: History) -> str:
    ran = [(check.project, set(check.steps or ())) for check in now.checks if check.level in FLOW_CHECKS]
    checks = Counter(project for project, _ in ran)
    widths = [(sum(flow in steps for own, steps in ran if own == project), checks[project], project, flow)
              for project, flow in {(run.project, run.step) for run in now.lines if run.flow}]
    widest = sorted((w for w in widths if w[0]), key=lambda w: (-w[0] / w[1], -w[0], w[2], w[3]))[: scope.top]
    return section("Flows too wide", "The piece and merge checks of its repository that ran each flow.", table(
        ("repository", "flow", "ran in", "share"),
        [(names[project], flow, f"{count} of {whole}", shown(share(count, whole), Unit.PERCENT))
         for count, whole, project, flow in widest]))


def _flows_missing(scope: Scope, names, now: History) -> str:
    above = Counter((run.project, run.suite) for run in now.runs
                    if run.mode in CAUGHT_ABOVE and run.caught and not run.flow)
    flows = defaultdict(list)
    for run in now.runs:
        if run.flow:
            flows[run.project, run.suite].append(run)
    rows = sorted(((sum(r.caught for r in flows[key]), -failed, key, len(flows[key])) for key, failed in above.items()))
    return section(
        "Flows missing",
        "Suites that failed at main, release or by name. One that fails there and never in a flow is missing a flow. "
        + ELSEWHERE_NOTE,
        table(("repository", "suite", "failed there", "flow runs", "flow failures"),
              [(names[key[0]], key[1], -failed, ran, caught) for caught, failed, key, ran in rows[: scope.top]]))


def _most_time(scope: Scope, names, now: History, before: History) -> str:
    groups = [defaultdict(list), defaultdict(list)]
    for history, group in zip((now, before), groups):
        for step in history.whole:
            group[step.project, step.step].append(step.seconds)
    rows = [(names[key[0]], key[1], f"{len(seconds)} / {len(groups[1][key])}",
             *(pair(measure(seconds), measure(groups[1][key]), unit)
               for measure, unit in ((median, Unit.SECONDS), (total, Unit.HOURS))),
             f"{max(seconds):.0f}s")
            for key, seconds in sorted(groups[0].items(), key=lambda g: -sum(g[1]))[: scope.top]]
    return section("Steps that take the most time", table(
        ("repository", "step", "runs", "median", "spent", "slowest"), rows))


def _intermittent(scope: Scope, names, now: History, before: History) -> str:
    def found(history: History) -> dict[tuple[str, str], list[StepRun]]:
        groups = defaultdict(list)
        for run in history.runs:
            if run.intermittent is not None:
                groups[run.project, run.suite].append(run)
        return groups

    current, earlier = found(now), found(before)
    most = sorted(current.items(), key=lambda item: (-len(item[1]), item[0]))[: scope.top]
    return section(
        "Red, then green on the same content",
        f"This window / the one before. The log is that of the latest red, gone {INTERMITTENT_DAYS} days after its pass.",
        table(("repository", "step", "times", "last", "log of the red"),
              [(names[project], step, f"{len(runs)} / {len(earlier.get((project, step), []))}", runs[-1].ts[:16],
                runs[-1].intermittent) for (project, step), runs in most]))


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
    runs = (*before.whole, *now.whole)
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
    return f"{LADDER_NOTE}\n{_ladder(now, before)}\n\n{SLOWER_TITLE}: {summary}\n{rows}"


def _over_budget(scope: Scope, names, now: History, budgets) -> str:
    over = [(names[key[0]], key[1], key[2], f"{taken:.0f}s", f"{budget:g}s")
            for key, taken, budget in sorted(_judged(now, budgets), key=lambda j: j[2] - j[1]) if taken > budget]
    return section("Steps over their budget", table(("repository", "step", "mode", "median", "budget"), over[: scope.top]))


def detail(scope: Scope) -> str:
    now, before = (_read(scope, window) for window in scope.windows)
    budgets = _budgets(scope)
    names = short_names(sorted({run.project for history in (now, before) for run in (*history.lines, *history.checks)}))
    present = {run.project for run in (*now.lines, *now.checks)}
    here = {project: name for project, name in names.items() if project in present}
    return "\n\n".join([
        section(LADDER_TITLE, LADDER_NOTE, _ladder(now, before)),
        _repositories(here, now, before),
        _run_times(names, now, before, budgets),
        _by_suite(scope, names, now),
        _asked(scope, names, now),
        _flows_too_wide(scope, names, now),
        _flows_missing(scope, names, now),
        _intermittent(scope, names, now, before),
        _most_time(scope, names, now, before),
        section(SLOWER_TITLE, *_slower(scope, now, before)),
        _over_budget(scope, names, now, budgets),
    ])


AREA = Area(
    name="checks",
    question="Where do the hours of checks go, what does each rung catch, and what should be made faster?",
    numbers=numbers,
    detail=detail,
    on_page=on_page,
    when_it_moves=(
        "`bkf check --times` in the repository that moved",
        "`git log -- bkf.json` there, for a step added, split or moved between rungs",
        "the waits: they grow with the sessions that run at the same time, not with the step",
    ),
)
