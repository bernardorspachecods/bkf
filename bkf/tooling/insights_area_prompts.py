from __future__ import annotations

import re
from collections import Counter
from typing import NamedTuple

import insights_repeats
import insights_sessions
import insights_signals
from insights_area import (Area, Measure, Number, Scope, Unit, clip, measures, pair, section, share, table, tally)
from insights_sessions import Activity, Projects

EXAMPLES = 3
PER_PROJECT_CLUSTERS = 5
SIGNALS = ("go_aheads", "corrections", "not_understood", "interrupts", "user_rejections")
SLASH_COMMAND = re.compile(r"^/[\w:.-]+$")
INTERACTIVE = "10 sessions he typed in"


class Member(NamedTuple):
    cluster_id: int
    session_id: str
    ts: str
    similarity: float
    project: str
    text: str


def _latest_run(con):
    return con.execute("SELECT run_id, created_at, threshold, min_sessions, prompts FROM cluster_runs "
                       "ORDER BY run_id DESC LIMIT 1").fetchone()


def _members(con, run_id, activity: Activity) -> list[Member]:
    typed = {}
    for prompt in activity.prompts:
        typed.setdefault((prompt.session_id, prompt.ts), prompt)
    return [
        Member(cluster, sid, ts, similarity, typed[sid, ts].project, typed[sid, ts].text)
        for cluster, sid, ts, similarity in con.execute(
            "SELECT cluster_id, session_id, ts, max(similarity) FROM cluster_members WHERE run_id = ? "
            "GROUP BY cluster_id, session_id, ts ORDER BY cluster_id, session_id, ts", [run_id]).fetchall()
        if (sid, ts) in typed
    ]


def _repeated(scope: Scope, activity: Activity) -> Measure:
    run = _latest_run(scope.con)
    if run is None:
        return Measure(None, 0)
    clustered = {(p.session_id, p.ts) for p in activity.prompts
                 if p.ts <= run[1] and insights_repeats.comparable(p.text) is not None}
    members = {(m.session_id, m.ts) for m in _members(scope.con, run[0], activity)}
    return share(len(clustered & members), len(clustered))


def numbers(scope: Scope) -> list[Number]:
    now, before = (insights_sessions.read(scope, window) for window in scope.windows)

    def rate(label, signal):
        return Number(label, Unit.RATE, INTERACTIVE, *(a.rate(signal, a.sessions, interactive=True)
                                                          for a in (now, before)))

    return [
        Number("prompts that repeat what he typed in other sessions", Unit.PERCENT, "prompts long enough",
               _repeated(scope, now), _repeated(scope, before)),
        rate("corrections", "corrections"),
        rate("interruptions", "interrupts"),
        rate("tool calls he rejected", "user_rejections"),
        rate("approvals with nothing else to say", "go_aheads"),
    ]


def _typed(now: Activity, before: Activity) -> str:
    sources = sorted({p.source for a in (now, before) for p in a.prompts})
    everything = [len(a.prompts) + a.sent for a in (now, before)]
    rows = [(f"typed in {source}", Unit.COUNT,
             *(tally(sum(p.source == source for p in a.prompts), len(a.prompts)) for a in (now, before)))
            for source in sources]
    rows.append(("sent by bkf, counted nowhere else", Unit.COUNT,
                 *(tally(a.sent, whole) for a, whole in zip((now, before), everything))))
    return section("Prompts", f"Typed from {insights_sessions.span([p.ts for p in now.prompts])}.", measures(rows))


def _projects(now: Activity, before: Activity, projects: Projects) -> str:
    rows = []
    for name, paths in projects.groups():
        sides = [(a, a.in_project(paths)) for a in (now, before)]
        counts = [[len(sessions), sum(s.id in a.interactive for s in sessions),
                   sum(p.project in paths for p in a.prompts)] for a, sessions in sides]
        rates = [pair(*(a.rate(signal, sessions, interactive=True) for a, sessions in sides), Unit.RATE)
                 for signal in SIGNALS]
        rows.append((name, *(f"{n} / {b}" for n, b in zip(*counts)), *rates))
    return section(
        "Projects",
        "This window / the one before. Signals are a rate per 10 interactive sessions, those with typed prompts. "
        "A prompt counts for the project of its session.",
        table(("project", "sessions", "interactive", "prompts", *SIGNALS), rows))


