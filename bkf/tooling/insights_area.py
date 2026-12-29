from __future__ import annotations

import statistics
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, NamedTuple

MAX_NUMBERS = 5
CLIP = 200
NO_DATA = "no data"
OTHER = "(other)"
UNKNOWN = "(unknown)"


@dataclass(frozen=True)
class Window:
    since: datetime
    until: datetime

    @property
    def stamps(self) -> list[str]:
        return [moment.strftime("%Y-%m-%dT%H:%M:%S") for moment in (self.since, self.until)]

    @property
    def days(self) -> float:
        return (self.until - self.since).total_seconds() / 86400

    def just_before(self) -> Window:
        return Window(self.since - (self.until - self.since), self.since)


@dataclass(frozen=True)
class Scope:
    con: Any
    window: Window
    previous: Window
    exclude: tuple[str, ...]
    top: int

    @property
    def windows(self) -> tuple[Window, Window]:
        return self.window, self.previous

    def excluded(self, project: str | None) -> bool:
        return any(text in (project or "") for text in self.exclude)


class Unit(Enum):
    PERCENT = "percent"
    RATE = "rate"
    TOKENS = "tokens"
    MILLIONS = "millions"
    SECONDS = "seconds"
    HOURS = "hours"
    COUNT = "count"


class Measure(NamedTuple):
    value: float | None
    count: int


@dataclass(frozen=True)
class Number:
    label: str
    unit: Unit
    rests_on: str
    now: Measure
    before: Measure


@dataclass(frozen=True)
class Area:
    name: str
    question: str
    numbers: Callable[[Scope], Sequence[Number]]
    detail: Callable[[Scope], str]
    when_it_moves: tuple[str, ...]
    on_page: Callable[[Scope], str] | None = None


def share(part: float, whole: float) -> Measure:
    return Measure(100 * part / whole if whole else None, int(whole))


def per_ten(total: float, sessions: int) -> Measure:
    return Measure(total * 10 / sessions if sessions else None, sessions)


def median(values: Sequence[float]) -> Measure:
    return Measure(statistics.median(values) if values else None, len(values))


def p90(values: Sequence[float]) -> Measure:
    if len(values) < 2:
        return median(values)
    return Measure(statistics.quantiles(values, n=10, method="inclusive")[-1], len(values))


def total(values: Sequence[float]) -> Measure:
    return Measure(sum(values) if values else None, len(values))


def mean(values: Sequence[float]) -> Measure:
    return Measure(statistics.fmean(values) if values else None, len(values))


def tally(part: int, whole: int) -> Measure:
    return Measure(part if whole else None, whole)


def shown(measure: Measure, unit: Unit) -> str:
    value = measure.value
    if value is None:
        return "-"
    if unit is Unit.PERCENT:
        return f"{value:.0f}%"
    if unit is Unit.RATE:
        return f"{value:.1f}"
    if unit is Unit.TOKENS:
        return f"{value / 1000:.0f}k"
    if unit is Unit.MILLIONS:
        return f"{value / 1e6:.1f}M"
    if unit is Unit.SECONDS:
        return f"{value:.0f}s"
    if unit is Unit.HOURS:
        return f"{value / 3600:.1f}h"
    return f"{value:.0f}"


def pair(now: Measure, before: Measure, unit: Unit) -> str:
    return f"{shown(now, unit)} / {shown(before, unit)}"


def table(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> str:
    if not rows:
        return "None."
    cells = [[str(cell).replace("|", "\\|") for cell in row] for row in (headers, *rows)]
    widths = [max(3, *(len(row[column]) for row in cells)) for column in range(len(headers))]

    def line(row: Sequence[str]) -> str:
        return "| " + " | ".join(cell.ljust(width) for cell, width in zip(row, widths)) + " |"

    return "\n".join([line(cells[0]), line(["-" * width for width in widths]), *map(line, cells[1:])])


def measures(rows: Sequence[tuple[str, Unit, Measure, Measure]]) -> str:
    def cell(measure: Measure, unit: Unit) -> str:
        return NO_DATA if measure.value is None else f"{shown(measure, unit)} ({measure.count})"

    return table(("number", "this window", "the one before"),
                 [(label, cell(now, unit), cell(before, unit)) for label, unit, now, before in rows])


def numbers_table(numbers: Sequence[Number]) -> str:
    return measures([(f"{n.label} (of {n.rests_on})", n.unit, n.now, n.before) for n in numbers])


def clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= CLIP else text[: CLIP - 1] + "…"


def short_names(projects: Sequence[str]) -> dict[str, str]:
    def tail(project: str, depth: int) -> str:
        parts = [part for part in project.split("/") if part]
        return "/".join(parts[-depth:]) if parts else UNKNOWN

    firsts = Counter(tail(project, 1) for project in projects)
    return {project: tail(project, 2 if firsts[tail(project, 1)] > 1 else 1) for project in projects}


def section(title: str, *blocks: str) -> str:
    return "\n\n".join([f"## {title}", *blocks])
