#!/usr/bin/env python3
"""Rank Claude Code sessions by consumption and digest one of them.

Standard library only. Reads the session records under a projects folder and
prints Markdown. It never writes or changes anything, and it calls no model.

  session_review.py rank [--days N] [--top N] [--project TEXT] [--root DIR]
  session_review.py digest SESSION_ID [--max-chars N] [--root DIR]
"""

import argparse
import hashlib
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_ROOT = Path.home() / ".claude" / "projects"
DEFAULT_DAYS = 14
DEFAULT_TOP = 10
# Claude Code shows the agent only a preview of a Bash result above 30000 characters.
DEFAULT_MAX_CHARS = 28000

# A signal is shown only above its threshold.
LONG_CONTEXT_TOKENS = 200_000
PREFIX_TOKENS = 40_000
BIG_RESULT_CHARS = 20_000
BIG_RESULTS_MIN = 1
REREADS_MIN = 3
ERROR_RUN_MIN = 3
INTERRUPTIONS_MIN = 1
WAIT_LOOPS_MIN = 10

# Weight per token kind, in input-token equivalents.
W_INPUT = 1.0
W_CACHE_WRITE_5M = 1.25
W_CACHE_WRITE_1H = 2.0
W_CACHE_READ = 0.1
W_OUTPUT = 5.0

USER_TEXT_CHARS = 600
ASSISTANT_TEXT_CHARS = 300
TOOL_ARG_CHARS = 120
ERROR_CHARS = 200
TITLE_CHARS = 60
LARGEST_RESULTS = 10
EVIDENCE_ITEMS = 5
SUBAGENTS_SHOWN = 15

INTERRUPT_PREFIX = "[Request interrupted by user"
LABELED_ORIGINS = {
    "task-notification": "TASK-NOTIFICATION",
    "peer": "PEER",
    "coordinator": "COORDINATOR",
    "auto-continuation": "AUTO-CONTINUATION",
}
ARG_KEYS = ("command", "file_path", "pattern", "path", "url", "query", "description", "prompt")
WEIGHT_NOTE = (
    "Weight is input-token equivalents (input 1, cache write 5 min 1.25, cache write 1 h 2, "
    "cache read 0.1, output 5): not money, and not adjusted for the price of a model."
)


WAIT_TOOLS = ("Monitor", "ScheduleWakeup")
WAIT_COMMAND = re.compile(
    r"\bsleep\b|\bpgrep\b|\bkill\s+-0\b|\bps\s+(?:aux\b|-)|\bbkf\s+merge\s+wait\b"
)


class SessionError(Exception):
    """A session id that matches no session or several."""


@dataclass
class Request:
    num: int
    context: int
    weight: float


@dataclass
class ToolCall:
    req: int
    tool: str
    arg: str
    chars: int | None = None
    is_error: bool = False
    error: str | None = None
    wait: bool = False


@dataclass
class FileScan:
    path: Path
    main: bool
    bad_lines: int = 0
    model: str | None = None
    custom_title: str | None = None
    ai_title: str | None = None
    first_typed: str | None = None
    requests: list = field(default_factory=list)
    tool_calls: list = field(default_factory=list)
    rereads: list = field(default_factory=list)  # (request, file name)
    error_runs: list = field(default_factory=list)  # (request, tool, failures)
    wait_weight: float = 0.0  # weight of the wait requests
    repeated_weight: float = 0.0  # weight of the wait requests that follow another wait request
    wait_runs: list = field(default_factory=list)  # (first request, length) of runs of 2 or more waits
    interruptions: list = field(default_factory=list)  # request numbers
    typed: list = field(default_factory=list)  # request numbers
    compactions: list = field(default_factory=list)  # (request, pre, post, trigger)
    trail: list = field(default_factory=list)  # main file only, when kept

    @property
    def weight(self):
        return sum(r.weight for r in self.requests)

    @property
    def peak(self):
        return max((r.context for r in self.requests), default=0)


@dataclass
class Session:
    project: str
    sid: str
    main: Path | None = None
    subs: list = field(default_factory=list)

    def files(self):
        return ([self.main] if self.main else []) + list(self.subs)


