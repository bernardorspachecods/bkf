from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone

from insights_failures import FAILED, OVERSIZED, USER_REJECTED, cause_of
from insights_store import text_hash

SIGNALS_VERSION = 2
EVIDENCE_ITEMS = 5
REPEATED_MIN = 3
RANKED = ("interrupts", "user_rejections", "corrections", "not_understood", "repeated_failures")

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


def _calls(con, condition, column="NULL"):
    return con.execute(
        f"SELECT session_id, agent_id, seq, {column} FROM tool_calls WHERE {condition} "
        "ORDER BY session_id, agent_id, seq"
    ).fetchall()


def _call_signals(con):
    found = {"user_rejections": [], "guard_denials": [], "failed_calls": []}
    for *call, kind in _calls(con, "denial_kind IS NOT NULL", "denial_kind"):
        found["user_rejections" if kind == USER_REJECTED else "guard_denials"].append(call)
    by_cause = {}
    for session_id, agent_id, seq, (head, tail) in _calls(con, FAILED, "[result_head, result_tail]"):
        cause = cause_of(head, tail)
        if cause is not None:
            found["failed_calls"].append((session_id, agent_id, seq))
            by_cause.setdefault((session_id, agent_id, cause), []).append(seq)
    found["repeated_failures"] = [
        (session_id, agent_id, seqs[0]) for (session_id, agent_id, _), seqs in by_cause.items()
        if len(seqs) >= REPEATED_MIN
    ]
    found["oversized_results"] = [call for *call, _ in _calls(con, OVERSIZED)]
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
            "DELETE FROM scores WHERE source = 'signal' AND (version < ? OR version = ? AND "
            "(session_id, agent_id, name) NOT IN (SELECT session_id, agent_id, name FROM new_scores))",
            [SIGNALS_VERSION, SIGNALS_VERSION],
        )
        con.execute("DROP TABLE new_scores")
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    return len(rows)


def computed_at(con):
    return con.execute(
        "SELECT max(created_at) FROM scores WHERE source = 'signal' AND version = ?", [SIGNALS_VERSION]
    ).fetchone()[0]


def rank(signals):
    return sum(signals.get(name, 0) for name in RANKED)


def flagged(con, project=None, since="", until=None, top=20):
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
    result = []
    for session_id, signals in per_session.items():
        project_path, started_at, title = info.get(session_id, ("", "", ""))
        if rank(signals) == 0 or (project and project.lower() not in project_path.lower()):
            continue
        if started_at < since or (until is not None and started_at >= until):
            continue
        result.append({
            "rank": rank(signals), "date": started_at[:10], "project": project_path.rstrip("/").rsplit("/", 1)[-1],
            "session_id": session_id, "title": title[:60], "signals": signals,
        })
    result.sort(key=lambda r: (-r["rank"], r["date"], r["session_id"]))
    return result[:top]


def format_flagged(row):
    shown = " ".join(f"{name}={value}" for name, value in sorted(row["signals"].items()) if value)
    return f"{row['date']}  {row['project']}  {row['session_id']}  {row['title']}  {shown}"
