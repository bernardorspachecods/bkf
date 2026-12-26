from __future__ import annotations

import io
import json
import os
import re
import shlex
import sys
from typing import NamedTuple

from insights_area import section, short_names, table

CHARS_PER_TOKEN = 4
LAUNCH = ["bkf", "unit", "launch"]


class Call(NamedTuple):
    request_no: int
    tool: str
    arg: str
    input_json: str
    result_chars: int | None
    is_error: bool | None


_WORD = r"""(?:"(?:\\.|[^"\\])*"|'[^']*'|\$\([^()]*\)|[^\s;&'"])"""
_PREFIXES = re.compile(
    rf"cd\s+{_WORD}+(?:\s+2>\s*/dev/null)?\s*(?:&&|;)"
    rf"|[A-Za-z_]\w*={_WORD}*(?:\s*(?:&&|;)|(?=\s))"
    r"|timeout\s+\d+(?:\.\d+)?[smhd]?(?=\s)"
)
READ_COMMANDS = frozenset("cat sed head tail grep rg awk nl wc ls find git".split())


def first_word(command):
    rest = command.lstrip()
    while match := _PREFIXES.match(rest):
        rest = rest[match.end():].lstrip()
    word = re.match(r"[^\s;&|<>()]*", rest)
    return word.group(0)


_PATTERNS = (
    ("unit diff", re.compile(r"diff\.patch|\bgit\s+(?:diff|show)\b")),
    ("agent output", re.compile(r"/launches/|/rounds/\d+/(?:problems\.md|gate/)|status\.log")),
)
_LATER_PATTERNS = (
    ("unit worktree", re.compile(r"/worktree\b")),
    ("plan files", re.compile(r"\.plan-runs|\bplan\.md\b|/briefs/|\bdecisions\.md\b")),
)
READ_SOURCES = ("unit diff", "agent output", "unit worktree", "plan files", "repo read")


def source_of(tool, arg):
    word = first_word(arg) if tool == "Bash" else ""
    for name, pattern in _PATTERNS:
        if pattern.search(arg):
            return name
    if word == "bkf":
        return "bkf output"
    for name, pattern in _LATER_PATTERNS:
        if pattern.search(arg):
            return name
    if tool == "Read" or word in READ_COMMANDS:
        return "repo read"
    return "other"


TO_END = sys.maxsize
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
_PUNCTUATION = "();<>|&\n"
_PIPELINE_ENDS = (";", "&&", "||", "&", ";;")
_IGNORED = ("echo", "printf", "ls", "wc", "true")
_SEARCHES = ("grep", "rg", "git", "awk", "tail", "find", "nl")
_HEREDOC_BODY = re.compile(
    r"""(?<!<)<<(?!<)(-?[ \t]*(['"]?)(\w+)\2[^\n]*)\n(?:.*?\n)??[ \t]*\3[ \t]*(?=\n|$)""", re.DOTALL
)
_SUBSTITUTION = re.compile(r"\$\([^()]*\)|`[^`]*`")
_UNKNOWN_OUTPUT = "$?"
_ASSIGNMENT = re.compile(r"([A-Za-z_]\w*)=(.*)", re.DOTALL)
_VARIABLE = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")


class Unparsed(Exception):
    pass


class _Script(io.StringIO):
    def readline(self):
        # ext: shlex skips a comment with readline, but the newline that ends it still separates commands.
        line = super().readline()
        if line.endswith("\n"):
            self.seek(self.tell() - 1)
        return line


def _segments(command):
    text = _HEREDOC_BODY.sub(r"<<\1", command.replace("\\\n", ""))
    substitutions = 1
    while substitutions:
        text, substitutions = _SUBSTITUTION.subn(lambda _: _UNKNOWN_OUTPUT, text)
    lexer = shlex.shlex(_Script(text), posix=True, punctuation_chars=_PUNCTUATION)
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    words = []
    opens = True
    after_pipe = False
    for token in lexer:
        newlines = "\n" in token
        operator = token.strip("\n") if token and set(token) <= set(_PUNCTUATION) else None
        if operator in ("|", "|&"):
            if words:
                yield words, opens
            words, opens, after_pipe = [], False, True
        elif operator in _PIPELINE_ENDS or (operator == "" and newlines and not after_pipe):
            if words:
                yield words, opens
            words, opens, after_pipe = [], True, False
        elif operator != "":
            after_pipe = False
            words.append(token)
    if words:
        yield words, opens


def _without_timeout(words):
    if len(words) > 2 and words[0] == "timeout" and re.fullmatch(r"\d+(?:\.\d+)?[smhd]?", words[1]):
        return words[2:]
    return words


def runs_launch(call):
    if call.tool != "Bash":
        return False
    try:
        for words, _ in _segments(call.arg):
            while words and (_ASSIGNMENT.match(words[0]) or words != _without_timeout(words)):
                words = words[1:] if _ASSIGNMENT.match(words[0]) else _without_timeout(words)
            if words and [os.path.basename(words[0]), *words[1 : len(LAUNCH)]] == LAUNCH:
                return True
    except ValueError:
        return False
    return False