@dataclass
class Loaded:
    session: Session
    main: FileScan | None
    subs: list  # FileScan per subagent file, in session.subs order
    meta: list  # dict per subagent file, {} when missing

    @property
    def scans(self):
        """(label prefix for evidence, scan) for every file of the session."""
        out = [("", self.main)] if self.main else []
        for path, scan in zip(self.session.subs, self.subs):
            out.append(("sub:%s " % path.stem[:12], scan))
        return out

    @property
    def weight(self):
        return sum(scan.weight for _, scan in self.scans)

    @property
    def sub_weight(self):
        return sum(scan.weight for scan in self.subs)

    @property
    def requests(self):
        return sum(len(scan.requests) for _, scan in self.scans)

    @property
    def peak(self):
        return max((scan.peak for _, scan in self.scans), default=0)

    @property
    def first(self):
        if self.main and self.main.requests:
            return self.main.requests[0].context
        return None

    @property
    def bad_lines(self):
        return sum(scan.bad_lines for _, scan in self.scans)

    @property
    def wait_weight(self):
        return sum(scan.wait_weight for _, scan in self.scans)

    @property
    def repeated_weight(self):
        return sum(scan.repeated_weight for _, scan in self.scans)

    @property
    def title(self):
        if self.main is None:
            return "(no main file)"
        return self.main.custom_title or self.main.ai_title or self.main.first_typed or ""


@dataclass
class Signal:
    name: str
    shown: bool
    value: str
    evidence: list


def flat(value):
    return re.sub(r"\s+", " ", value).strip()


def clip(value, limit):
    value = flat(value)
    return value if len(value) <= limit else value[:limit].rstrip() + "..."


def fmt_tokens(n):
    if n is None:
        return "-"
    return "%.0fk" % (n / 1000) if n >= 1000 else str(n)


def fmt_m(weight):
    return "%.2f" % (weight / 1_000_000)


def pct(part, whole):
    return "%.1f%%" % (100 * part / whole) if whole else "0.0%"


def as_number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def usage_weight(usage):
    tokens_in = as_number(usage.get("input_tokens"))
    read = as_number(usage.get("cache_read_input_tokens"))
    out = as_number(usage.get("output_tokens"))
    writes = as_number(usage.get("cache_creation_input_tokens"))
    detail = usage.get("cache_creation")
    hour = as_number(detail.get("ephemeral_1h_input_tokens")) if isinstance(detail, dict) else 0
    five_min = max(writes - hour, 0)
    weight = (
        tokens_in * W_INPUT
        + five_min * W_CACHE_WRITE_5M
        + hour * W_CACHE_WRITE_1H
        + read * W_CACHE_READ
        + out * W_OUTPUT
    )
    return weight, tokens_in + writes + read


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
        )
    return ""


def main_arg(data):
    if not isinstance(data, dict):
        return ""
    for key in ARG_KEYS:
        value = data.get(key)
        if isinstance(value, str) and value:
            return clip(value, TOOL_ARG_CHARS)
    for value in data.values():
        if isinstance(value, str) and value:
            return clip(value, TOOL_ARG_CHARS)
    return ""


def bash_key(data):
    """A digest of a Bash command, so that a repeated command is recognised without keeping it."""
    command = data.get("command")
    if not isinstance(command, str):
        return None
    return hashlib.sha256(command.encode("utf-8", "replace")).hexdigest()


