from __future__ import annotations

from collections import Counter, defaultdict
from typing import NamedTuple

import insights_context
import insights_units
from insights_area import (Area, Measure, Number, Scope, Unit, Window, mean, measures, median, section, share, shown,
                           table, tally, total)
from insights_context import Coordinator

LONG_CONTEXT = 200_000
ROLE_GUIDE = "agentic-work-implementation.md"
OPENED_BY_BKF = "Coordinate plan"
WEIGHT = ("CAST(input_tokens + 1.25 * (cache_write_tokens - cache_write_1h_tokens) + 2 * cache_write_1h_tokens "
          "+ 0.1 * cache_read_tokens + 5 * output_tokens AS DOUBLE)")
TOKENS_READ = "input_tokens + cache_read_tokens + cache_write_tokens"


class UnitRow(NamedTuple):
    project: str
    model: str
    first_result: str
    failed_steps: list[str]
    compactions: int | None


def _units(scope: Scope, window: Window) -> list[UnitRow]:
    return [UnitRow(*row) for row in scope.con.execute(
        "SELECT u.project, u.model, u.first_result, u.failed_steps, (SELECT max(s.compactions) FROM sessions s "
        "WHERE s.agent_id = '' AND list_contains(u.sessions, s.session_id)) FROM units u "
        "WHERE u.launched_at >= ? AND u.launched_at < ? ORDER BY u.path", window.stamps,
    ).fetchall() if not scope.excluded(row[0])]


def _judged(units: list[UnitRow]) -> list[UnitRow]:
    return [unit for unit in units if unit.first_result in insights_units.JUDGED]


def _ended(units: list[UnitRow], result: str) -> Measure:
    judged = _judged(units)
    return share(sum(unit.first_result == result for unit in judged), len(judged))


class Contexts:
    def __init__(self, scope: Scope, session_ids: list[str]) -> None:
        self.by_session: dict[str, dict[int, int]] = defaultdict(dict)
        for session_id, number, context in scope.con.execute(
            "SELECT session_id, request_no, context FROM requests WHERE agent_id = '' "
            "AND list_contains(?::VARCHAR[], session_id) ORDER BY session_id, request_no", [session_ids],
        ).fetchall():
            self.by_session[session_id][number] = context

    def first(self) -> list[int]:
        return [next(iter(contexts.values())) for contexts in self.by_session.values()]

    def peaks(self) -> list[int]:
        return [max(contexts.values()) for contexts in self.by_session.values()]

    def sums(self) -> list[int]:
        return [sum(contexts.values()) for contexts in self.by_session.values()]

    def above_long(self) -> Measure:
        every = [context for contexts in self.by_session.values() for context in contexts.values()]
        return share(sum(context > LONG_CONTEXT for context in every), len(every))

    def at_launch(self, coordinators: list[Coordinator]) -> list[int]:
        return [self.by_session[c.session_id][c.first_launch] for c in self._with_launch(coordinators)]

    def carried_shares(self, coordinators: list[Coordinator]) -> list[float]:
        shares = []
        for coordinator in self._with_launch(coordinators):
            contexts = self.by_session[coordinator.session_id]
            later = sum(number >= coordinator.first_launch for number in contexts)
            shares.append(100 * contexts[coordinator.first_launch] * later / sum(contexts.values()))
        return shares

    def _with_launch(self, coordinators: list[Coordinator]) -> list[Coordinator]:
        return [c for c in coordinators if self.by_session.get(c.session_id, {}).get(c.first_launch)]


