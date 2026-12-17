from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta, timezone

from insights_store import text_hash

SIGNALS_VERSION = 1
EVIDENCE_ITEMS = 5
ERROR_RUN_MIN = 3
RANKED = ("interrupts", "user_rejections", "corrections", "not_understood", "error_loops")

CORRECTION_START = (
    "no,", "nope", "that's not", "nao", "eu nao", "nao e", "pare",
)
CORRECTION_ANYWHERE = (
    "wrong", "errado", "i said", "i told you", "again", "stop", "why did you", "don't",
    "ja te disse", "eu disse", "outra vez", "para de", "porque e que", "porque que",
)
NOT_UNDERSTOOD_ANYWHERE = (
    "nao percebi", "nao entendi", "o que queres dizer", "explica",
    "what do you mean", "i don't understand", "i dont understand",
)
GO_WORDS = frozenset((
    "go", "yes", "ok", "okay", "sure", "please", "continue", "proceed", "do", "it", "and",
    "sim", "vai", "continua", "avança", "faz", "pff", "concordo", "feito", "done", "e",
))


def plain(text):
    text = text.replace("’", "'").lower()
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _phrases(phrases, anchored):
    body = "|".join(re.escape(p) for p in phrases)
    return re.compile(rf"{'^' if anchored else r'(?<!\w)'}(?:{body})(?!\w)")


_CORRECTION = (
    _phrases(CORRECTION_START, True), _phrases(CORRECTION_ANYWHERE, False),
)
_NOT_UNDERSTOOD = (_phrases(NOT_UNDERSTOOD_ANYWHERE, False),)
_GO_WORDS_PLAIN = frozenset(plain(w) for w in GO_WORDS)


def is_correction(text):
    text = plain(text).strip()
    return any(p.search(text) for p in _CORRECTION)


def is_not_understood(text):
    text = plain(text).strip()
    return any(p.search(text) for p in _NOT_UNDERSTOOD)


def is_go_ahead(text):
    words = re.findall(r"[^\W_]+", plain(text or ""))
    return bool(words) and all(w in _GO_WORDS_PLAIN for w in words)


def _count(rows):
    found = {}
    for session_id, agent_id, evidence in rows:
        found.setdefault((session_id, agent_id), []).append(evidence)
    return found


def _calls_by_agent(con):
    rows = con.execute(
        "SELECT session_id, agent_id, seq, request_no, tool, arg, input_json, is_error "
        "FROM tool_calls ORDER BY session_id, agent_id, seq"
    ).fetchall()
    grouped = {}
    for row in rows:
        grouped.setdefault(row[:2], []).append(row[2:])
    return grouped


def error_loops(calls):
    starts = []
    run = []
    for call in calls + [None]:
        key = (call[2], call[3]) if call and call[5] else None
        if run and key == run[0][0]:
            run.append((key, call[1]))
            continue
        if len(run) >= ERROR_RUN_MIN:
            starts.append(run[0][1])
        run = [(key, call[1])] if key else []
    return starts


def rereads(calls):
    seen = {}
    repeats = []
    for _seq, request_no, tool, arg, input_json, _err in calls:
        if tool == "Read":
            if input_json in seen:
                repeats.append(request_no)
            seen[input_json] = arg
        elif tool in ("Edit", "Write"):
            seen = {k: v for k, v in seen.items() if v != arg}
    return repeats


def _message_signals(con):
    rows = con.execute(
        "SELECT session_id, agent_id, seq, kind, origin, text FROM messages ORDER BY session_id, agent_id, seq"
    ).fetchall()
    first_prompt = {}
    for session_id, agent_id, seq, kind, _origin, _text in rows:
        if kind == "prompt" and agent_id == "":
            first_prompt.setdefault(session_id, seq)
    sent = {r[0] for r in con.execute("SELECT sha256 FROM sent_prompts").fetchall()}
    found = {name: [] for name in ("interrupts", "corrections", "not_understood", "go_aheads")}
    for session_id, agent_id, seq, kind, origin, text in rows:
        item = (session_id, agent_id, seq)
        if kind == "interrupt":
            found["interrupts"].append(item)
        if origin != "human":
            continue
        text = text or ""
        if text_hash(text) in sent:
            continue
        if agent_id == "" and seq != first_prompt.get(session_id) and is_correction(text):
            found["corrections"].append(item)
        if is_not_understood(text):
            found["not_understood"].append(item)
        if is_go_ahead(text):
            found["go_aheads"].append(item)
    return {name: _count(items) for name, items in found.items()}


