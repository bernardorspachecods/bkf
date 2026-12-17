from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import duckdb

SCHEMA_VERSION = 1
INTERRUPT_PREFIX = "[Request interrupted by user"
ARG_KEYS = ("command", "file_path", "pattern", "url", "description")
INPUT_JSON_CHARS = 4000
RESULT_HEAD_CHARS = 1000

COLUMNS = {
    "sources": [
        ("path", "VARCHAR"), ("size", "BIGINT"), ("mtime", "DOUBLE"),
        ("bad_lines", "INTEGER"), ("ingested_at", "VARCHAR"),
    ],
    "sessions": [
        ("session_id", "VARCHAR"), ("agent_id", "VARCHAR"), ("source", "VARCHAR"),
        ("project", "VARCHAR"), ("cwd", "VARCHAR"), ("git_branch", "VARCHAR"),
        ("entrypoint", "VARCHAR"), ("version", "VARCHAR"), ("started_at", "VARCHAR"),
        ("ended_at", "VARCHAR"), ("title", "VARCHAR"), ("requests", "INTEGER"),
        ("input_tokens", "BIGINT"), ("output_tokens", "BIGINT"),
        ("cache_read_tokens", "BIGINT"), ("cache_write_tokens", "BIGINT"),
        ("compactions", "INTEGER"), ("path", "VARCHAR"),
    ],
    "messages": [
        ("session_id", "VARCHAR"), ("agent_id", "VARCHAR"), ("seq", "INTEGER"),
        ("ts", "VARCHAR"), ("request_no", "INTEGER"), ("role", "VARCHAR"),
        ("kind", "VARCHAR"), ("origin", "VARCHAR"), ("text", "VARCHAR"),
    ],
    "tool_calls": [
        ("session_id", "VARCHAR"), ("agent_id", "VARCHAR"), ("seq", "INTEGER"),
        ("ts", "VARCHAR"), ("request_no", "INTEGER"), ("tool_use_id", "VARCHAR"),
        ("tool", "VARCHAR"), ("arg", "VARCHAR"), ("input_json", "VARCHAR"),
        ("result_chars", "INTEGER"), ("is_error", "BOOLEAN"),
        ("result_head", "VARCHAR"), ("denial_kind", "VARCHAR"),
    ],
    "typed_prompts": [
        ("ts", "VARCHAR"), ("project", "VARCHAR"), ("session_id", "VARCHAR"),
        ("text", "VARCHAR"), ("pasted", "BOOLEAN"),
    ],
    "scores": [
        ("session_id", "VARCHAR"), ("agent_id", "VARCHAR"), ("name", "VARCHAR"),
        ("value", "DOUBLE"), ("source", "VARCHAR NOT NULL CHECK (source IN ('signal','human','judge'))"),
        ("version", "INTEGER"), ("evidence", "VARCHAR"), ("created_at", "VARCHAR"),
    ],
    "prompt_vectors": [
        ("text_sha256", "VARCHAR"), ("model", "VARCHAR"), ("vector", "FLOAT[]"),
    ],
    "cluster_runs": [
        ("run_id", "INTEGER"), ("created_at", "VARCHAR"), ("model", "VARCHAR"),
        ("threshold", "DOUBLE"), ("min_sessions", "INTEGER"), ("prompts", "INTEGER"),
    ],
    "clusters": [
        ("run_id", "INTEGER"), ("cluster_id", "INTEGER"), ("prompts", "INTEGER"),
        ("sessions", "INTEGER"), ("projects", "INTEGER"), ("first_ts", "VARCHAR"),
        ("last_ts", "VARCHAR"),
    ],
    "cluster_members": [
        ("run_id", "INTEGER"), ("cluster_id", "INTEGER"), ("session_id", "VARCHAR"),
        ("ts", "VARCHAR"), ("similarity", "DOUBLE"),
    ],
}
UNIQUE_INDEXES = {
    "sessions": ("session_id", "agent_id"),
    "typed_prompts": ("session_id", "ts", "text"),
    "scores": ("session_id", "agent_id", "name", "source", "version"),
    "prompt_vectors": ("text_sha256", "model"),
    "cluster_runs": ("run_id",),
    "clusters": ("run_id", "cluster_id"),
}
SOURCES_PK = "path"
TOKEN_FIELDS = (
    ("input_tokens", "input_tokens"),
    ("output_tokens", "output_tokens"),
    ("cache_read_input_tokens", "cache_read_tokens"),
    ("cache_creation_input_tokens", "cache_write_tokens"),
)