def _expand(word, variables):
    return _VARIABLE.sub(lambda m: variables.get(m[1] or m[2], m[0]), word)


def _path(name, cwd):
    if not name or any(c in name for c in "$*?["):
        raise Unparsed
    return os.path.normpath(os.path.join(cwd, os.path.expanduser(name)))


def _segment_reads(words, cwd):
    command, args = words[0], words[1:]
    if command == "cat" and args and not any(a.startswith("-") or set(a) <= set(_PUNCTUATION) for a in args):
        return [(_path(a, cwd), 1, TO_END) for a in args]
    if command == "sed" and len(args) == 3 and args[0] == "-n":
        span = re.fullmatch(r"(\d+)(?:,(\d+))?p", args[1])
        if span:
            start = int(span[1])
            return [(_path(args[2], cwd), start, max(start, int(span[2] or start)))]
    if command == "head" and args and not args[-1].startswith("-"):
        options = " ".join(args[:-1])
        count = re.fullmatch(r"(?:-n (\d+)|-(\d+))?", options)
        if count:
            return [(_path(args[-1], cwd), 1, int(count[1] or count[2] or 10))]
    raise Unparsed


def bash_reads_and_searches(command, cwd):
    try:
        segments = [words for words, opens in _segments(command) if opens]
    except ValueError as error:
        raise Unparsed from error
    reads = []
    searches = False
    variables = {}
    for words in segments:
        assignments = [_ASSIGNMENT.fullmatch(w) for w in words]
        if all(assignments):
            for name, value in (a.groups() for a in assignments):
                value = _expand(value, variables)
                if any(c in value for c in "`*?["):
                    variables.pop(name, None)
                else:
                    variables[name] = value
            continue
        words = _without_timeout([_expand(w, variables) for w in words])
        if words[0] == "cd":
            if len(words) != 2 or words[1] == "-":
                raise Unparsed
            cwd = _path(words[1], cwd)
        elif words[0] in _SEARCHES:
            searches = True
        elif words[0] not in _IGNORED:
            reads += _segment_reads(words, cwd)
    return reads, searches


def read_tool_reads(arg, input_json, cwd):
    given = json.loads(input_json)
    start = int(given.get("offset") or 1)
    limit = given.get("limit")
    end = TO_END if limit is None else start + int(limit) - 1
    return [(os.path.normpath(os.path.join(cwd, os.path.expanduser(arg))), start, end)]


def _covered(ranges, start, end):
    for first, last in sorted(ranges):
        if first <= start:
            start = max(start, last + 1)
    return start > end


def _edited_path(call, cwd):
    name = call.arg
    if call.tool == "NotebookEdit":
        found = re.search(r'"notebook_path": ("(?:\\.|[^"\\])*")', call.input_json)
        name = json.loads(found[1]) if found else ""
    return os.path.normpath(os.path.join(cwd, os.path.expanduser(name)))


def read_kinds(calls, compactions, cwd):
    seen = {}
    commands = set()
    pending = sorted(compactions)
    kinds = []
    for call in calls:
        while pending and pending[0] < call.request_no:
            pending.pop(0)
            seen.clear()
            commands.clear()
        if call.tool in EDIT_TOOLS:
            seen.pop(_edited_path(call, cwd), None)
            commands.clear()
            kinds.append(None)
            continue
        command = " ".join(call.arg.split()) if call.tool == "Bash" else None
        reads, searches, parsed = [], False, True
        try:
            if call.tool == "Read":
                reads = read_tool_reads(call.arg, call.input_json, cwd)
            elif call.tool == "Bash":
                reads, searches = bash_reads_and_searches(call.arg, cwd)
            else:
                raise Unparsed
        except Unparsed:
            parsed = False
        covered = bool(reads) and all(_covered(seen.get(path, ()), start, end) for path, start, end in reads)
        if command in commands or covered:
            kind = "re-read"
        elif not parsed:
            kind = "unparsed"
        elif reads:
            kind = "first read"
        else:
            kind = "search" if searches else None
        kinds.append(kind)
        if kind and command is not None:
            commands.add(command)
        put_nothing_in_context = call.tool == "Read" and call.is_error
        if not put_nothing_in_context:
            for path, start, end in reads:
                seen.setdefault(path, []).append((start, end))
    return kinds


class Result(NamedTuple):
    source: str
    read: str | None
    chars: int
    weighted_chars: int


def session_results(calls, compactions, requests, cwd):
    start = next(c.request_no for c in calls if runs_launch(c))
    results = []
    for call, kind in zip(calls, read_kinds(calls, compactions, cwd)):
        if call.request_no < start or call.result_chars is None:
            continue
        end = min((n for n in compactions if n >= call.request_no), default=requests)
        source = source_of(call.tool, call.arg)
        results.append(Result(
            source, kind if source in READ_SOURCES else None, call.result_chars,
            call.result_chars * (end - call.request_no),
        ))
    return start, results