class _Reader:
    """State of one pass over the records of one file."""

    def __init__(self, scan, keep_trail):
        self.scan = scan
        self.keep_trail = keep_trail
        self.seen = set()
        self.current = 0
        self.pending = []  # user trail events waiting for the request they start
        self.calls = {}  # tool_use id -> ToolCall
        self.reads = {}  # Read input -> file path, cleared by Edit/Write and compaction
        self.run = None  # [tool, failures in a row, first request]
        self.req_calls = 0  # tool calls of the current request
        self.req_waits = 0  # those that are waits
        self.cur_bash = []  # digest of each Bash command of the current request
        self.prev_bash = None  # digest of the only Bash command of the previous request
        self.cur_weight = 0.0
        self.wait_run = None  # [first request, length] of the wait requests running now

    def record(self, rec):
        kind = rec.get("type")
        if kind == "assistant":
            self.assistant(rec)
        elif kind == "user":
            self.user(rec)
        elif kind == "system" and rec.get("subtype") == "compact_boundary":
            self.compaction(rec)
        elif kind in ("custom-title", "ai-title"):
            value = rec.get("customTitle" if kind == "custom-title" else "aiTitle")
            if isinstance(value, str) and value:
                if kind == "custom-title":
                    self.scan.custom_title = value
                else:
                    self.scan.ai_title = value

    def assistant(self, rec):
        msg = rec.get("message")
        if not isinstance(msg, dict) or msg.get("model") == "<synthetic>":
            return
        key = rec.get("requestId") or msg.get("id")
        if key is None or key not in self.seen:
            if key is not None:
                self.seen.add(key)
            self.new_request(msg.get("usage"), msg.get("model"))
        content = msg.get("content")
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict):
                self.block(block)

    def new_request(self, usage, model):
        self.close_request()
        self.current += 1
        for event in self.pending:
            event["req"] = self.current
        self.pending = []
        if isinstance(usage, dict):
            weight, context = usage_weight(usage)
            self.scan.requests.append(Request(self.current, context, weight))
            self.cur_weight = weight
        if model and not self.scan.model:
            self.scan.model = model

    def is_wait(self, name, data, key):
        if name in WAIT_TOOLS:
            return True
        if name != "Bash" or key is None:
            return False
        if key == self.prev_bash:
            return True
        return data.get("run_in_background") is not True and WAIT_COMMAND.search(data["command"]) is not None

    def close_request(self):
        """Settles the request that ends now: whether it is a wait, and its Bash command for the next one."""
        is_wait = self.req_calls > 0 and self.req_waits == self.req_calls
        self.prev_bash = self.cur_bash[0] if len(self.cur_bash) == 1 else None
        if is_wait:
            self.scan.wait_weight += self.cur_weight
            if self.wait_run:
                self.wait_run[1] += 1
                self.scan.repeated_weight += self.cur_weight
            else:
                self.wait_run = [self.current, 1]
        else:
            self.close_wait_run()
        self.cur_bash = []
        self.req_calls = self.req_waits = 0
        self.cur_weight = 0.0

    def close_wait_run(self):
        if self.wait_run and self.wait_run[1] >= 2:
            self.scan.wait_runs.append((self.wait_run[0], self.wait_run[1]))
        self.wait_run = None

    def block(self, block):
        kind = block.get("type")
        if kind == "text":
            value = block.get("text")
            if self.keep_trail and isinstance(value, str) and value.strip():
                self.scan.trail.append({"kind": "text", "req": self.current, "text": value[:ASSISTANT_TEXT_CHARS]})
        elif kind == "tool_use":
            self.tool_use(block)

    def tool_use(self, block):
        tool_id = block.get("id")
        if tool_id in self.calls:
            return
        name = block.get("name") if isinstance(block.get("name"), str) else "?"
        data = block.get("input") if isinstance(block.get("input"), dict) else {}
        key = bash_key(data) if name == "Bash" else None
        call = ToolCall(req=self.current, tool=name, arg=main_arg(data), wait=self.is_wait(name, data, key))
        self.calls[tool_id] = call
        self.scan.tool_calls.append(call)
        self.req_calls += 1
        self.req_waits += call.wait
        if name == "Bash":
            self.cur_bash.append(key)
        if self.keep_trail:
            self.scan.trail.append({"kind": "tool", "req": self.current, "call": call})
        path = data.get("file_path") if isinstance(data.get("file_path"), str) else ""
        if name == "Read":
            key = json.dumps(data, sort_keys=True)
            if key in self.reads:
                self.scan.rereads.append((self.current, Path(path).name))
            else:
                self.reads[key] = path
        elif name in ("Edit", "Write"):
            for key in [k for k, p in self.reads.items() if p == path]:
                del self.reads[key]

    def user(self, rec):
        msg = rec.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                self.result(block)
        value = text_of(content)
        if value.startswith(INTERRUPT_PREFIX):
            self.scan.interruptions.append(self.current)
            self.user_event("INTERRUPTED", value)
            return
        origin = rec.get("origin")
        origin = origin.get("kind") if isinstance(origin, dict) else None
        if rec.get("isCompactSummary"):
            self.user_event("COMPACT-SUMMARY", value)
        elif origin == "human" and not rec.get("isMeta"):
            if self.scan.main:
                self.scan.typed.append(self.current)
                if self.scan.first_typed is None:
                    self.scan.first_typed = flat(value)[:TITLE_CHARS]
            self.user_event("USER", value)
        elif origin in LABELED_ORIGINS:
            self.user_event(LABELED_ORIGINS[origin], value)

    def user_event(self, label, value):
        if not self.keep_trail:
            return
        event = {
            "kind": "user",
            "req": None,
            "label": label,
            "text": value[:USER_TEXT_CHARS],
            "more": len(value) > USER_TEXT_CHARS,
        }
        self.pending.append(event)
        self.scan.trail.append(event)

    def result(self, block):
        call = self.calls.get(block.get("tool_use_id"))
        if call is not None and call.chars is not None:
            return
        value = text_of(block.get("content"))
        failed = bool(block.get("is_error"))
        if call is not None:
            call.chars = len(value)
            call.is_error = failed
            call.error = value[:ERROR_CHARS] if failed else None
        self.error_run(call.tool if call else "?", call.req if call else self.current, failed)

    def error_run(self, tool, req, failed):
        if failed and self.run and self.run[0] == tool:
            self.run[1] += 1
            return
        self.close_run()
        if failed:
            self.run = [tool, 1, req]

    def close_run(self):
        if self.run and self.run[1] >= ERROR_RUN_MIN:
            self.scan.error_runs.append((self.run[2], self.run[0], self.run[1]))
        self.run = None

    def compaction(self, rec):
        meta = rec.get("compactMetadata")
        meta = meta if isinstance(meta, dict) else {}
        pre, post, trigger = meta.get("preTokens"), meta.get("postTokens"), meta.get("trigger")
        self.scan.compactions.append((self.current, pre, post, trigger))
        self.reads.clear()
        if self.keep_trail:
            self.scan.trail.append(
                {"kind": "compact", "req": self.current, "pre": pre, "post": post, "trigger": trigger}
            )

    def finish(self):
        self.close_request()
        self.close_wait_run()
        for event in self.pending:
            event["req"] = self.current
        self.pending = []
        self.close_run()


