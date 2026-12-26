from __future__ import annotations

from datetime import date
from typing import Any, NamedTuple

import bkf_store
from insights_area import Scope, Window, clip

DECISION = "decision"
FOLLOWUP = "followup"


class NoteError(Exception):
    pass


class Note(NamedTuple):
    id: int
    kind: str
    area: str
    text: str
    created_at: str
    due_on: str | None
    done_at: str | None


def add(con: Any, kind: str, area: str, text: str, now: Any, due: date | None = None) -> int:
    number = con.execute("SELECT coalesce(max(id), 0) + 1 FROM notes").fetchone()[0]
    con.execute("INSERT INTO notes VALUES (?, ?, ?, ?, ?, ?, NULL)",
                [number, kind, area, text, now.strftime(bkf_store.STAMP_FORMAT), due.isoformat() if due else None])
    return number


def close(con: Any, number: int, now: Any) -> Note:
    found = con.execute("SELECT * FROM notes WHERE id = ? AND kind = ?", [number, FOLLOWUP]).fetchone()
    if found is None:
        raise NoteError(f"no follow-up has the ID {number}; bkf insights report follow-ups lists the open ones")
    con.execute("UPDATE notes SET done_at = ? WHERE id = ? AND done_at IS NULL",
                [now.strftime(bkf_store.STAMP_FORMAT), number])
    return Note(*found)


def followups(con: Any, area: str | None = None) -> list[Note]:
    return _notes(con, FOLLOWUP, area)


def decisions(con: Any, area: str | None = None) -> list[Note]:
    return _notes(con, DECISION, area)


def _notes(con: Any, kind: str, area: str | None) -> list[Note]:
    return [Note(*row) for row in con.execute(
        "SELECT * FROM notes WHERE kind = ? AND (? IS NULL OR area = ?) ORDER BY id", [kind, area, area]).fetchall()]


def open_at_end(note: Note, window: Window) -> bool:
    until = window.stamps[1]
    return note.created_at < until and (note.done_at is None or note.done_at >= until)


def is_due(note: Note, window: Window) -> bool:
    return note.due_on is not None and note.due_on <= window.until.date().isoformat()


def followup_lines(scope: Scope, area: str | None = None) -> list[str]:
    still_open = [note for note in followups(scope.con, area) if note.done_at is None]
    still_open.sort(key=lambda note: (note.due_on is None, note.due_on or "", note.id))
    lines = []
    for note in still_open[: scope.top]:
        due = "" if note.due_on is None else \
            f", due {note.due_on}" if is_due(note, scope.window) else f", for {note.due_on}"
        lines.append(f"- {note.id} ({note.area}, noted {note.created_at[:10]}{due}): {clip(note.text)}")
    return lines + left_out(len(still_open), scope.top)


def decision_lines(scope: Scope, area: str | None = None) -> list[str]:
    recent = [note for note in decisions(scope.con, area) if note.created_at >= scope.previous.stamps[0]]
    lines = [f"- {note.created_at[:10]} ({note.area}): {clip(note.text)}" for note in recent[::-1][: scope.top]]
    return lines + left_out(len(recent), scope.top)


def left_out(count: int, top: int) -> list[str]:
    return [f"- and {count - top} more"] if count > top else []