class Coordination:
    def __init__(self, scope: Scope, window: Window, only: set[str] | None = None) -> None:
        self.coordinators = [c for c in insights_context.coordinators(scope, window)
                             if only is None or c.session_id in only]
        self.ids = [c.session_id for c in self.coordinators]
        self.contexts = Contexts(scope, self.ids)

    def at_launch(self) -> list[int]:
        return self.contexts.at_launch(self.coordinators)

    def quarter(self, number: int) -> Measure:
        found = sorted(self.at_launch())
        return Measure(found[number * len(found) // 4] if found else None, len(found))


def numbers(scope: Scope) -> list[Number]:
    units = [_units(scope, window) for window in scope.windows]
    coordination = [Coordination(scope, window) for window in scope.windows]

    def ended(label: str, result: str) -> Number:
        return Number(label, Unit.PERCENT, "units with a first result", *(_ended(found, result) for found in units))

    return [
        ended("units that passed the first time", insights_units.PASSED),
        ended("units the gate sent back first", insights_units.GATE),
        ended("units the reviewer sent back first", insights_units.REVIEW),
        Number("context of a coordinator at its first launch, median", Unit.TOKENS, "coordinators",
               *(median(side.at_launch()) for side in coordination)),
        Number("coordinator requests above 200k", Unit.PERCENT, "requests",
               *(side.contexts.above_long() for side in coordination)),
    ]


def _by_result(units: list[list[UnitRow]]) -> str:
    ends = [Counter(unit.first_result for unit in found) for found in units]
    rows = [(name, ends[0][name], ends[1][name]) for name in (*insights_units.JUDGED, *insights_units.NOT_JUDGED)]
    judged = [Counter(unit.model for unit in _judged(found)) for found in units]
    models = []
    for model in sorted(set(judged[0]) | set(judged[1]), key=lambda name: (-judged[0][name], -judged[1][name], name)):
        for period, found in zip(("now", "before"), units):
            own = [unit for unit in _judged(found) if unit.model == model]
            if not own:
                continue
            known = [unit.compactions for unit in own if unit.compactions is not None]
            once, more = share(known.count(1), len(known)), share(sum(times > 1 for times in known), len(known))
            models.append((model, period, len(own), shown(_ended(own, insights_units.PASSED), Unit.PERCENT),
                           sum(unit.first_result == insights_units.GATE for unit in own),
                           sum(unit.first_result == insights_units.REVIEW for unit in own),
                           shown(once, Unit.PERCENT), shown(more, Unit.PERCENT)))
    return section(
        "Units by their first result",
        "A unit belongs to the window of its first launch. Only the first three results say something about the work, "
        "so the rest are left out of every other number.",
        table(("first result", "units", "before"), rows),
        table(("model", "window", "units", "passed", "gate", "review", "compacted once", "more than once"), models))


def _failed_steps(scope: Scope, units: list[list[UnitRow]]) -> str:
    steps = [Counter(step for unit in found for step in unit.failed_steps) for found in units]
    return section("Steps that failed in the gates that sent a unit back", table(
        ("step", "units", "before"), [(step, count, steps[1][step]) for step, count in steps[0].most_common(scope.top)]))


def _rows(*rows):
    return measures([(label, unit, *(measure(side) for side in sides)) for label, unit, measure, sides in rows])


def _coordinators(scope: Scope) -> str:
    opened = {row[0] for row in scope.con.execute(
        "SELECT DISTINCT session_id FROM typed_prompts WHERE sent_by = 'launch' AND starts_with(text, ?)",
        [OPENED_BY_BKF]).fetchall()}
    blocks = ["A coordinator is a session that ran `bkf unit launch`. In brackets, the sessions or requests measured: "
              "a session whose transcript was gone before requests were archived has none."]
    for title, only in (("All of them", None), ("Opened by bkf plan approve or handoff", opened)):
        sides = [Coordination(scope, window, only) for window in scope.windows]
        blocks += [f"### {title}", _rows(
            ("sessions", Unit.COUNT, lambda s: tally(len(s.ids), len(s.ids)), sides),
            ("context at the start, median", Unit.TOKENS, lambda s: median(s.contexts.first()), sides),
            ("context at the first launch, median", Unit.TOKENS, lambda s: median(s.at_launch()), sides),
            ("context at the first launch, first quarter", Unit.TOKENS, lambda s: s.quarter(1), sides),
            ("context at the first launch, third quarter", Unit.TOKENS, lambda s: s.quarter(3), sides),
            ("tokens read over the session, median", Unit.MILLIONS, lambda s: median(s.contexts.sums()), sides),
            ("share of them carried from the first launch, median (upper bound: ignores compaction)", Unit.PERCENT,
             lambda s: median(s.contexts.carried_shares(s.coordinators)), sides),
            ("requests above 200k", Unit.PERCENT, lambda s: s.contexts.above_long(), sides),
            ("compactions per session, mean", Unit.RATE, lambda s: mean([c.compactions for c in s.coordinators]), sides),
        )]
    return section("Coordinators", *blocks)


def _implementers(scope: Scope) -> str:
    class Side:
        def __init__(self, window: Window) -> None:
            rows = [row for row in scope.con.execute(
                f"SELECT session_id, project, requests, {TOKENS_READ} FROM sessions WHERE agent_id = '' "
                "AND started_at >= ? AND started_at < ? AND cwd LIKE '%/.plan-runs%/units/%' AND entrypoint = 'sdk-cli'",
                window.stamps).fetchall() if not scope.excluded(row[1])]
            self.ids = [row[0] for row in rows]
            self.requests = [row[2] for row in rows]
            self.tokens = [row[3] for row in rows]
            self.contexts = Contexts(scope, self.ids)
            self.read_guide = scope.con.execute(
                "SELECT count(DISTINCT session_id) FROM tool_calls WHERE agent_id = '' AND contains(input_json, ?) "
                "AND list_contains(?::VARCHAR[], session_id)", [ROLE_GUIDE, self.ids]).fetchone()[0]

    sides = [Side(window) for window in scope.windows]
    return section("Implementers", _rows(
        ("sessions", Unit.COUNT, lambda s: tally(len(s.ids), len(s.ids)), sides),
        ("context of the first request, median", Unit.TOKENS, lambda s: median(s.contexts.first()), sides),
        ("peak context, median", Unit.TOKENS, lambda s: median(s.contexts.peaks()), sides),
        ("requests, median", Unit.COUNT, lambda s: median(s.requests), sides),
        ("opened the role guide with a tool call", Unit.PERCENT, lambda s: share(s.read_guide, len(s.ids)), sides),
        ("tokens read, all sessions", Unit.MILLIONS, lambda s: total(s.tokens), sides),
    ))


def _weight(scope: Scope) -> str:
    class Side:
        def __init__(self, window: Window) -> None:
            coordinators = {c.session_id for c in insights_context.coordinators(scope, window)}
            self.days = window.days
            self.sessions = set()
            self.every, self.main, self.sub = [], [], []
            for sid, agent, project, weight in scope.con.execute(
                f"SELECT s.session_id, s.agent_id, m.project, s.weight FROM (SELECT *, {WEIGHT} AS weight FROM sessions) s "
                "JOIN sessions m ON m.session_id = s.session_id AND m.agent_id = '' "
                "WHERE m.source = 'claude-code' AND m.started_at >= ? AND m.started_at < ?", window.stamps,
            ).fetchall():
                if scope.excluded(project) or weight is None:
                    continue
                self.sessions.add(sid)
                self.every.append(weight)
                if sid in coordinators:
                    (self.sub if agent else self.main).append(weight)

        def all(self) -> Measure:
            return total(self.every)._replace(count=len(self.sessions))

        def per_day(self) -> Measure:
            whole = self.all()
            return whole if whole.value is None else whole._replace(value=whole.value / self.days)

    sides = [Side(window) for window in scope.windows]
    return section(
        "Weight",
        "Claude Code sessions in input-token equivalents, not money: a cached read counts 0.1, a cache write 1.25 or 2, "
        "an output token 5. In brackets, the transcripts measured.",
        _rows(
            ("all sessions, subagents included", Unit.MILLIONS, Side.all, sides),
            ("all sessions, per day", Unit.MILLIONS, Side.per_day, sides),
            ("coordinators, total", Unit.MILLIONS, lambda s: total(s.main), sides),
            ("coordinators, median", Unit.MILLIONS, lambda s: median(s.main), sides),
            ("subagents of coordinators, total", Unit.MILLIONS, lambda s: total(s.sub), sides),
        ))


def detail(scope: Scope) -> str:
    units = [_units(scope, window) for window in scope.windows]
    return "\n\n".join([
        _by_result(units), _failed_steps(scope, units), _coordinators(scope), insights_context.detail(scope),
        _implementers(scope), _weight(scope),
    ])


AREA = Area(
    name="agentic-work",
    question="Do delegated units pass the first time, and what does it cost the coordinator to run them?",
    numbers=numbers,
    detail=detail,
    when_it_moves=(
        "`problems.md` and `brief.md` of the units sent back, in the plan folders under `~/.plan-runs`: a brief wrong "
        "about what exists is not a fault of the agent",
        "`git log -- agent-skills/skills/agentic-work bkf/tooling/unit_*.py`, for a change of the harness",
        "`/records/research/unit-shape/findings.md` and `/records/research/harness-weight-audit/findings.md`, for what was "
        "found and refused before",
    ),
)