def columns(table):
    return [name for name, _ in COLUMNS[table]]

def default_db_path():
    from bkf_store import store_dir

    return store_dir() / "insights" / "insights.duckdb"

def connect(db_path=None):
    path = db_path if db_path is not None else default_db_path()
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE IF NOT EXISTS meta (version INTEGER)")
    if con.execute("SELECT count(*) FROM meta").fetchone()[0] == 0:
        con.execute("INSERT INTO meta VALUES (?)", [SCHEMA_VERSION])
    for table, cols in COLUMNS.items():
        ddl = ", ".join(f"{name} {kind}" for name, kind in cols)
        con.execute(f"CREATE TABLE IF NOT EXISTS {table} ({ddl})")
    con.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS sources_key ON sources({SOURCES_PK})")
    for table, key in UNIQUE_INDEXES.items():
        con.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {table}_key ON {table}({', '.join(key)})")
    return con

CLAUDE_WORKTREE = re.compile(r"/\.claude/worktrees/[^/]+(?:/.*)?$")
PLAN_UNIT_WORKTREE = re.compile(
    r"^(.*?)/\.plan-runs(?:-pending)?/([^/]+)/[^/]+/units/[^/]+/worktree(?:/.*)?$"
)


def normalize_project(cwd, fallback=""):
    if not cwd:
        return fallback
    cwd = CLAUDE_WORKTREE.sub("", cwd)
    return PLAN_UNIT_WORKTREE.sub(r"\1/\2", cwd)


def renormalize_projects(con):
    cwds = con.execute("SELECT DISTINCT cwd FROM sessions WHERE cwd <> ''").fetchall()
    for (cwd,) in cwds:
        con.execute("UPDATE sessions SET project = ? WHERE cwd = ?", [normalize_project(cwd), cwd])
    stored = con.execute("SELECT DISTINCT project FROM typed_prompts").fetchall()
    for (project,) in stored:
        con.execute(
            "UPDATE typed_prompts SET project = ? WHERE project = ?",
            [normalize_project(project), project],
        )


