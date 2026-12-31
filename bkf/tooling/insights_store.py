from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import duckdb

import insights_checks
import insights_units
from sent_log import FILE_NAME as SENT_LOG_NAME
from sent_log import digest as text_hash

SCHEMA_VERSION = 1
READER_VERSION = 4
INTERRUPT_PREFIX = "[Request interrupted by user"
ARG_KEYS = ("command", "file_path", "pattern", "url", "description")
INPUT_JSON_CHARS = 4000
RESULT_HEAD_CHARS = 1000
RESULT_TAIL_CHARS = 1000
CODEX_ARG_CHARS = 200
EXIT_CODE = re.compile(r"exit(?:ed with)?[ _]code\W{0,3}(-?\d+)", re.IGNORECASE)

COLUMNS = {
    "sources": [
        ("path", "VARCHAR"), ("size", "BIGINT"), ("mtime", "DOUBLE"),
        ("bad_lines", "INTEGER"), ("ingested_at", "VARCHAR"), ("reader", "INTEGER"),
    ],
    "sessions": [
        ("session_id", "VARCHAR"), ("agent_id", "VARCHAR"), ("source", "VARCHAR"),
        ("project", "VARCHAR"), ("cwd", "VARCHAR"), ("git_branch", "VARCHAR"),
        ("entrypoint", "VARCHAR"), ("version", "VARCHAR"), ("started_at", "VARCHAR"),
        ("ended_at", "VARCHAR"), ("title", "VARCHAR"), ("requests", "INTEGER"),
        ("input_tokens", "BIGINT"), ("output_tokens", "BIGINT"),
        ("cache_read_tokens", "BIGINT"), ("cache_write_tokens", "BIGINT"),
        ("compactions", "INTEGER"), ("path", "VARCHAR"), ("model", "VARCHAR"),
        ("cache_write_1h_tokens", "BIGINT"),
    ],
    "requests": [
        ("session_id", "VARCHAR"), ("agent_id", "VARCHAR"), ("request_no", "INTEGER"),
        ("context", "BIGINT"), ("output_tokens", "BIGINT"),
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
        ("result_tail", "VARCHAR"),
    ],
    "compactions": [
        ("session_id", "VARCHAR"), ("agent_id", "VARCHAR"), ("request_no", "INTEGER"),
    ],
    "typed_prompts": [
        ("ts", "VARCHAR"), ("project", "VARCHAR"), ("session_id", "VARCHAR"),
        ("text", "VARCHAR"), ("pasted", "BOOLEAN"),
        ("full_text", "VARCHAR"), ("sent_by", "VARCHAR"), ("source", "VARCHAR"),
    ],
    "sent_prompts": [
        ("sha256", "VARCHAR PRIMARY KEY"), ("kind", "VARCHAR"), ("ts", "VARCHAR"),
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
    "units": [
        ("path", "VARCHAR"), ("project", "VARCHAR"), ("plan", "VARCHAR"), ("unit", "VARCHAR"),
        ("launched_at", "VARCHAR"), ("backend", "VARCHAR"), ("model", "VARCHAR"), ("effort", "VARCHAR"),
        ("first_result", "VARCHAR"), ("round", "INTEGER"), ("failed_steps", "VARCHAR[]"),
        ("sessions", "VARCHAR[]"),
    ],
    "checks": [
        ("project", "VARCHAR"), ("line_sha256", "VARCHAR"), ("occurrence", "INTEGER"), ("ts", "VARCHAR"),
        ("step", "VARCHAR"), ("seconds", "DOUBLE"), ("status", "VARCHAR"), ("waited", "DOUBLE"),
        ("cores", "INTEGER"), ("mode", "VARCHAR"),
        ("check_mode", "VARCHAR"), ("run_seconds", "DOUBLE"), ("steps", "VARCHAR[]"),
        ("load", "DOUBLE"), ("machine", "VARCHAR"), ("whole", "BOOLEAN"), ("asked", "VARCHAR"),
        ("intermittent", "VARCHAR"),
    ],
    "check_budgets": [
        ("project", "VARCHAR"), ("mode", "VARCHAR"), ("seconds", "DOUBLE"),
    ],
    "notes": [
        ("id", "INTEGER"), ("kind", "VARCHAR NOT NULL CHECK (kind IN ('decision','followup'))"),
        ("area", "VARCHAR"), ("text", "VARCHAR"), ("created_at", "VARCHAR"),
        ("due_on", "VARCHAR"), ("done_at", "VARCHAR"),
    ],
}
UNIQUE_INDEXES = {
    "sessions": ("session_id", "agent_id"),
    "typed_prompts": ("session_id", "ts", "text"),
    "scores": ("session_id", "agent_id", "name", "source", "version"),
    "prompt_vectors": ("text_sha256", "model"),
    "cluster_runs": ("run_id",),
    "clusters": ("run_id", "cluster_id"),
    "units": ("path",),
    "checks": ("project", "line_sha256", "occurrence"),
    "check_budgets": ("project", "mode"),
    "notes": ("id",),
}
SOURCES_PK = "path"
TOKEN_FIELDS = (
    ("input_tokens", "input_tokens"),
    ("output_tokens", "output_tokens"),
    ("cache_read_input_tokens", "cache_read_tokens"),
    ("cache_creation_input_tokens", "cache_write_tokens"),
)
CONTEXT_FIELDS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")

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
        have = {row[0] for row in con.execute(f"SELECT name FROM pragma_table_info('{table}')").fetchall()}
        for name, kind in cols:
            if name not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    con.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS sources_key ON sources({SOURCES_PK})")
    for table, key in UNIQUE_INDEXES.items():
        con.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {table}_key ON {table}({', '.join(key)})")
    return con

CLAUDE_WORKTREE = re.compile(r"/\.claude/worktrees/[^/]+(?:/.*)?$")
PLAN_UNIT_WORKTREE = re.compile(
    r"^(.*?)/\.plan-runs(?:-pending)?/([^/]+)/[^/]+/units/[^/]+/worktree(?:/.*)?$"
)
CODEX_UNIT_WORKTREE = re.compile(r"^(.*?)/\.plan-runs(?:-pending)?/([^/]+)/[^/]+/[^/]+(?:/.*)?$")
DELEGATE_RUN_WORKTREE = re.compile(r"^(.*?/\.delegate-runs/[^/]+)/[^/]+/worktree(?:/.*)?$")


def normalize_project(cwd, fallback=""):
    if not cwd:
        return fallback
    cwd = CLAUDE_WORKTREE.sub("", cwd)
    claude_unit = PLAN_UNIT_WORKTREE.sub(r"\1/\2", cwd)
    if claude_unit != cwd:
        return claude_unit
    delegate = DELEGATE_RUN_WORKTREE.sub(r"\1", cwd)
    if delegate != cwd:
        return delegate
    return CODEX_UNIT_WORKTREE.sub(r"\1/\2", cwd)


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
    for path, project in con.execute("SELECT path, project FROM units").fetchall():
        if unit_project(path) != project:
            con.execute("UPDATE units SET project = ? WHERE path = ?", [unit_project(path), path])


def unit_project(path):
    return normalize_project(f"{path}/worktree")


def text_of(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
    return "\n".join(str(p) for p in parts)

def failed_end(result, failed):
    return result[-RESULT_TAIL_CHARS:] if failed and len(result) > RESULT_HEAD_CHARS else None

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
    compactions: list = field(default_factory=list)
    requests: list = field(default_factory=list)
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

def new_session(session_id, agent_id, source, path):
    session = {name: None for name in columns("sessions")}
    session.update(
        session_id=session_id, agent_id=agent_id, source=source, path=str(path),
        cwd="", git_branch="", entrypoint="", version="", title="",
        requests=0, input_tokens=0, output_tokens=0, cache_read_tokens=0,
        cache_write_tokens=0, compactions=0,
    )
    return session

class _TranscriptReader:
    def __init__(self, path):
        session_id, agent_id, folder = ids_from_path(path)
        self.folder = folder
        self.path = path
        self.session = new_session(session_id, agent_id, "claude-code", path)
        self.session["cache_write_1h_tokens"] = 0
        self.messages = []
        self.calls = {}
        self.call_rows = []
        self.seen_requests = set()
        self.request_no = 0
        self.request_rows = []
        self.compacted_at = []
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
            self.compacted()
        elif kind == "custom-title":
            self.custom_title = rec.get("customTitle") or self.custom_title
        elif kind == "ai-title":
            self.ai_title = rec.get("aiTitle") or self.ai_title

    def compacted(self):
        self.session["compactions"] += 1
        self.compacted_at.append(self.request_no)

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
        call[13] = failed_end(result, call[10])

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
        written = usage.get("cache_creation")
        if isinstance(written, dict):
            self.session["cache_write_1h_tokens"] += written.get("ephemeral_1h_input_tokens") or 0
        if any(key in usage for key in CONTEXT_FIELDS):
            context = sum(usage.get(key) or 0 for key in CONTEXT_FIELDS)
            self.request_rows.append((self.request_no, context, usage.get("output_tokens")))

    def tool_use(self, block, ts):
        tool_id = block.get("id")
        if tool_id in self.calls:
            return
        tool_input = block.get("input") if isinstance(block.get("input"), dict) else {}
        row = [
            self.session["session_id"], self.session["agent_id"], self.next_seq(), ts,
            self.request_no, tool_id, block.get("name"), main_arg(tool_input),
            json.dumps(tool_input)[:INPUT_JSON_CHARS], None, None, None, None, None,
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
            compactions=[(session["session_id"], session["agent_id"], n) for n in self.compacted_at],
            requests=[(session["session_id"], session["agent_id"], *row) for row in self.request_rows],
            bad_lines=bad_lines,
        )

def read_transcript(path):
    records, bad = read_records(path)
    reader = _TranscriptReader(path)
    for rec in records:
        reader.read(rec)
    return reader.finish(bad)

CODEX_ID = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$")

def codex_text(content):
    if not isinstance(content, list):
        return ""
    parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") in ("input_text", "output_text")]
    return "\n".join(str(p) for p in parts)

def codex_output_text(output):
    if isinstance(output, str):
        return output
    if isinstance(output, list):
        return "\n".join(str(b.get("text", "")) for b in output if isinstance(b, dict))
    return ""

def codex_exit_failed(result):
    match = EXIT_CODE.search(result)
    return match is not None and int(match.group(1)) != 0

class _CodexReader:
    ROLE_KINDS = {"user": "prompt", "assistant": "assistant_text"}

    def __init__(self, path):
        found = CODEX_ID.search(path.stem)
        self.path = path
        self.session = new_session(found.group(1) if found else path.stem, "", "codex", path)
        self.messages = []
        self.calls = {}
        self.call_rows = []
        self.request_no = 0
        self.request_rows = []
        self.compacted_at = []
        self.seq = 0

    def read(self, rec):
        payload = rec.get("payload")
        if not isinstance(payload, dict):
            return
        ts = rec.get("timestamp")
        if ts:
            self.touch(ts)
        kind = rec.get("type")
        if kind == "session_meta":
            self.session_meta(payload)
        elif kind == "turn_context":
            self.turn_context(payload)
        elif kind == "response_item":
            self.response_item(payload, ts)
        elif kind == "event_msg" and payload.get("type") == "token_count":
            self.token_count(payload.get("info"))
        elif kind == "compacted":
            self.compacted()

    def compacted(self):
        self.session["compactions"] += 1
        self.compacted_at.append(self.request_no)

    def touch(self, ts):
        if self.session["started_at"] is None or ts < self.session["started_at"]:
            self.session["started_at"] = ts
        self.session["ended_at"] = ts

    def session_meta(self, payload):
        if payload.get("id"):
            self.session["session_id"] = payload["id"]
        for column, key in (("cwd", "cwd"), ("entrypoint", "originator"), ("version", "cli_version")):
            if payload.get(key):
                self.session[column] = payload[key]
        if payload.get("timestamp"):
            self.touch(payload["timestamp"])

    def turn_context(self, payload):
        if payload.get("model"):
            self.session["model"] = payload["model"]
        if payload.get("cwd") and not self.session["cwd"]:
            self.session["cwd"] = payload["cwd"]

    def token_count(self, info):
        usage = info.get("total_token_usage") if isinstance(info, dict) else None
        if not isinstance(usage, dict):
            return
        self.request_no += 1
        self.session["requests"] = self.request_no
        for source_key, column in (
            ("input_tokens", "input_tokens"),
            ("cached_input_tokens", "cache_read_tokens"),
            ("output_tokens", "output_tokens"),
        ):
            self.session[column] = usage.get(source_key) or 0
        last = info.get("last_token_usage")
        if isinstance(last, dict) and "input_tokens" in last:
            # ext: Codex counts the cached tokens inside input_tokens
            self.request_rows.append((self.request_no, last["input_tokens"] or 0, last.get("output_tokens")))

    def next_seq(self):
        self.seq += 1
        return self.seq

    def response_item(self, payload, ts):
        kind = payload.get("type")
        if kind == "message":
            self.message(payload, ts)
        elif kind in ("custom_tool_call", "function_call"):
            self.tool_call(payload, ts)
        elif kind in ("custom_tool_call_output", "function_call_output"):
            self.tool_output(payload)

    def message(self, payload, ts):
        message_kind = self.ROLE_KINDS.get(payload.get("role"))
        text = codex_text(payload.get("content"))
        if message_kind is None or not text:
            return
        self.messages.append([
            self.session["session_id"], "", self.next_seq(), ts, self.request_no,
            payload["role"], message_kind, None, text,
        ])

    def tool_call(self, payload, ts):
        call_id = payload.get("call_id")
        if call_id in self.calls:
            return
        raw = payload.get("input") if payload.get("type") == "custom_tool_call" else payload.get("arguments")
        raw = raw if isinstance(raw, str) else ""
        row = [
            self.session["session_id"], "", self.next_seq(), ts, self.request_no, call_id,
            payload.get("name"), raw[:CODEX_ARG_CHARS], json.dumps(raw)[:INPUT_JSON_CHARS],
            None, None, None, None, None,
        ]
        self.calls[call_id] = row
        self.call_rows.append(row)

    def tool_output(self, payload):
        call = self.calls.get(payload.get("call_id"))
        if call is None:
            return
        result = codex_output_text(payload.get("output"))
        call[9] = len(result)
        call[10] = codex_exit_failed(result)
        call[11] = result[:RESULT_HEAD_CHARS]
        call[13] = failed_end(result, call[10])

    def finish(self, bad_lines):
        session = self.session
        session["project"] = normalize_project(session["cwd"])
        for row in self.messages + self.call_rows:
            row[0] = session["session_id"]
        return Transcript(
            path=self.path,
            session=session,
            messages=[tuple(r) for r in self.messages],
            tool_calls=[tuple(r) for r in self.call_rows],
            compactions=[(session["session_id"], session["agent_id"], n) for n in self.compacted_at],
            requests=[(session["session_id"], session["agent_id"], *row) for row in self.request_rows],
            bad_lines=bad_lines,
        )

def read_codex_transcript(path):
    records, bad = read_records(path)
    reader = _CodexReader(path)
    for rec in records:
        reader.read(rec)
    return reader.finish(bad)

def insert_rows(con, table, rows, names=None, verb="INSERT"):
    if not rows:
        return
    # ext: one statement over one JSON text, because executemany takes milliseconds for each row
    names = names or columns(table)
    kinds = {name: kind.split(" ")[0] for name, kind in COLUMNS[table]}
    shape = {name: [kinds[name][:-2]] if kinds[name].endswith("[]") else kinds[name] for name in names}
    con.execute(
        f"{verb} INTO {table} ({', '.join(names)}) SELECT unnest(from_json(?::JSON, ?), max_depth := 2)",
        [json.dumps([dict(zip(names, row)) for row in rows]), json.dumps([shape])],
    )

def replace_row(con, table, row):
    marks = ", ".join("?" for _ in columns(table))
    con.execute(f"INSERT OR REPLACE INTO {table} VALUES ({marks})", list(row))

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
            for table in ("messages", "tool_calls", "compactions", "requests"):
                con.execute(f"DELETE FROM {table} WHERE session_id = ? AND agent_id = ?", list(key))
        for key in {*old_keys} - {new_key}:
            con.execute("DELETE FROM sessions WHERE session_id = ? AND agent_id = ?", list(key))
        # ext: DuckDB refuses a key deleted and inserted again in one transaction, so these two are replaced
        replace_row(con, "sources", (
            path, size, mtime, transcript.bad_lines, datetime.now(timezone.utc).isoformat(),
            READER_VERSION,
        ))
        replace_row(con, "sessions", tuple(session[c] for c in columns("sessions")))
        insert_rows(con, "messages", transcript.messages)
        insert_rows(con, "tool_calls", transcript.tool_calls)
        insert_rows(con, "compactions", transcript.compactions)
        insert_rows(con, "requests", transcript.requests)
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise

PASTE_PLACEHOLDER = re.compile(r"\[Pasted text #(\d+)[^\]]*\]")
CACHE_NAME = re.compile(r"[\w-]+")
SENT_KINDS = ("send", "launch")


def _paste_content(root, pasted, number):
    items = pasted.items() if isinstance(pasted, dict) else ((None, e) for e in pasted)
    for key, entry in items:
        if not isinstance(entry, dict) or entry.get("type") != "text":
            continue
        if str(entry.get("id", key)) != number:
            continue
        if isinstance(entry.get("content"), str):
            return entry["content"]
        name = entry.get("contentHash")
        if isinstance(name, str) and CACHE_NAME.fullmatch(name):
            try:
                return (root / "paste-cache" / f"{name}.txt").read_text(errors="replace")
            except FileNotFoundError:
                return None
    return None


def expand_pastes(root, display, pasted):
    def replace(match):
        content = _paste_content(root, pasted, match.group(1))
        return match.group(0) if content is None else content

    return PASTE_PLACEHOLDER.sub(replace, display) if pasted else display


def read_history(path):
    rows = []
    bad = 0
    for line in path.read_text(errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
            ts = datetime.fromtimestamp(rec["timestamp"] / 1000, timezone.utc).isoformat()
            display = rec.get("display", "")
            pasted = rec.get("pastedContents")
            rows.append((
                ts, normalize_project(rec.get("project", "")), rec.get("sessionId", ""),
                display, bool(pasted), expand_pastes(path.parent, display, pasted), "claude-code",
            ))
        except (json.JSONDecodeError, KeyError, TypeError, ValueError, AttributeError):
            bad += 1
    return rows, bad

def read_codex_history(path):
    rows = []
    bad = 0
    with path.open(errors="replace") as lines:
        for line in lines:
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
                text = rec["text"]
                if not isinstance(text, str):
                    raise TypeError(line)
                ts = datetime.fromtimestamp(rec["ts"], timezone.utc).isoformat()
                rows.append((ts, "", str(rec["session_id"]), text, False, text, "codex"))
            except (json.JSONDecodeError, KeyError, TypeError, ValueError, OverflowError, OSError):
                bad += 1
    return rows, bad

HISTORY_COLUMNS = ("ts", "project", "session_id", "text", "pasted", "full_text", "source")

def ingest_history(con, path, read=read_history):
    rows, bad = read(path)
    before = con.execute("SELECT count(*) FROM typed_prompts").fetchone()[0]
    if rows:
        known = set(con.execute("SELECT session_id, ts, text FROM typed_prompts").fetchall())
        fresh = [row for row in rows if (row[2], row[0], row[3]) not in known]
        if fresh:
            insert_rows(con, "typed_prompts", fresh, HISTORY_COLUMNS, "INSERT OR IGNORE")
        expanded = [(full, sid, ts, text) for ts, _project, sid, text, _pasted, full, _source in rows if full != text]
        if expanded:
            con.executemany(
                "UPDATE typed_prompts SET full_text = ? WHERE session_id = ? AND ts = ? AND text = ?", expanded,
            )
    after = con.execute("SELECT count(*) FROM typed_prompts").fetchone()[0]
    return after - before, bad

def read_sent_log(path):
    sent = {}
    bad = 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
            digest, kind = rec["sha256"], rec["kind"]
            if not isinstance(digest, str) or kind not in SENT_KINDS:
                raise ValueError(line)
            sent.setdefault(digest, (digest, kind, rec.get("ts")))
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            bad += 1
    return list(sent.values()), bad

def ingest_sent_log(con, path):
    rows, bad = read_sent_log(path) if path.exists() else ([], 0)
    if rows:
        con.executemany("INSERT OR IGNORE INTO sent_prompts VALUES (?, ?, ?)", rows)
    return bad

def recompute_sent_by(con):
    kinds = dict(con.execute("SELECT sha256, kind FROM sent_prompts").fetchall())
    texts = con.execute("SELECT DISTINCT coalesce(full_text, text) FROM typed_prompts").fetchall()
    found = [(kinds[text_hash(t)], t) for (t,) in texts if t is not None and text_hash(t) in kinds]
    con.execute("UPDATE typed_prompts SET sent_by = NULL WHERE sent_by IS NOT NULL")
    if found:
        con.executemany("UPDATE typed_prompts SET sent_by = ? WHERE coalesce(full_text, text) = ?", found)

def adopt_session_projects(con):
    con.execute(
        "UPDATE typed_prompts SET project = s.project FROM "
        "(SELECT session_id, min(project) AS project FROM sessions "
        "WHERE agent_id = '' AND project <> '' GROUP BY session_id) s "
        "WHERE typed_prompts.project = '' AND typed_prompts.session_id = s.session_id"
    )

def ingest_units(con, runs):
    known = {row[0]: row for row in con.execute(f"SELECT {', '.join(columns('units'))} FROM units").fetchall()}
    changing = 0
    for folder in insights_units.folders(runs):
        try:
            unit = insights_units.read(folder)
        except insights_units.Changing:
            changing += 1
            continue
        if unit is None:
            continue
        row = tuple({**unit, "path": str(folder), "project": unit_project(folder)}[c] for c in columns("units"))
        if known.get(row[0]) != row:
            replace_row(con, "units", row)
    return con.execute("SELECT count(*) FROM units").fetchone()[0] - len(known), changing

def ingest_checks(con, check_dir):
    projects = [row[0] for row in con.execute("SELECT DISTINCT project FROM sessions WHERE project <> ''").fetchall()]
    added = bad_total = 0
    names = ("project", *insights_checks.FIELDS)
    for project, history in insights_checks.histories(check_dir, projects):
        rows, bad = insights_checks.read_history(history)
        bad_total += bad
        known = set(con.execute("SELECT line_sha256, occurrence FROM checks WHERE project = ?", [project]).fetchall())
        fresh = [(project, *row) for row in rows if row[:2] not in known]
        if fresh:
            insert_rows(con, "checks", fresh, names)
            added += len(fresh)
        budgets = insights_checks.budgets(project)
        if budgets is None:
            continue
        con.execute("DELETE FROM check_budgets WHERE project = ? AND NOT list_contains(?::VARCHAR[], mode)", [project, list(budgets)])
        for mode, seconds in budgets.items():
            replace_row(con, "check_budgets", (project, mode, seconds))
    return added, bad_total

def ingest(con, root, codex_root=None, plan_runs=None):
    root = Path(root).expanduser()
    files_read = skipped = bad_total = 0
    counts = {table: 0 for table in COLUMNS if table in ("sessions", "messages", "tool_calls", "typed_prompts")}
    files = [(path, read_transcript) for path in sorted((root / "projects").glob("**/*.jsonl"))]
    if codex_root is not None:
        codex_files = sorted((Path(codex_root).expanduser() / "sessions").glob("**/rollout-*.jsonl"))
        files += [(path, read_codex_transcript) for path in codex_files]
    for path, read in files:
        stat = path.stat()
        known = con.execute("SELECT size, mtime, reader FROM sources WHERE path = ?", [str(path)]).fetchone()
        if known == (stat.st_size, stat.st_mtime, READER_VERSION):
            skipped += 1
            continue
        transcript = read(path)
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
    if codex_root is not None:
        codex_history = Path(codex_root).expanduser() / "history.jsonl"
        if codex_history.exists():
            added, bad = ingest_history(con, codex_history, read_codex_history)
            counts["typed_prompts"] += added
            bad_total += bad
    con.execute("UPDATE typed_prompts SET source = 'claude-code' WHERE source IS NULL")
    from bkf_store import store_dir

    bad_total += ingest_sent_log(con, store_dir() / SENT_LOG_NAME)
    renormalize_projects(con)
    adopt_session_projects(con)
    recompute_sent_by(con)
    units, changing = ingest_units(con, Path(plan_runs).expanduser()) if plan_runs is not None else (0, 0)
    check_lines, bad = ingest_checks(con, store_dir() / "check")
    bad_total += bad
    rows = ", ".join(f"{table} {n}" for table, n in counts.items())
    print(f"files read {files_read}, skipped {skipped}, rows added: {rows}, bad lines {bad_total}")
    left = f", {changing} changing now and left for the next ingest" if changing else ""
    print(f"units added {units}{left}; check lines added {check_lines}")