def scan_file(path, main, keep_trail=False):
    scan = FileScan(path=Path(path), main=main)
    reader = _Reader(scan, keep_trail and main)
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                scan.bad_lines += 1
                continue
            if not isinstance(rec, dict):
                scan.bad_lines += 1
                continue
            reader.record(rec)
    reader.finish()
    return scan


def discover(root):
    sessions = {}
    if not Path(root).is_dir():
        return sessions
    for project in sorted(Path(root).iterdir()):
        if not project.is_dir():
            continue
        for entry in sorted(project.iterdir()):
            if entry.is_file() and entry.suffix == ".jsonl":
                session = sessions.setdefault((project.name, entry.stem), Session(project.name, entry.stem))
                session.main = entry
            elif entry.is_dir() and (entry / "subagents").is_dir():
                session = sessions.setdefault((project.name, entry.name), Session(project.name, entry.name))
                session.subs = sorted((entry / "subagents").glob("*.jsonl"))
    return sessions


def read_meta(path):
    meta_path = path.parent / (path.stem + ".meta.json")
    try:
        with open(meta_path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_session(session, keep_trail=False):
    main = scan_file(session.main, True, keep_trail) if session.main else None
    subs = [scan_file(path, False) for path in session.subs]
    meta = [read_meta(path) for path in session.subs]
    return Loaded(session, main, subs, meta)


def load_selected(root, days, project, now):
    cutoff = now - days * 86400
    chosen = []
    for session in discover(root).values():
        if project and project.lower() not in session.project.lower():
            continue
        if any(path.stat().st_mtime >= cutoff for path in session.files()):
            chosen.append(load_session(session))
    return chosen


def signals(loaded):
    scans = loaded.scans
    over = [
        (r.context, tag, r.num)
        for tag, scan in scans
        for r in scan.requests
        if r.context > LONG_CONTEXT_TOKENS
    ]
    big = [(c.chars, tag, c) for tag, scan in scans for c in scan.tool_calls if (c.chars or 0) > BIG_RESULT_CHARS]
    rereads = [(tag, req, name) for tag, scan in scans for req, name in scan.rereads]
    runs = [(tag, req, tool, n) for tag, scan in scans for req, tool, n in scan.error_runs]
    interruptions = [(tag, req) for tag, scan in scans for req in scan.interruptions]
    wait_runs = [(tag, first, length) for tag, scan in scans for first, length in scan.wait_runs]
    repeated = sum(length - 1 for _, _, length in wait_runs)
    first = loaded.main.requests[0] if loaded.main and loaded.main.requests else None
    typed = len(loaded.main.typed) if loaded.main else 0

    def more(items):
        return ["+%d more" % (len(items) - EVIDENCE_ITEMS)] if len(items) > EVIDENCE_ITEMS else []

    big_sorted = sorted(big, key=lambda item: -item[0])
    big_total = sum(item[0] for item in big)
    return [
        Signal(
            "long-context",
            bool(over),
            fmt_tokens(loaded.peak),
            ["%sR%d %s" % (tag, num, fmt_tokens(ctx)) for ctx, tag, num in over[:EVIDENCE_ITEMS]] + more(over),
        ),
        Signal(
            "prefix",
            first is not None and first.context > PREFIX_TOKENS,
            fmt_tokens(first.context if first else None),
            ["R%d" % first.num] if first else [],
        ),
        Signal(
            "big-results",
            len(big) >= BIG_RESULTS_MIN,
            "%d (%s chars)" % (len(big), format(big_total, ",")),
            [
                "%sR%d %s %s chars" % (tag, c.req, c.tool, format(chars, ","))
                for chars, tag, c in big_sorted[:EVIDENCE_ITEMS]
            ]
            + more(big),
        ),
        Signal(
            "rereads",
            len(rereads) >= REREADS_MIN,
            str(len(rereads)),
            ["%sR%d %s" % (tag, req, name) for tag, req, name in rereads[:EVIDENCE_ITEMS]] + more(rereads),
        ),
        Signal(
            "repeated-errors",
            bool(runs),
            str(sum(n for _, _, _, n in runs)),
            ["%sR%d %s x%d" % (tag, req, tool, n) for tag, req, tool, n in runs[:EVIDENCE_ITEMS]] + more(runs),
        ),
        Signal(
            "wait-loops",
            repeated >= WAIT_LOOPS_MIN,
            "%d (%s M, %s)"
            % (repeated, fmt_m(loaded.repeated_weight), pct(loaded.repeated_weight, loaded.weight)),
            [
                "%sR%d x%d" % (tag, first, length)
                for tag, first, length in sorted(wait_runs, key=lambda run: -run[2])[:EVIDENCE_ITEMS]
            ]
            + more(wait_runs),
        ),
        Signal(
            "interruptions",
            len(interruptions) >= INTERRUPTIONS_MIN,
            str(len(interruptions)),
            ["%sR%d" % (tag, req) for tag, req in interruptions[:EVIDENCE_ITEMS]] + more(interruptions),
        ),
        Signal("user-messages", True, str(typed), []),
    ]


def signal_cell(items):
    shown = ["%s %s" % (s.name, s.value) for s in items if s.shown]
    return "; ".join(shown) if shown else "-"


def render_rank(loaded, days, top):
    total = sum(l.weight for l in loaded)
    files = sum(len(l.scans) for l in loaded)
    bad = sum(l.bad_lines for l in loaded)
    ordered = sorted(loaded, key=lambda l: (-l.weight, l.session.sid))
    summary = "Read %d sessions (%d files) changed in the last %d days; total weight %s M" % (
        len(loaded), files, days, fmt_m(total))
    if bad:
        summary += "; %d unparseable lines skipped" % bad
    summary += "; waits %s of the weight, repeated waits %s" % (
        pct(sum(l.wait_weight for l in loaded), total),
        pct(sum(l.repeated_weight for l in loaded), total),
    )
    summary += "; showing the top %d." % min(top, len(ordered))
    lines = [
        summary,
        WEIGHT_NOTE,
        "",
        "| Session | Project | Title | Weight (M) | % of total | Requests | % from subagents "
        "| First context | Peak context | Signals |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for l in ordered[:top]:
        title = clip(l.title.replace("|", "/"), TITLE_CHARS)
        lines.append(
            "| %s | %s | %s | %s | %s | %d | %s | %s | %s | %s |"
            % (
                l.session.sid,
                l.session.project,
                title,
                fmt_m(l.weight),
                pct(l.weight, total),
                l.requests,
                pct(l.sub_weight, l.weight),
                fmt_tokens(l.first),
                fmt_tokens(l.peak),
                signal_cell(signals(l)),
            )
        )
    return "\n".join(lines) + "\n"


def _event_line(event, context):
    req = event["req"]
    where = "R%d ctx %s" % (req, fmt_tokens(context.get(req)))
    kind = event["kind"]
    if kind == "user":
        body = "%s: %s%s" % (event["label"], flat(event["text"]), "..." if event["more"] else "")
    elif kind == "text":
        body = "ASSISTANT: %s" % clip(event["text"], ASSISTANT_TEXT_CHARS)
    elif kind == "tool":
        call = event["call"]
        body = "TOOL %s %s -> %s" % (
            call.tool,
            call.arg or "-",
            "no result" if call.chars is None else "%s chars" % format(call.chars, ","),
        )
        if call.is_error:
            body += " ERROR: %s" % flat(call.error or "")
    else:
        body = "COMPACTION %s -> %s tokens (trigger %s)" % (event["pre"], event["post"], event["trigger"])
    return "%s %s" % (where, body)


def _priorities(events):
    """Priority 1 to 4 of each trail event, in the order the brief gives."""
    levels = [4] * len(events)
    last_text = None
    for i, event in enumerate(events):
        kind = event["kind"]
        if kind == "text":
            last_text = i
        elif kind == "compact" or (kind == "user" and event["label"] in ("USER", "INTERRUPTED")):
            levels[i] = 1
            if kind == "user" and last_text is not None:
                levels[last_text] = 2
        elif kind == "tool" and event["call"].is_error:
            levels[i] = 3
    return levels


def _gap_kind(event):
    kind = event["kind"]
    if kind == "user":
        return event["label"]
    if kind == "text":
        return "text"
    if kind == "tool":
        return event["call"].tool
    return "COMPACTION"


def _gap_marker(events, first, last):
    """One line for the events left out between two kept lines (indices, inclusive)."""
    counts = {}
    for event in events[first:last + 1]:
        key = _gap_kind(event)
        counts[key] = counts.get(key, 0) + 1
    low = min(event["req"] for event in events[first:last + 1])
    high = max(event["req"] for event in events[first:last + 1])
    span = "R%d" % low if low == high else "R%d-R%d" % (low, high)
    parts = ", ".join(
        "%s %d" % item for item in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    )
    return "... %s: %s ..." % (span, parts)


def _render(events, lines, keep):
    out = []
    i = 0
    while i < len(lines):
        if keep[i]:
            out.append(lines[i])
            i += 1
            continue
        j = i
        while j + 1 < len(lines) and not keep[j + 1]:
            j += 1
        out.append(_gap_marker(events, i, j))
        i = j + 1
    return out


def _alternate(pool):
    """The pool from its start and its end alternately: first, last, second, second to last..."""
    order = []
    low, high = 0, len(pool) - 1
    while low <= high:
        order.append(pool[low])
        low += 1
        if low <= high:
            order.append(pool[high])
            high -= 1
    return order


def _size(out):
    return sum(len(line) + 1 for line in out)


def select_trail(events, lines, budget):
    """The trail lines and gap markers that fit in budget characters, with their markers counted.

    Priorities are added whole while they fit. The first one that does not fit keeps its
    lines from the start and the end alternately, and the lower ones are dropped. The size
    is measured on the output itself, markers included, so the result always fits.
    """
    if not events:
        return []
    keep = [False] * len(lines)
    if _size(_render(events, lines, keep)) > budget:
        return []
    levels = _priorities(events)
    for level in (1, 2, 3, 4):
        pool = [i for i, value in enumerate(levels) if value == level]
        if not pool:
            continue
        whole = keep[:]
        for i in pool:
            whole[i] = True
        if _size(_render(events, lines, whole)) <= budget:
            keep = whole
            continue
        order = _alternate(pool)
        base = keep

        def with_first(count):
            trial = base[:]
            for i in order[:count]:
                trial[i] = True
            return trial

        low, high = 0, len(order)
        while high - low > 1:
            middle = (low + high) // 2
            if _size(_render(events, lines, with_first(middle))) <= budget:
                low = middle
            else:
                high = middle
        keep = with_first(low)
        break
    return _render(events, lines, keep)


def render_digest(loaded, max_chars):
    session = loaded.session
    head = [
        "# Session %s" % session.sid,
        "",
        "Project: %s. Title: %s" % (session.project, clip(loaded.title, 200)),
        "Weight %s M; requests %d; from subagents %s; first context %s; peak context %s."
        % (
            fmt_m(loaded.weight),
            loaded.requests,
            pct(loaded.sub_weight, loaded.weight),
            fmt_tokens(loaded.first),
            fmt_tokens(loaded.peak),
        ),
        "Files: %s and %d subagent file(s)."
        % ("main file" if loaded.main else "no main file", len(loaded.subs)),
    ]
    if loaded.bad_lines:
        head.append("Unparseable lines skipped: %d." % loaded.bad_lines)
    head += ["", "## Signals"]
    for s in signals(loaded):
        if not s.shown and s.name != "user-messages":
            continue
        line = "- %s %s" % (s.name, s.value)
        if s.evidence:
            line += ": " + "; ".join(s.evidence)
        head.append(line)
    head += ["", "## Subagents (costliest first)"]
    ranked = sorted(zip(session.subs, loaded.subs, loaded.meta), key=lambda item: -item[1].weight)
    for path, scan, meta in ranked[:SUBAGENTS_SHOWN]:
        description = clip(meta.get("description") or "(no meta file)", 120)
        model = meta.get("model") or scan.model or "?"
        head.append(
            "- sub:%s %s; model %s; weight %s M; %d requests; peak context %s"
            % (path.stem[:12], description, model, fmt_m(scan.weight), len(scan.requests), fmt_tokens(scan.peak))
        )
    if not ranked:
        head.append("None.")
    elif len(ranked) > SUBAGENTS_SHOWN:
        head.append("... and %d more." % (len(ranked) - SUBAGENTS_SHOWN))
    head += ["", "## Largest tool results (whole session)"]
    largest = sorted(
        ((tag, c) for tag, scan in loaded.scans for c in scan.tool_calls if c.chars),
        key=lambda item: (-item[1].chars, item[0], item[1].req),
    )[:LARGEST_RESULTS]
    for tag, c in largest:
        head.append("- %sR%d %s %s %s chars" % (tag, c.req, c.tool, c.arg or "-", format(c.chars, ",")))
    if not largest:
        head.append("None.")
    head += ["", "## Trail"]
    fixed = "\n".join(head) + "\n"
    budget = max_chars - len(fixed)
    if loaded.main is None:
        trail = ["(no main file: the trail is not available)"]
    elif not loaded.main.trail:
        trail = ["(no messages)"]
    else:
        context = {r.num: r.context for r in loaded.main.requests}
        lines = [_event_line(event, context) for event in loaded.main.trail]
        trail = select_trail(loaded.main.trail, lines, budget)
    if _size(trail) > budget:
        trail = []
    text = fixed + "".join(line + "\n" for line in trail)
    # Only a header longer than N reaches this cut: the trail is already sized to fit.
    return text if len(text) <= max_chars else fixed[:max_chars]


def digest(root, prefix, max_chars):
    sessions = discover(root)
    matches = [s for (_, sid), s in sessions.items() if sid.startswith(prefix)]
    if not matches:
        raise SessionError("no session id starts with %r" % prefix)
    if len(matches) > 1:
        raise SessionError(
            "%d sessions start with %r: %s" % (len(matches), prefix, ", ".join(s.sid for s in matches))
        )
    return render_digest(load_session(matches[0], keep_trail=True), max_chars)


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    rank = commands.add_parser("rank", help="table of sessions, costliest first")
    rank.add_argument("--days", type=positive, default=DEFAULT_DAYS)
    rank.add_argument("--top", type=positive, default=DEFAULT_TOP)
    rank.add_argument("--project")
    rank.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    show = commands.add_parser("digest", help="one session in at most N characters")
    show.add_argument("session")
    show.add_argument("--max-chars", type=positive, default=DEFAULT_MAX_CHARS)
    show.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    args = parser.parse_args(argv)
    try:
        if args.command == "rank":
            loaded = load_selected(args.root, args.days, args.project, time.time())
            sys.stdout.write(render_rank(loaded, args.days, args.top))
        else:
            sys.stdout.write(digest(args.root, args.session, args.max_chars))
    except SessionError as exc:
        print("session_review: %s" % exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