def text_of(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
    return "\n".join(str(p) for p in parts)

def main_arg(tool_input):
    if not isinstance(tool_input, dict):
        return ""
    for key in ARG_KEYS:
        if key in tool_input:
            return str(tool_input[key])
    return ""

def ids_from_path(path):
    if path.parent.name == "subagents":
        return path.parent.parent.name, path.stem.removeprefix("agent-"), path.parent.parent.parent.name
    return path.stem, "", path.parent.name

def message_kind(rec, text):
    if text.startswith(INTERRUPT_PREFIX):
        return "interrupt"
    if rec.get("isCompactSummary"):
        return "compact_summary"
    if rec.get("isMeta"):
        return "meta"
    return "prompt"

@dataclass
class Transcript:

    path: Path
    session: dict
    messages: list = field(default_factory=list)
    tool_calls: list = field(default_factory=list)
    bad_lines: int = 0

def read_records(path):
    records = []
    bad = 0
    for line in path.read_text(errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            bad += 1
            continue
        if isinstance(rec, dict):
            records.append(rec)
        else:
            bad += 1
    return records, bad

class _TranscriptReader:
    def __init__(self, path):
        session_id, agent_id, folder = ids_from_path(path)
        self.folder = folder
        self.path = path
        self.session = {name: None for name in columns("sessions")}
        self.session.update(
            session_id=session_id, agent_id=agent_id, source="claude-code", path=str(path),
            cwd="", git_branch="", entrypoint="", version="", title="",
            requests=0, input_tokens=0, output_tokens=0, cache_read_tokens=0,
            cache_write_tokens=0, compactions=0,
        )
        self.messages = []
        self.calls = {}
        self.call_rows = []
        self.seen_requests = set()
        self.request_no = 0
        self.waiting = []
        self.seq = 0
        self.ids_fixed = False
        self.custom_title = ""
        self.ai_title = ""

    def read(self, rec):
        self.take_ids(rec)
        kind = rec.get("type")
        if kind == "user":
            self.user(rec)
        elif kind == "assistant":
            self.assistant(rec)
        elif kind == "system" and rec.get("subtype") == "compact_boundary":
            self.session["compactions"] += 1
        elif kind == "custom-title":
            self.custom_title = rec.get("customTitle") or self.custom_title
        elif kind == "ai-title":
            self.ai_title = rec.get("aiTitle") or self.ai_title

    def take_ids(self, rec):
        if self.ids_fixed or not rec.get("sessionId"):
            return
        self.session["session_id"] = rec["sessionId"]
        if rec.get("agentId"):
            self.session["agent_id"] = rec["agentId"]
        self.ids_fixed = True

    def next_seq(self):
        self.seq += 1
        return self.seq

    def user(self, rec):
        for field_name in ("cwd", "git_branch", "entrypoint", "version"):
            source_key = {"git_branch": "gitBranch"}.get(field_name, field_name)
            if rec.get(source_key):
                self.session[field_name] = rec[source_key]
        ts = rec.get("timestamp")
        if ts:
            if self.session["started_at"] is None or ts < self.session["started_at"]:
                self.session["started_at"] = ts
            self.session["ended_at"] = ts
        message = rec.get("message") if isinstance(rec.get("message"), dict) else {}
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                self.tool_result(block, rec)
        text = text_of(content)
        if not text:
            return
        origin = rec.get("origin")
        origin = origin.get("kind") if isinstance(origin, dict) else None
        row = self.new_message(ts, "user", message_kind(rec, text), origin, text)
        self.waiting.append(row)

    def new_message(self, ts, role, kind, origin, text):
        row = [
            self.session["session_id"], self.session["agent_id"], self.next_seq(), ts,
            self.request_no, role, kind, origin, text,
        ]
        self.messages.append(row)
        return row

    def tool_result(self, block, rec):
        call = self.calls.get(block.get("tool_use_id"))
        if call is None:
            return
        result = text_of(block.get("content"))
        call[9] = len(result)
        call[10] = bool(block.get("is_error"))
        call[11] = result[:RESULT_HEAD_CHARS]
        call[12] = rec.get("toolDenialKind")

    def assistant(self, rec):
        message = rec.get("message")
        if not isinstance(message, dict) or message.get("model") == "<synthetic>":
            return
        key = rec.get("requestId") or message.get("id")
        if key is None or key not in self.seen_requests:
            if key is not None:
                self.seen_requests.add(key)
            self.new_request(message.get("usage"))
        ts = rec.get("timestamp")
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and block.get("text"):
                self.new_message(ts, "assistant", "assistant_text", None, block["text"])
            elif block.get("type") == "tool_use":
                self.tool_use(block, ts)

    def new_request(self, usage):
        self.request_no += 1
        self.session["requests"] += 1
        for row in self.waiting:
            row[4] = self.request_no
        self.waiting = []
        usage = usage if isinstance(usage, dict) else {}
        for source_key, column in TOKEN_FIELDS:
            self.session[column] += usage.get(source_key) or 0

    def tool_use(self, block, ts):
        tool_id = block.get("id")
        if tool_id in self.calls:
            return
        tool_input = block.get("input") if isinstance(block.get("input"), dict) else {}
        row = [
            self.session["session_id"], self.session["agent_id"], self.next_seq(), ts,
            self.request_no, tool_id, block.get("name"), main_arg(tool_input),
            json.dumps(tool_input)[:INPUT_JSON_CHARS], None, None, None, None,
        ]
        self.calls[tool_id] = row
        self.call_rows.append(row)

    def finish(self, bad_lines):
        for row in self.waiting:
            row[4] = self.request_no
        session = self.session
        session["title"] = self.custom_title or self.ai_title
        session["project"] = normalize_project(session["cwd"], self.folder)
        for row in self.messages + self.call_rows:
            row[0], row[1] = session["session_id"], session["agent_id"]
        return Transcript(
            path=self.path,
            session=session,
            messages=[tuple(r) for r in self.messages],
            tool_calls=[tuple(r) for r in self.call_rows],
            bad_lines=bad_lines,
        )

def read_transcript(path):
    records, bad = read_records(path)
    reader = _TranscriptReader(path)
    for rec in records:
        reader.read(rec)
    return reader.finish(bad)

def insert_rows(con, table, rows):
    if not rows:
        return
    marks = ", ".join("?" for _ in columns(table))
    con.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)

def replace_transcript(con, transcript, size, mtime):
    path = str(transcript.path)
    session = transcript.session
    new_key = (session["session_id"], session["agent_id"])
    con.execute("BEGIN TRANSACTION")
    try:
        old_keys = con.execute(
            "SELECT session_id, agent_id FROM sessions WHERE path = ?", [path]
        ).fetchall()
        for key in {*old_keys, new_key}:
            for table in ("messages", "tool_calls", "sessions"):
                con.execute(f"DELETE FROM {table} WHERE session_id = ? AND agent_id = ?", list(key))
        con.execute("DELETE FROM sources WHERE path = ?", [path])
        insert_rows(con, "sources", [(
            path, size, mtime, transcript.bad_lines, datetime.now(timezone.utc).isoformat(),
        )])
        insert_rows(con, "sessions", [tuple(session[c] for c in columns("sessions"))])
        insert_rows(con, "messages", transcript.messages)
        insert_rows(con, "tool_calls", transcript.tool_calls)
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise

def read_history(path):
    rows = []
    bad = 0
    for line in path.read_text(errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
            ts = datetime.fromtimestamp(rec["timestamp"] / 1000, timezone.utc).isoformat()
            rows.append((
                ts, normalize_project(rec.get("project", "")), rec.get("sessionId", ""),
                rec.get("display", ""), bool(rec.get("pastedContents")),
            ))
        except (json.JSONDecodeError, KeyError, TypeError, ValueError, AttributeError):
            bad += 1
    return rows, bad

def ingest_history(con, path):
    rows, bad = read_history(path)
    before = con.execute("SELECT count(*) FROM typed_prompts").fetchone()[0]
    if rows:
        con.executemany("INSERT OR IGNORE INTO typed_prompts VALUES (?, ?, ?, ?, ?)", rows)
    after = con.execute("SELECT count(*) FROM typed_prompts").fetchone()[0]
    return after - before, bad

def ingest(con, root):
    root = Path(root).expanduser()
    files_read = skipped = bad_total = 0
    counts = {table: 0 for table in COLUMNS if table in ("sessions", "messages", "tool_calls", "typed_prompts")}
    for path in sorted((root / "projects").glob("**/*.jsonl")):
        stat = path.stat()
        known = con.execute("SELECT size, mtime FROM sources WHERE path = ?", [str(path)]).fetchone()
        if known == (stat.st_size, stat.st_mtime):
            skipped += 1
            continue
        transcript = read_transcript(path)
        replace_transcript(con, transcript, stat.st_size, stat.st_mtime)
        files_read += 1
        bad_total += transcript.bad_lines
        counts["sessions"] += 1
        counts["messages"] += len(transcript.messages)
        counts["tool_calls"] += len(transcript.tool_calls)
    history = root / "history.jsonl"
    if history.exists():
        added, bad = ingest_history(con, history)
        counts["typed_prompts"] += added
        bad_total += bad
    renormalize_projects(con)
    rows = ", ".join(f"{table} {n}" for table, n in counts.items())
    print(f"files read {files_read}, skipped {skipped}, rows added: {rows}, bad lines {bad_total}")
