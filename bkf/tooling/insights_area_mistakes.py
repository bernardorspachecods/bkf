from __future__ import annotations

from collections.abc import Callable, Sequence

import insights_failures
import insights_sessions
import insights_signals
from insights_area import Area, Measure, Number, Scope, Unit, pair, section, share, shown, table, tally
from insights_sessions import Activity, Projects

SIGNALS = ("guard_denials", "failed_calls", "oversized_results", "repeated_failures", "compactions")
SESSIONS = "10 sessions of any kind"
COUNTS = ("calls", "calls before", "sessions", "sessions before")


def _sessions_where(activity: Activity, holds: Callable[[dict[str, float]], bool]) -> Measure:
    return share(sum(holds(activity.scores.get(sid, {})) for sid in activity.scored), len(activity.scored))


def numbers(scope: Scope) -> list[Number]:
    sides = [insights_sessions.read(scope, window) for window in scope.windows]

    def rate(label, signal):
        return Number(label, Unit.RATE, SESSIONS, *(a.rate(signal, a.sessions) for a in sides))

    def percent(label, holds):
        return Number(label, Unit.PERCENT, "sessions", *(_sessions_where(a, holds) for a in sides))

    return [
        rate("calls a guard refused", "guard_denials"),
        rate("calls that failed for a cause an agent can avoid", "failed_calls"),
        rate("results too long to be shown whole", "oversized_results"),
        percent("sessions that failed three times for the same cause",
                lambda signals: signals.get("repeated_failures", 0) > 0),
        percent("sessions with a failure signal", lambda signals: insights_signals.rank(signals) > 0),
    ]


def _sessions_by(scope: Scope, activity: Activity, condition: str,
                 name_of: Callable[[str | None, str | None], str | None]) -> dict[str | None, list[str]]:
    groups: dict[str | None, list[str]] = {}
    for session_id, head, tail in scope.con.execute(
        "SELECT session_id, result_head, result_tail FROM tool_calls "
        f"WHERE session_id IN (SELECT unnest(?::VARCHAR[])) AND {condition}",
        [[session.id for session in activity.sessions]],
    ).fetchall():
        groups.setdefault(name_of(head, tail), []).append(session_id)
    return groups


def _row(label: str, activities: Sequence[Activity], calls: Sequence[Sequence[str]]) -> tuple[str, ...]:
    return (label, *(shown(tally(count(found), len(a.sessions)), Unit.COUNT)
                     for count in (len, lambda found: len(set(found))) for a, found in zip(activities, calls)))


def _named_rows(activities: Sequence[Activity], groups: Sequence[dict[str | None, list[str]]]) -> list[tuple[str, ...]]:
    now, before = groups
    names = sorted((now.keys() | before.keys()) - {None},
                   key=lambda name: (-len(now.get(name, ())), -len(before.get(name, ())), name))
    return [_row(name, activities, [group.get(name, ()) for group in groups]) for name in names]


def _causes(scope: Scope, activities: Sequence[Activity]) -> str:
    groups = [_sessions_by(scope, a, insights_failures.FAILED, insights_failures.cause_of) for a in activities]
    rows = _named_rows(activities, groups)
    if any(None in group for group in groups):
        rows.append(_row("(no cause a rule can name)", activities, [group.get(None, ()) for group in groups]))
    return section(
        "Failed calls by cause",
        "A call without a cause is not a mistake: it is often a red check or a search that found nothing. "
        "Calls that were refused are not here.",
        table(("cause", *COUNTS), rows))


def _refusals(scope: Scope, activities: Sequence[Activity]) -> str:
    groups = [_sessions_by(scope, a, insights_failures.REFUSED, lambda head, _: insights_failures.rule_of(head))
              for a in activities]
    rows = _named_rows(activities, groups)
    left = f" {len(rows) - scope.top} more rules are left out." if len(rows) > scope.top else ""
    return section(
        "Refusals by rule",
        f"The first sentence of each refusal, with {insights_failures.PLACEHOLDER} for paths and quoted text. "
        f"The text of a refusal in a form the harness does not write is not shown.{left}",
        table(("rule", *COUNTS), rows[: scope.top]))


def detail(scope: Scope) -> str:
    now, before = activities = [insights_sessions.read(scope, window) for window in scope.windows]
    rows = []
    for name, paths in Projects(activities, scope.top).groups():
        sides = [(a, a.in_project(paths)) for a in (now, before)]
        sessions = " / ".join(str(len(own)) for _, own in sides)
        subagents = " / ".join(str(sum(a.subagents.get(s.id, 0) for s in own)) for a, own in sides)
        rates = [pair(*(a.rate(signal, own) for a, own in sides), Unit.RATE) for signal in SIGNALS]
        rows.append((name, sessions, subagents, *rates))
    listed = {session.id for session in now.sessions}
    since, until = scope.window.stamps
    flagged = [row for row in insights_signals.flagged(scope.con, since=since, until=until, top=None)
               if row["session_id"] in listed][: scope.top]
    return "\n\n".join([
        _causes(scope, activities),
        _refusals(scope, activities),
        section(
            "Projects",
            f"Sessions from {insights_sessions.span([s.started for s in now.sessions])}. This window / the one before. "
            "Signals are a rate per 10 sessions of any kind, those of their subagents included.",
            table(("project", "sessions", "subagents", *SIGNALS), rows)),
        section(
            "Flagged sessions",
            "Those with the most interrupts, rejections, corrections, not-understood prompts and repeated failures.",
            "\n".join(f"- rank {row['rank']}  {insights_signals.format_flagged(row)}" for row in flagged) or "None."),
    ])


AREA = Area(
    name="mistakes",
    question="What do agents keep getting wrong, and what stops them?",
    numbers=numbers,
    detail=detail,
    when_it_moves=(
        "the table of causes, because a cause is fixed once for every session: a glob without a match in the shell's "
        "options, a call that is always wrong in a hook that says what to do instead, a wrong way to work in the skill "
        "that teaches it",
        "the digest of the first three flagged sessions",
        "`git log -- bkf/tooling/*guard*.py bkf/tooling/*hook*.py`: a new guard raises the refusals without a new mistake",
    ),
)