def _call_signals(con):
    found = {name: [] for name in ("user_rejections", "guard_denials", "error_loops", "rereads")}
    for (session_id, agent_id), calls in _calls_by_agent(con).items():
        for name, requests in (("error_loops", error_loops(calls)), ("rereads", rereads(calls))):
            found[name] += [(session_id, agent_id, r) for r in requests]
    denials = con.execute(
        "SELECT session_id, agent_id, seq, denial_kind FROM tool_calls "
        "WHERE denial_kind IS NOT NULL ORDER BY session_id, agent_id, seq"
    ).fetchall()
    for session_id, agent_id, seq, kind in denials:
        name = "user_rejections" if kind == "user-rejected" else "guard_denials"
        found[name].append((session_id, agent_id, seq))
    return {name: _count(items) for name, items in found.items()}


def compute(con):
    found = {**_message_signals(con), **_call_signals(con)}
    rows = []
    created = datetime.now(timezone.utc).isoformat()
    for name, per_session in found.items():
        for (session_id, agent_id), evidence in per_session.items():
            shown = ",".join(str(n) for n in evidence[:EVIDENCE_ITEMS])
            rows.append((session_id, agent_id, name, len(evidence), "signal", SIGNALS_VERSION, shown, created))
    for session_id, agent_id, compactions in con.execute(
        "SELECT session_id, agent_id, compactions FROM sessions WHERE compactions > 0"
    ).fetchall():
        rows.append((session_id, agent_id, "compactions", compactions, "signal", SIGNALS_VERSION, "", created))
    con.execute("BEGIN TRANSACTION")
    try:
        # ext: DuckDB cannot delete and re-insert a key of a persisted unique index in one transaction
        con.execute("CREATE TEMP TABLE new_scores AS SELECT * FROM scores LIMIT 0")
        if rows:
            con.executemany("INSERT INTO new_scores VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        con.execute("INSERT OR REPLACE INTO scores SELECT * FROM new_scores")
        con.execute(
            "DELETE FROM scores WHERE source = 'signal' AND version = ? AND (session_id, agent_id, name) "
            "NOT IN (SELECT session_id, agent_id, name FROM new_scores)", [SIGNALS_VERSION],
        )
        con.execute("DROP TABLE new_scores")
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    return len(rows)


def flagged(con, project=None, days=None, top=20):
    scores = con.execute(
        "SELECT session_id, name, sum(value) FROM scores WHERE source = 'signal' AND version = ? "
        "GROUP BY session_id, name", [SIGNALS_VERSION],
    ).fetchall()
    per_session = {}
    for session_id, name, value in scores:
        per_session.setdefault(session_id, {})[name] = int(value)
    info = {}
    for session_id, project_path, started_at, title in con.execute(
        "SELECT session_id, project, started_at, title FROM sessions ORDER BY session_id, agent_id DESC"
    ).fetchall():
        info[session_id] = (project_path or "", started_at or "", title or "")
    cutoff = None
    if days is not None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    result = []
    for session_id, signals in per_session.items():
        rank = sum(signals.get(name, 0) for name in RANKED)
        project_path, started_at, title = info.get(session_id, ("", "", ""))
        if rank == 0 or (project and project.lower() not in project_path.lower()):
            continue
        if cutoff and started_at < cutoff:
            continue
        result.append({
            "rank": rank, "date": started_at[:10], "project": project_path.rstrip("/").rsplit("/", 1)[-1],
            "session_id": session_id, "title": title[:60], "signals": signals,
        })
    result.sort(key=lambda r: (-r["rank"], r["date"], r["session_id"]))
    return result[:top]


def format_flagged(row):
    shown = " ".join(f"{name}={value}" for name, value in sorted(row["signals"].items()) if value)
    return f"{row['date']}  {row['project']}  {row['session_id']}  {row['title']}  {shown}"
