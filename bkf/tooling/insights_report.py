from __future__ import annotations

from importlib import import_module
from pathlib import Path

import bkf_store
import insights_notes
from insights_area import Area, Scope, numbers_table, section

AREAS: tuple[Area, ...] = tuple(import_module(module).AREA for module in (
    "insights_area_agentic_work",
    "insights_area_prompts",
    "insights_area_mistakes",
    "insights_area_checks",
    "insights_area_follow_ups",
))


def area_named(name: str) -> Area:
    return next(area for area in AREAS if area.name == name)


def _header(scope: Scope, db_path: str | Path) -> str:
    read, bad = scope.con.execute(
        "SELECT max(ingested_at), count(*) FILTER (WHERE bad_lines > 0) FROM sources").fetchone()
    since, until = (stamp.replace("T", " ")[:16] for stamp in scope.window.stamps)
    excluded = f" Projects left out: {', '.join(scope.exclude)}." if scope.exclude else ""
    last_read = f"last read {read[:16].replace('T', ' ')}" if read else "never filled"
    return (f"From {since} to {until} UTC, beside the {scope.window.days:g} days before. In brackets, the count a value "
            f"rests on.{excluded}\nArchive: {db_path}, {last_read}, {bad} files with bad lines.")


def build_page(scope: Scope, db_path: str | Path) -> str:
    blocks = [f"# Review of the harness, {scope.window.until.date()}", _header(scope, db_path)]
    for area in AREAS:
        blocks += [f"## {area.name}\n{area.question} Detail: `bkf insights report {area.name}`",
                   numbers_table(area.numbers(scope))]
        if area.on_page is not None:
            blocks.append(area.on_page(scope))
    return "\n\n".join(blocks) + "\n"


def build_area(scope: Scope, db_path: str | Path, area: Area) -> str:
    notes = [*insights_notes.followup_lines(scope, area.name), *insights_notes.decision_lines(scope, area.name)]
    return "\n\n".join([
        f"# {area.name}, {scope.window.until.date()}", _header(scope, db_path), area.question,
        numbers_table(area.numbers(scope)), area.detail(scope),
        section("Follow-ups open and decisions noted here", "\n".join(notes) or "None."),
        section("Read when a number moves", "\n".join(f"- {source}" for source in area.when_it_moves)),
    ]) + "\n"


def write(scope: Scope, db_path: str | Path, area: Area | None = None) -> tuple[str, Path]:
    text = build_page(scope, db_path) if area is None else build_area(scope, db_path, area)
    name = scope.window.until.date().isoformat() + (f"-{area.name}" if area else "")
    path = bkf_store.store_dir() / "insights" / "reports" / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return text, path
