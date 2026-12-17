from __future__ import annotations

import re
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import NamedTuple

import insights_repeats
import insights_signals
import insights_store

CLIP = 200
EXAMPLES = 3
PER_PROJECT_CLUSTERS = 5
AGENT_SIGNALS = ("guard_denials", "error_loops")
SLASH_COMMAND = re.compile(r"^/[\w:.-]+$")


class Member(NamedTuple):
    cluster_id: int
    session_id: str
    ts: str
    similarity: float
    project: str
    text: str


def clip(text):
    text = " ".join(text.split())
    return text if len(text) <= CLIP else text[: CLIP - 1] + "…"


def _table(headers, rows):
    def line(cells):
        return "| " + " | ".join(str(c).replace("|", "\\|") for c in cells) + " |"

    return "\n".join([line(headers), line("---" for _ in headers), *(line(r) for r in rows)])


def _excluded(project, exclude):
    return any(text in (project or "") for text in exclude)


def _rate(total, sessions):
    return f"{total * 10 / sessions:.1f}" if sessions else "-"


class _Data:
    def __init__(self, con, cutoff, split, exclude):
        self.split = split
        main = con.execute(
            "SELECT session_id, project, started_at, ended_at FROM sessions WHERE agent_id = ''"
        ).fetchall()
        self.sessions = [
            (sid, project or "", started, ended) for sid, project, started, ended in main
            if started and started >= cutoff and not _excluded(project, exclude)
        ]
        self.session_ids = {s[0] for s in self.sessions}
        self.interactive = {r[0] for r in con.execute("SELECT DISTINCT session_id FROM typed_prompts").fetchall()}
        self.subagents = dict(con.execute(
            "SELECT session_id, count(*) FROM sessions WHERE agent_id <> '' GROUP BY session_id"
        ).fetchall())
        self.scores = {}
        for sid, name, value in con.execute(
            "SELECT session_id, name, sum(value) FROM scores WHERE source = 'signal' AND version = ? "
            "GROUP BY session_id, name", [insights_signals.SIGNALS_VERSION],
        ).fetchall():
            self.scores.setdefault(sid, {})[name] = value
        self.signal_names = sorted({n for per in self.scores.values() for n in per})
        self.prompts = [
            (ts, project or "", session_id, text)
            for ts, project, session_id, text in con.execute(
                "SELECT ts, project, session_id, text FROM typed_prompts ORDER BY ts, session_id, text"
            ).fetchall()
            if ts >= cutoff and not _excluded(project, exclude)
        ]

    def period(self, stamp):
        if not self.split:
            return ""
        return "before" if stamp < self.split else "from"


def _project_rows(data):
    groups = {}

    def group(project, period):
        return groups.setdefault((project, period), {
            "sessions": [], "prompts": 0,
        })

    for sid, project, started, _ended in data.sessions:
        group(project, data.period(started))["sessions"].append(sid)
    for ts, project, _sid, _text in data.prompts:
        group(project, data.period(ts))["prompts"] += 1
    rows = []
    for (project, period), g in sorted(groups.items()):
        ids = g["sessions"]
        interactive = [s for s in ids if s in data.interactive]
        row = [project or "(unknown)"]
        if data.split:
            row.append(period)
        row += [len(ids), len(interactive), g["prompts"], sum(data.subagents.get(s, 0) for s in ids)]
        for name in data.signal_names:
            row.append(_rate(sum(data.scores.get(s, {}).get(name, 0) for s in interactive), len(interactive)))
        for name in AGENT_SIGNALS:
            row.append(_rate(sum(data.scores.get(s, {}).get(name, 0) for s in ids), len(ids)))
        rows.append(row)
    return rows


def _projects_section(data):
    headers = ["project"] + (["period"] if data.split else [])
    headers += ["sessions", "interactive", "prompts", "subagents"]
    headers += [f"{n}/10i" for n in data.signal_names] + [f"{n}/10s" for n in AGENT_SIGNALS]
    rows = _project_rows(data)
    legend = (
        "Main transcripts only. `interactive` sessions are those with typed prompts. "
        "`/10i` is the signal rate per 10 interactive sessions, counting only their signals; "
        "`/10s` is the rate per 10 sessions of any kind, subagent signals included."
    )
    if data.split:
        legend += f" `before` is earlier than {data.split}, `from` is that date or later."
    body = _table(headers, rows) if rows else "None."
    return f"## Projects\n\n{legend}\n\n{body}"


def _one_text_per_member(members):
    kept = {}
    for member in members:
        kept.setdefault((member.cluster_id, member.session_id, member.ts), member)
    return list(kept.values())


def _members(con, cutoff, exclude):
    run = con.execute("SELECT max(run_id) FROM cluster_runs").fetchone()[0]
    if run is None:
        return None, []
    rows = con.execute(
        "SELECT m.cluster_id, m.session_id, m.ts, m.similarity, coalesce(p.project, ''), coalesce(p.text, '') "
        "FROM cluster_members m LEFT JOIN typed_prompts p ON p.session_id = m.session_id AND p.ts = m.ts "
        "WHERE m.run_id = ? ORDER BY m.cluster_id, m.session_id, m.ts, p.text", [run],
    ).fetchall()
    in_scope = (Member(*row) for row in rows)
    in_scope = (m for m in in_scope if m.ts >= cutoff and not _excluded(m.project, exclude))
    return run, _one_text_per_member(in_scope)