def _totals(results):
    chars = sum(r.chars for r in results)
    weighted = sum(r.weighted_chars for r in results)
    return len(results), round(chars / CHARS_PER_TOKEN), round(weighted / CHARS_PER_TOKEN)


def _share(part, whole):
    return f"{part * 100 / whole:.1f}%" if whole else "-"


def _group(results, key):
    groups = {}
    for result in results:
        groups.setdefault(key(result), []).append(result)
    return groups


class Coordinator(NamedTuple):
    session_id: str
    project: str
    cwd: str
    started: str
    requests: int
    compactions: int
    first_launch: int


def coordinators(scope, window):
    calls = {}
    for session_id, *call in scope.con.execute(
        "SELECT session_id, request_no, tool, coalesce(arg, ''), input_json, result_chars, is_error FROM tool_calls "
        "WHERE agent_id = '' AND contains(arg, ?) AND session_id IN (SELECT session_id FROM sessions "
        "WHERE agent_id = '' AND started_at >= ? AND started_at < ?) ORDER BY session_id, seq",
        [LAUNCH[-1], *window.stamps],
    ).fetchall():
        calls.setdefault(session_id, []).append(Call(*call))
    first = {sid: next((c.request_no for c in found if runs_launch(c)), None) for sid, found in calls.items()}
    rows = scope.con.execute(
        "SELECT session_id, coalesce(project, ''), coalesce(cwd, ''), started_at, requests, compactions "
        "FROM sessions WHERE agent_id = '' AND started_at >= ? AND started_at < ? ORDER BY started_at, session_id",
        window.stamps,
    ).fetchall()
    return [Coordinator(*row, first[row[0]]) for row in rows
            if first.get(row[0]) is not None and not scope.excluded(row[1])]


class Measured(NamedTuple):
    sessions: list
    everything: list
    skipped: int


def measured(scope, window):
    sessions = []
    skipped = 0
    for coordinator in coordinators(scope, window):
        key = [coordinator.session_id]
        compactions = [r[0] for r in scope.con.execute(
            "SELECT request_no FROM compactions WHERE session_id = ? AND agent_id = ''", key).fetchall()]
        if coordinator.compactions and not compactions:
            skipped += 1
            continue
        calls = [Call(*row) for row in scope.con.execute(
            "SELECT request_no, tool, coalesce(arg, ''), input_json, result_chars, is_error FROM tool_calls "
            "WHERE session_id = ? AND agent_id = '' ORDER BY seq", key).fetchall()]
        _, results = session_results(calls, compactions, coordinator.requests, coordinator.cwd)
        sessions.append((coordinator, results))
    return Measured(sessions, [r for _, results in sessions for r in results], skipped)


def _breakdown(names, now, before):
    whole_now, whole_before = (_totals([r for rs in groups.values() for r in rs])[2] for groups in (now, before))
    rows = []
    for name in names:
        count, tokens, weighted = _totals(now.get(name, []))
        rows.append((name, count, tokens, weighted, _share(weighted, whole_now),
                     _share(_totals(before.get(name, []))[2], whole_before)))
    return rows


def detail(scope):
    now, before = (measured(scope, window) for window in scope.windows)
    by_source = [_group(m.everything, lambda r: r.source) for m in (now, before)]
    sources = sorted(set(by_source[0]) | set(by_source[1]),
                     key=lambda name: (-_totals(by_source[0].get(name, []))[2], name))
    source_rows = _breakdown(sources, *by_source)
    count, tokens, weighted = _totals(now.everything)
    earlier = _totals(before.everything)[2]
    source_rows.append(("total", count, tokens, weighted, _share(weighted, weighted), _share(earlier, earlier)))
    by_read = [_group([r for r in m.everything if r.read], lambda r: r.read) for m in (now, before)]

    names = short_names(sorted({c.project for c, _ in now.sessions}))
    session_rows = []
    for coordinator, results in sorted(now.sessions, key=lambda s: -_totals(s[1])[2])[: scope.top]:
        whole = _totals(results)[2]
        weights = {source: _totals(rs)[2] for source, rs in _group(results, lambda r: r.source).items()}
        largest = "-"
        if whole:
            source = max(weights, key=weights.get)
            largest = f"{source} ({_share(weights[source], whole)})"
        session_rows.append((coordinator.session_id, names[coordinator.project], coordinator.started[:10],
                             coordinator.requests - coordinator.first_launch + 1, whole, largest))
    shares = ("tokens", "weighted", "share", "share before")
    return section(
        "What fills a coordinator's context after its first launch",
        f"Coordinator sessions: {len(now.sessions)}, {len(before.sessions)} in the window before "
        f"({now.skipped} and {before.skipped} skipped: compacted before positions were recorded). "
        "tokens = result characters / 4; weighted = tokens x later requests that reread them before a compaction.",
        table(("source", "results", *shares), source_rows),
        table(("reads", "calls", *shares), _breakdown(("first read", "re-read", "search", "unparsed"), *by_read)),
        table(("session", "project", "started", "plan requests", "weighted", "largest source (share)"), session_rows),
    )
