from __future__ import annotations

import re
import subprocess
from datetime import date
from pathlib import Path
from typing import NamedTuple

import bkf_store
import insights_notes
from insights_area import Area, Measure, Number, Scope, Unit, Window, clip, section, tally

FILES = ("feedback.md", "ideas.md")
ENTRY = re.compile(r"^## (?:(\d{4}-\d{2}-\d{2})\W*)?(.*)$", re.M)


class Entry(NamedTuple):
    file: str
    repository: str
    path: str
    noted: date | None
    title: str


def _repositories(scope: Scope) -> list[str]:
    projects = [project for (project,) in scope.con.execute(
        "SELECT DISTINCT project FROM sessions WHERE agent_id = '' AND started_at >= ? AND started_at < ? "
        "AND project <> ''", scope.window.stamps).fetchall() if not scope.excluded(project)]
    found = {bkf_store.git_repo(project) for project in projects if Path(project).is_dir()}
    return sorted(repository for repository in found if repository is not None and not scope.excluded(repository))


def _tracked(repository: str) -> list[str]:
    listed = subprocess.run(
        ["git", "-C", repository, "ls-files", "-z", "--", *(f":(glob)**/{name}" for name in FILES)],
        capture_output=True, text=True, check=True).stdout
    return [path for path in listed.split("\0") if path]


def _day(text: str | None) -> date | None:
    try:
        return date.fromisoformat(text) if text else None
    except ValueError:
        return None


def _entries(scope: Scope) -> list[Entry]:
    entries = []
    for repository in _repositories(scope):
        for path in _tracked(repository):
            try:
                text = (Path(repository) / path).read_text(encoding="utf-8", errors="replace")
            except FileNotFoundError:
                continue
            entries += [Entry(Path(path).name, Path(repository).name, path, _day(noted), title)
                        for noted, title in ENTRY.findall(text)]
    return entries


def _noted_in(entry: Entry, window: Window) -> bool:
    return entry.noted is not None and window.since.date() < entry.noted <= window.until.date()


def numbers(scope: Scope) -> list[Number]:
    followups = insights_notes.followups(scope.con)
    decisions = insights_notes.decisions(scope.con)
    entries = _entries(scope)

    def still_open(window: Window) -> list[insights_notes.Note]:
        return [note for note in followups if insights_notes.open_at_end(note, window)]

    def ever(notes, window: Window) -> int:
        return sum(note.created_at < window.stamps[1] for note in notes)

    def decided(window: Window) -> Measure:
        since, until = window.stamps
        return tally(sum(since <= note.created_at < until for note in decisions), ever(decisions, window))

    def logged(name: str, window: Window) -> Measure:
        own = [entry for entry in entries if entry.file == name]
        return tally(sum(_noted_in(entry, window) for entry in own), len(own))

    def number(label: str, rests_on: str, measure) -> Number:
        return Number(label, Unit.COUNT, rests_on, *(measure(window) for window in scope.windows))

    return [
        number("follow-ups open", "follow-ups noted so far", lambda w: tally(len(still_open(w)), ever(followups, w))),
        number("follow-ups due", "follow-ups open", lambda w: tally(
            sum(insights_notes.is_due(note, w) for note in still_open(w)), len(still_open(w)))),
        number("decisions noted", "decisions noted so far", decided),
        number("problems logged and not settled", "entries of feedback.md", lambda w: logged("feedback.md", w)),
        number("ideas logged and not settled", "entries of ideas.md", lambda w: logged("ideas.md", w)),
    ]


def detail(scope: Scope) -> str:
    entries = _entries(scope)
    blocks = [
        section("Open follow-ups", "\n".join(insights_notes.followup_lines(scope)) or "None."),
        section("Decisions since the window before", "\n".join(insights_notes.decision_lines(scope)) or "None."),
    ]
    for name in FILES:
        own = sorted((entry for entry in entries if entry.file == name),
                     key=lambda entry: (entry.noted or date.min, entry.repository), reverse=True)
        lines = [f"- {entry.noted or 'undated'} {entry.repository} ({entry.path}): {clip(entry.title)}"
                 for entry in own[: scope.top]]
        lines += insights_notes.left_out(len(own), scope.top)
        blocks.append(section(f"Entries of {name}", "\n".join(lines) or "None."))
    return "\n\n".join(blocks)


AREA = Area(
    name="follow-ups",
    question="What was left to look at again, and what is waiting for Bernardo to decide?",
    numbers=numbers,
    detail=detail,
    when_it_moves=(
        "the follow-ups that are due: read the area each one names before closing it",
        "the entry itself, in the file and repository listed",
    ),
)