def _summaries(members):
    by_cluster = {}
    for m in members:
        by_cluster.setdefault(m.cluster_id, []).append(m)
    out = []
    for cluster_id, ms in by_cluster.items():
        closest = sorted(ms, key=lambda m: (-m.similarity, m.ts, m.session_id))[:EXAMPLES]
        out.append({
            "id": cluster_id, "sessions": len({m.session_id for m in ms}), "prompts": len(ms),
            "projects": len({m.project for m in ms}), "first": min(m.ts for m in ms)[:10],
            "last": max(m.ts for m in ms)[:10], "examples": [clip(m.text) for m in closest],
        })
    out.sort(key=lambda c: (-c["sessions"], -c["prompts"], c["id"]))
    return out


def _cluster_lines(clusters):
    lines = []
    for c in clusters:
        lines.append(
            f"- {c['sessions']} sessions, {c['prompts']} prompts, {c['projects']} projects, "
            f"{c['first']} to {c['last']}"
        )
        lines += [f"  - {text}" for text in c["examples"]]
    return lines


def _repeats_section(con, cutoff, exclude, top):
    run, members = _members(con, cutoff, exclude)
    if run is None:
        return "## Repeated prompts\n\nNo clustering run yet: run `bkf insights repeats`."
    info = con.execute(
        "SELECT threshold, min_sessions, prompts FROM cluster_runs WHERE run_id = ?", [run]
    ).fetchone()
    lines = [
        "## Repeated prompts", "",
        f"Clustering run {run}: threshold {info[0]}, at least {info[1]} sessions, {info[2]} prompts clustered. "
        "Sessions, prompts and dates count only the period and projects of this report. "
        "Examples are the prompts closest to the centroid.", "",
    ]
    clusters = _summaries(members)[:top]
    lines += _cluster_lines(clusters) or ["None."]
    by_project = {}
    for m in members:
        by_project.setdefault(m.project, []).append(m)
    for project in sorted(by_project):
        lines += ["", f"### {project or '(unknown)'}", ""]
        lines += _cluster_lines(_summaries(by_project[project])[:PER_PROJECT_CLUSTERS])
    return "\n".join(lines)


def _counts_by_project(items):
    per_key = {}
    for key, project in items:
        per_key.setdefault(key, Counter())[project or "(unknown)"] += 1
    rows = []
    for key, counts in per_key.items():
        detail = ", ".join(f"{p} {n}" for p, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
        rows.append((key, sum(counts.values()), detail))
    rows.sort(key=lambda r: (-r[1], r[0]))
    return rows


def _commands_section(data, top):
    go = [(" ".join(text.lower().split()), project) for _ts, project, _sid, text in data.prompts
          if insights_signals.is_go_ahead(text)]
    slash = []
    for _ts, project, _sid, text in data.prompts:
        words = text.split()
        if words and SLASH_COMMAND.match(words[0]):
            slash.append((words[0], project))
    headers = ["prompt", "count", "per project"]
    parts = ["## Go-aheads and slash commands", "", "### Go-aheads", ""]
    parts.append(_table(headers, _counts_by_project(go)[:top]) if go else "None.")
    parts += ["", "### Slash commands", ""]
    parts.append(_table(["command", "count", "per project"], _counts_by_project(slash)[:top]) if slash else "None.")
    return "\n".join(parts)


def _flagged_section(con, data, top):
    rows = insights_signals.flagged(con, top=None)
    rows = [r for r in rows if r["session_id"] in data.session_ids][:top]
    lines = ["## Flagged sessions", "", "Sessions with the most interrupts, rejections, corrections, "
             "not-understood prompts and error loops.", ""]
    lines += [f"- rank {r['rank']}  {insights_signals.format_flagged(r)}" for r in rows] or ["None."]
    return "\n".join(lines)


def _span(low, high):
    return f"{min(low)} to {max(high)}" if low else "none"


def _header(con, db_path, data, days, split, exclude, now):
    starts = [s[2] for s in data.sessions]
    ends = [s[3] for s in data.sessions if s[3]]
    stamps = [p[0] for p in data.prompts]
    counts = ", ".join(
        f"{table} {con.execute(f'SELECT count(*) FROM {table}').fetchone()[0]}"
        for table in insights_store.COLUMNS
    )
    bad = con.execute("SELECT path, bad_lines FROM sources WHERE bad_lines > 0 ORDER BY path").fetchall()
    lines = [
        f"# Insights report {now.date().isoformat()}", "",
        f"- Database: {db_path}",
        f"- Period: last {days} days, from {(now - timedelta(days=days)).date().isoformat()}",
        f"- Sessions in the period: {_span(starts, ends or starts)}",
        f"- Typed prompts in the period: {_span(stamps, stamps)}",
        f"- Rows in the database: {counts}",
        "- Files with bad lines: " + ("; ".join(f"{p} ({n})" for p, n in bad) if bad else "none"),
    ]
    if split:
        lines.append(f"- Split at: {split}")
    if exclude:
        lines.append(f"- Excluded projects containing: {', '.join(exclude)}")
    return "\n".join(lines)


def build(con, db_path, days=90, split=None, exclude=(), top=30, now=None):
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    split = split.isoformat() if isinstance(split, date) else split
    data = _Data(con, cutoff, split, tuple(exclude))
    sections = [
        _header(con, db_path, data, days, split, tuple(exclude), now),
        _projects_section(data),
        _repeats_section(con, cutoff, tuple(exclude), top),
        _commands_section(data, top),
        _flagged_section(con, data, top),
    ]
    return "\n\n".join(sections) + "\n"


def report_path(now):
    from bkf_store import store_dir

    return store_dir() / "insights" / "reports" / f"{now.date().isoformat()}.md"


def write(con, db_path, now=None, **options):
    now = now or datetime.now(timezone.utc)
    path = report_path(now)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(build(con, db_path, now=now, **options))
    return path
