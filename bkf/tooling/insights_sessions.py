from __future__ import annotations

from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass
from typing import NamedTuple

import insights_signals
from insights_area import OTHER, Measure, Scope, Window, per_ten, short_names


class Session(NamedTuple):
    id: str
    project: str
    started: str
    ended: str | None


class Prompt(NamedTuple):
    ts: str
    project: str
    session_id: str
    text: str
    source: str


@dataclass(frozen=True)
class Activity:
    sessions: tuple[Session, ...]
    interactive: frozenset[str]
    scored: frozenset[str]
    scores: dict[str, dict[str, float]]
    subagents: dict[str, int]
    prompts: tuple[Prompt, ...]
    sent: int

    def in_project(self, projects: Collection[str]) -> list[Session]:
        return [session for session in self.sessions if session.project in projects]

    def rate(self, signal: str, sessions: Collection[Session], interactive: bool = False) -> Measure:
        rated = [s.id for s in sessions if s.id in self.scored and (not interactive or s.id in self.interactive)]
        return per_ten(sum(self.scores.get(sid, {}).get(signal, 0) for sid in rated), len(rated))


def read(scope: Scope, window: Window) -> Activity:
    con = scope.con
    sessions = tuple(Session(*row) for row in con.execute(
        "SELECT session_id, coalesce(project, ''), started_at, ended_at FROM sessions "
        "WHERE agent_id = '' AND started_at >= ? AND started_at < ? ORDER BY started_at, session_id", window.stamps,
    ).fetchall() if not scope.excluded(row[1]))
    scores: dict[str, dict[str, float]] = {}
    for sid, name, value in con.execute(
        "SELECT session_id, name, sum(value) FROM scores WHERE source = 'signal' AND version = ? "
        "GROUP BY session_id, name", [insights_signals.SIGNALS_VERSION],
    ).fetchall():
        scores.setdefault(sid, {})[name] = value
    computed = insights_signals.computed_at(con)
    prompts = []
    sent = 0
    for *prompt, sent_by in con.execute(
        "SELECT p.ts, CASE WHEN s.session_id IS NULL THEN coalesce(p.project, '') ELSE coalesce(s.project, '') END, "
        "p.session_id, p.text, coalesce(p.source, 'claude-code'), p.sent_by FROM typed_prompts p "
        "LEFT JOIN sessions s ON s.session_id = p.session_id AND s.agent_id = '' "
        "WHERE p.ts >= ? AND p.ts < ? ORDER BY p.ts, p.session_id, p.text", window.stamps,
    ).fetchall():
        typed = Prompt(*prompt)
        if scope.excluded(typed.project):
            continue
        if sent_by is None:
            prompts.append(typed)
        else:
            sent += 1
    return Activity(
        sessions=sessions,
        interactive=frozenset(row[0] for row in con.execute(
            "SELECT DISTINCT session_id FROM typed_prompts WHERE sent_by IS NULL").fetchall()),
        scored=frozenset(s.id for s in sessions if computed is not None and s.started <= computed),
        scores=scores,
        subagents=dict(con.execute(
            "SELECT session_id, count(*) FROM sessions WHERE agent_id <> '' GROUP BY session_id").fetchall()),
        prompts=tuple(prompts),
        sent=sent,
    )


class Projects:
    def __init__(self, activities: Collection[Activity], top: int) -> None:
        seen = Counter()
        for activity in activities:
            seen.update(session.project for session in activity.sessions)
            seen.update({prompt.project: 0 for prompt in activity.prompts})
        ranked = sorted(seen, key=lambda project: (-seen[project], project))
        self.folded = tuple(ranked[top:])
        self.names = short_names(ranked[:top])

    def label(self, project: str) -> str:
        return self.names.get(project, OTHER)

    def groups(self) -> list[tuple[str, tuple[str, ...]]]:
        groups = [(name, (project,)) for project, name in self.names.items()]
        if self.folded:
            groups.append((f"(other: {len(self.folded)} projects)", self.folded))
        return groups


def span(stamps: Collection[str]) -> str:
    return f"{min(stamps)[:16]} to {max(stamps)[:16]}" if stamps else "none"