def _clusters(members: list[Member], before: Counter[int]) -> list[str]:
    by_cluster: dict[int, list[Member]] = {}
    for member in members:
        by_cluster.setdefault(member.cluster_id, []).append(member)
    ranked = sorted(by_cluster.items(), key=lambda c: (-len({m.session_id for m in c[1]}), -len(c[1]), c[0]))
    blocks = []
    for cluster_id, found in ranked:
        closest = sorted(found, key=lambda m: (-m.similarity, m.ts, m.session_id))[:EXAMPLES]
        blocks.append("\n".join([
            f"- {len({m.session_id for m in found})} sessions, {len(found)} prompts ({before[cluster_id]} before), "
            f"{len({m.project for m in found})} projects, "
            f"{min(m.ts for m in found)[:10]} to {max(m.ts for m in found)[:10]}",
            *(f"  - {clip(m.text)}" for m in closest)]))
    return blocks


def _repeats(scope: Scope, now: Activity, before: Activity, projects: Projects) -> str:
    run = _latest_run(scope.con)
    if run is None:
        return section("Repeated prompts", "No clustering run yet: run `bkf insights repeats`.")
    run_id, created, threshold, min_sessions, prompts = run
    members, earlier = (_members(scope.con, run_id, activity) for activity in (now, before))
    blocks = [
        f"Clustering run {run_id} of {created[:10]}: threshold {threshold}, at least {min_sessions} sessions, "
        f"{prompts} prompts clustered. Counts are of this window; examples are the prompts closest to the centroid.",
        "\n".join(_clusters(members, Counter(m.cluster_id for m in earlier))[: scope.top]) or "None.",
    ]
    for name, paths in projects.groups():
        own = [[m for m in found if m.project in paths] for found in (members, earlier)]
        if own[0]:
            found = _clusters(own[0], Counter(m.cluster_id for m in own[1]))[:PER_PROJECT_CLUSTERS]
            blocks += [f"### {name}", "\n".join(found)]
    return section("Repeated prompts", *blocks)


def _go_ahead(text: str) -> str | None:
    return " ".join(text.lower().split()) if insights_signals.is_go_ahead(text) else None


def _slash_command(text: str) -> str | None:
    words = text.split()
    return words[0] if words and SLASH_COMMAND.match(words[0]) else None


def _counted(title: str, key, scope: Scope, now: Activity, before: Activity, projects: Projects) -> str:
    per_key: dict[str, Counter[str]] = {}
    for prompt in now.prompts:
        if (name := key(prompt.text)) is not None:
            per_key.setdefault(name, Counter())[projects.label(prompt.project)] += 1
    earlier = Counter(key(prompt.text) for prompt in before.prompts)
    rows = [(name, counts.total(), earlier[name],
             ", ".join(f"{p} {n}" for p, n in sorted(counts.items(), key=lambda c: (-c[1], c[0]))))
            for name, counts in sorted(per_key.items(), key=lambda k: (-k[1].total(), k[0]))]
    return section(title, table(("prompt", "count", "before", "per project"), rows[: scope.top]))


def detail(scope: Scope) -> str:
    now, before = (insights_sessions.read(scope, window) for window in scope.windows)
    projects = Projects((now, before), scope.top)
    return "\n\n".join([
        _typed(now, before),
        _projects(now, before, projects),
        _repeats(scope, now, before, projects),
        _counted("Go-aheads", _go_ahead, scope, now, before, projects),
        _counted("Slash commands", _slash_command, scope, now, before, projects),
    ])


AREA = Area(
    name="prompts",
    question="What does Bernardo repeat, correct, interrupt or approve, and could a rule or a tool do it for him?",
    numbers=numbers,
    detail=detail,
    when_it_moves=(
        "the examples under Repeated prompts, then `git log -- agent-skills bkf/tooling` for a skill or hook that "
        "should already have answered them",
        "`bkf insights flagged`, then the digest of a session it lists, for what a correction or an interruption was about",
    ),
)
