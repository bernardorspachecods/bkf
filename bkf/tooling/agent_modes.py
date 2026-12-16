#!/usr/bin/env python3
import json
import re
import shlex
import sys
from pathlib import Path

STATE_DIR = Path.home() / ".agent-hooks" / "state"
PREFIX = re.compile(r"^\s*([wt])\s*:", re.IGNORECASE)

INSTRUCTIONS = {
    "w": (
        "MODE: IMPLEMENT (the user prefixed the prompt with 'w:', ignore the prefix itself). "
        "Implement right away. Do not ask for confirmation or present options first; "
        "pick sensible defaults, state them briefly, and do the work."
    ),
    "t": (
        "MODE: TALK / BRAINSTORM (the user prefixed the prompt with 't:', ignore the prefix itself). "
        "Discuss only. Do not implement anything: no file edits, no commands that change state. "
        "A hook blocks mutating tools in this mode. Reading and searching files is fine, and so is Bash when every command in it is read-only (ls, cat, rg, git log, psql with a single SELECT). "
        "Explore the idea, give opinions, compare approaches, ask questions."
    ),
}

READONLY_CMDS = {
    "ls", "cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "rg", "fd", "find", "tree",
    "file", "stat", "du", "df", "less", "more", "nl", "od", "xxd", "strings", "column",
    "base64", "shasum", "md5", "md5sum", "sha256sum", "diff", "cmp", "jq", "yq", "awk",
    "pwd", "basename", "dirname", "realpath", "readlink", "sort", "uniq", "cut", "tr",
    "echo", "printf", "true", "false", "date", "env", "printenv",
    "which", "type", "command", "whoami", "id", "hostname", "uname", "ps", "lsof",
    "cd", "pushd", "popd", "test", "[", "[[",
}
READONLY_GIT = {
    "status", "log", "diff", "show", "remote", "rev-parse", "ls-files", "blame",
    "describe", "ls-tree", "cat-file", "shortlog", "reflog", "rev-list", "merge-base",
    "grep", "name-rev", "for-each-ref",
}
GIT_READ_ONLY_WHEN = {
    "branch": {"--list", "-l", "-a", "-r", "--all", "--remotes", "--show-current", "--contains", "--merged", "--no-merged", "-v", "-vv"},
    "tag": {"--list", "-l", "--contains", "--points-at"},
    "config": {"--get", "--get-all", "--get-regexp", "--list", "-l"},
    "stash": {"list", "show"},
    "worktree": {"list"},
}
GIT_REMOTE_WRITE = {"add", "remove", "rm", "rename", "set-url", "prune", "set-head"}
GH_READ = {
    "pr": {"view", "list", "diff", "status", "checks"},
    "issue": {"view", "list", "status"},
    "repo": {"view", "list"},
    "run": {"view", "list"},
    "release": {"view", "list"},
}
BKF_READ = {"validate", "search", "search-eval", "orient"}
MUTATING_TOOLS = {
    "Edit", "Write", "NotebookEdit", "apply_patch", "MultiEdit",
    "write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content",
}

HARMLESS_REDIRECT = re.compile(r"\d*>>?\s*/dev/null|&>\s*/dev/null|\d*>&\d+|\d*<\s*\S+")
HEREDOC = re.compile(r"<<(-?)\s*(['\"]?)(\w+)\2")


def _heredocs(line, quote):
    found = []
    index = 0
    while index < len(line):
        char = line[index]
        if quote == "'":
            if char == "'":
                quote = None
        elif char == "\\":
            index += 1
        elif quote == '"':
            if char == '"':
                quote = None
        elif char == "#" and (index == 0 or line[index - 1] in " \t;&|()"):
            break
        elif char in "'\"":
            quote = char
        elif line.startswith("<<<", index):
            index += 3
            continue
        elif line.startswith("<<", index):
            match = HEREDOC.match(line, index)
            if match:
                found.append(match)
                index = match.end()
                continue
        index += 1
    return found, quote


def _heredoc_split(command):
    """The command without heredoc bodies, and the bodies bash expands (the delimiter is not quoted)."""
    kept = []
    expanding = []
    endings = []
    quote = None
    for line in command.split("\n"):
        if endings:
            delimiter, dash, expands = endings[0]
            if (line.lstrip("\t") if dash else line) == delimiter:
                del endings[0]
            elif expands:
                expanding.append(line)
            continue
        kept.append(line)
        found, quote = _heredocs(line, quote)
        endings.extend((match.group(3), match.group(1) == "-", match.group(2) == "") for match in found)
    return "\n".join(kept), "\n".join(expanding)


def _without_heredoc_bodies(command):
    return _heredoc_split(command)[0]


def _expanded_in(text, literal_quotes):
    """The inner text of each $(...) and backtick span that bash runs in text.

    Single quotes make a span literal, except in a heredoc body (literal_quotes), where quotes are plain text.
    """
    found = []
    quote = None
    index = 0
    while index < len(text):
        char = text[index]
        if not literal_quotes and quote == "'":
            if char == "'":
                quote = None
            index += 1
            continue
        if char == "\\":
            index += 2
            continue
        if not literal_quotes and char == "'" and quote is None:
            quote = "'"
            index += 1
            continue
        if not literal_quotes and char == '"':
            quote = None if quote == '"' else '"'
            index += 1
            continue
        if text.startswith("$(", index):
            end = _substitution_end(text, index)
            if end is None:
                found.append(text[index + 2:])
                break
            found.append(text[index + 2:end])
            index = end + 1
            continue
        if char == "`":
            end = _backtick_end(text, index + 1)
            if end is None:
                found.append(text[index + 1:])
                break
            found.append(text[index + 1:end])
            index = end + 1
            continue
        index += 1
    return found


def expansions(command):
    """The command text that bash runs inside the command, outside single quotes and in unquoted heredoc bodies."""
    text, bodies = _heredoc_split(command)
    return _expanded_in(text, literal_quotes=False) + _expanded_in(bodies, literal_quotes=True)


def state_file(session_id):
    return STATE_DIR / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', session_id or 'unknown')}.json"


def gh_api_is_readonly(args):
    for i, arg in enumerate(args):
        if arg in ("-f", "-F", "--field", "--raw-field", "--input") or arg.startswith(("-f", "-F", "--field=", "--raw-field=", "--input=")):
            return False
        if arg.startswith("--method=") or arg.startswith("-X") or arg == "--method":
            method = arg.split("=", 1)[1] if "=" in arg else (arg[2:] if arg.startswith("-X") and len(arg) > 2 else (args[i + 1] if i + 1 < len(args) else ""))
            if method.upper() != "GET":
                return False
    return True


PSQL_ARG_LETTERS = set("dhpUPRTFvcfoL")
PSQL_WRITE_ARGS = {"-f", "-o", "-L", "--file", "--output", "--log-file"}
PSQL_META = re.compile(r"\\(d\S*|l\+?|sf\+?|sv\+?|conninfo)(\s[^\\;]*)?$")
SQL_READ_START = re.compile(r"(select|show|table|values|explain)\b")
SQL_FORBIDDEN = re.compile(
    r"\b(into|analyze|analyse|nextval|setval|pg_terminate_backend|pg_cancel_backend|pg_reload_conf|"
    r"dblink\w*|lo_import|lo_export|copy)\b|[;\\]"
)


def psql_sql_is_readonly(sql):
    sql = sql.strip()
    if sql.endswith(";"):
        sql = sql[:-1].rstrip()
    if sql.startswith("\\"):
        return bool(PSQL_META.match(sql))
    lowered = sql.lower()
    return bool(SQL_READ_START.match(lowered)) and not SQL_FORBIDDEN.search(lowered)


def psql_is_readonly(args):
    commands = []
    i = 0
    while i < len(args):
        word = args[i]
        i += 1
        if word in PSQL_WRITE_ARGS or word.startswith(("--file=", "--output=", "--log-file=")):
            return False
        if word == "--command" or word.startswith("--command="):
            if "=" in word:
                commands.append(word.split("=", 1)[1])
            elif i < len(args):
                commands.append(args[i])
                i += 1
            continue
        if word.startswith("-") and not word.startswith("--") and len(word) > 1:
            for pos, letter in enumerate(word[1:], start=1):
                if letter in PSQL_ARG_LETTERS:
                    value = word[pos + 1:]
                    if not value and i < len(args):
                        value = args[i]
                        i += 1
                    if letter in "foL":
                        return False
                    if letter == "c":
                        commands.append(value)
                    break
    return bool(commands) and all(psql_sql_is_readonly(command) for command in commands)


def segment_is_readonly(words):
    name = words[0].rsplit("/", 1)[-1]
    rest = words[1:]
    if name == "git":
        i = 0
        while i < len(rest) and rest[i].startswith("-"):
            i += 2 if rest[i] in ("-C", "-c") else 1
        sub = rest[i] if i < len(rest) else ""
        args = rest[i + 1:]
        if sub == "remote":
            return not (GIT_REMOTE_WRITE & set(args))
        if sub in GIT_READ_ONLY_WHEN:
            return bool(GIT_READ_ONLY_WHEN[sub] & set(args)) or (sub == "branch" and not args)
        return sub in READONLY_GIT
    if name == "gh":
        if rest[:1] == ["api"]:
            return gh_api_is_readonly(rest[1:])
        return len(rest) >= 2 and rest[1] in GH_READ.get(rest[0], set())
    if name == "bkf":
        sub = rest[0] if rest else ""
        if sub == "inventory":
            return "--write" not in rest
        return sub in BKF_READ
    if name == "psql":
        return psql_is_readonly(rest)
    if name == "sed":
        return not any(w.startswith("-i") or w == "--in-place" for w in rest)
    if name == "find":
        return not any(w in ("-delete", "-exec", "-execdir", "-ok", "-fprint", "-fprintf") for w in rest)
    if name == "sort":
        return not any(w == "-o" or w.startswith("--output") for w in rest)
    if name == "awk":
        return not re.search(r"system\s*\(|getline|print[^;}]*>", " ".join(rest))
    return name in READONLY_CMDS


def _substitution_end(command, start):
    frames = [{"depth": 1, "quote": None}]
    index = start + 2
    while index < len(command):
        frame = frames[-1]
        quote = frame["quote"]
        char = command[index]
        if char == "\\":
            index += 2
            continue
        if quote == "'":
            if char == "'":
                frame["quote"] = None
            index += 1
            continue
        if quote == '"':
            if char == '"':
                frame["quote"] = None
                index += 1
                continue
            if command.startswith("$(", index):
                frames.append({"depth": 1, "quote": None})
                index += 2
                continue
            if char == "`":
                end = _backtick_end(command, index + 1)
                if end is None:
                    return None
                index = end + 1
                continue
            index += 1
            continue
        if char in "'\"":
            frame["quote"] = char
            index += 1
            continue
        if command.startswith("$(", index):
            frames.append({"depth": 1, "quote": None})
            index += 2
            continue
        if char == "`":
            end = _backtick_end(command, index + 1)
            if end is None:
                return None
            index = end + 1
            continue
        if char == "(":
            frame["depth"] += 1
        elif char == ")":
            frame["depth"] -= 1
            if frame["depth"] == 0:
                frames.pop()
                if not frames:
                    return index
        index += 1
    return None


def _backtick_end(command, start):
    escaped = False
    for index in range(start, len(command)):
        if escaped:
            escaped = False
        elif command[index] == "\\":
            escaped = True
        elif command[index] == "`":
            return index
    return None


def _shell_segments(command):
    segments = []
    current = []
    writes = []
    has_write = False
    quote = None
    index = 0

    def finish() -> None:
        nonlocal current, has_write
        segments.append("".join(current))
        writes.append(has_write)
        current = []
        has_write = False

    while index < len(command):
        char = command[index]
        if quote == "'":
            current.append(char)
            if char == "'":
                quote = None
            index += 1
            continue
        if quote == '"':
            if char == "\\" and index + 1 < len(command):
                current.extend(command[index:index + 2])
                index += 2
                continue
            if char == '"':
                current.append(char)
                quote = None
                index += 1
                continue
            if command.startswith("$(", index):
                end = _substitution_end(command, index)
                if end is None or not bash_is_readonly(command[index + 2:end]):
                    return None
                current.append("x")
                index = end + 1
                continue
            if char == "`":
                end = _backtick_end(command, index + 1)
                if end is None or not bash_is_readonly(command[index + 1:end]):
                    return None
                current.append("x")
                index = end + 1
                continue
            current.append(char)
            index += 1
            continue

        if char == "\\" and index + 1 < len(command):
            current.extend(command[index:index + 2])
            index += 2
            continue
        if char in "'\"":
            quote = char
            current.append(char)
            index += 1
            continue
        if command.startswith(("<(", ">("), index):
            return None
        harmless = HARMLESS_REDIRECT.match(command, index)
        if harmless:
            current.append(" ")
            index = harmless.end()
            continue
        if command.startswith("$(", index):
            end = _substitution_end(command, index)
            if end is None or not bash_is_readonly(command[index + 2:end]):
                return None
            current.append("x")
            index = end + 1
            continue
        if char == "`":
            end = _backtick_end(command, index + 1)
            if end is None or not bash_is_readonly(command[index + 1:end]):
                return None
            current.append("x")
            index = end + 1
            continue
        if char == ">":
            has_write = True
            current.append(char)
            index += 1
            continue
        if char in ";|&\n":
            finish()
            if char in "&|" and index + 1 < len(command) and command[index + 1] == char:
                index += 2
            else:
                index += 1
            continue
        current.append(char)
        index += 1

    if quote is not None:
        return None
    finish()
    return list(zip(segments, writes))


def bash_is_readonly(command):
    if any(not bash_is_readonly(inner) for inner in expansions(command)):
        return False
    command = _without_heredoc_bodies(command)
    segments = _shell_segments(command)
    if segments is None:
        return False
    for segment, has_write in segments:
        if has_write or re.search(r"\btee\b", segment):
            return False
        try:
            words = shlex.split(segment)
        except ValueError:
            return False
        if words and not segment_is_readonly(words):
            return False
    return True


STASH_BLOCK = (
    "git stash is blocked: the checkout is shared, and stashing moves other agents' "
    "uncommitted changes. Ask the user; they can run it themselves with '! git stash'."
)
REBASE_BLOCK = (
    "{what} is blocked: the work lands with 'bkf merge', which merges the target into the branch "
    "instead of rebasing it. Ask the user; they can still run it with '! {what}'."
)
UNPARSED_STASH = re.compile(r"\bgit\b[^;&|\n]*\bstash\b(?!\s+(list|show)\b)")
UNPARSED_REBASE = re.compile(
    r"\bgit\b[^;&|\n]*(\brebase\b(?!\s+--(abort|quit)\b)|\bpull\b.*(--rebase(?!=false\b)|\s-[qvfnr]*r[qvfnr]*\b))"
)
PULL_REBASE_SHORT = re.compile(r"-[qvfnr]*r[qvfnr]*")


def git_invocations(command):
    segments = _shell_segments(_without_heredoc_bodies(command))
    if segments is None:
        return None
    invocations = []
    for segment, _ in segments:
        try:
            words = shlex.split(segment)
        except ValueError:
            continue
        if not words or words[0].rsplit("/", 1)[-1] != "git":
            continue
        rest = words[1:]
        i = 0
        while i < len(rest) and rest[i].startswith("-"):
            i += 2 if rest[i] in ("-C", "-c") else 1
        invocations.append((rest[i] if i < len(rest) else "", rest[i + 1:]))
    return invocations


def _pull_rebases(args):
    for arg in args:
        if arg == "--rebase" or (arg.startswith("--rebase=") and arg != "--rebase=false"):
            return True
        if PULL_REBASE_SHORT.fullmatch(arg):
            return True
    return False


def git_guard_reason(command):
    reason = _own_git_reason(command)
    if reason is None:
        for inner in expansions(command):
            reason = git_guard_reason(inner)
            if reason is not None:
                break
    return reason


def _own_git_reason(command):
    invocations = git_invocations(command)
    if invocations is None:
        text = _without_heredoc_bodies(command)
        if UNPARSED_STASH.search(text):
            return STASH_BLOCK
        if UNPARSED_REBASE.search(text):
            return REBASE_BLOCK.format(what="git rebase")
        return None
    for sub, args in invocations:
        if sub == "stash" and args[:1] not in (["list"], ["show"]):
            return STASH_BLOCK
        if sub == "rebase" and args not in (["--abort"], ["--quit"]):
            return REBASE_BLOCK.format(what="git rebase")
        if sub == "pull" and _pull_rebases(args):
            return REBASE_BLOCK.format(what="git pull --rebase")
    return None


def is_antigravity(data):
    return isinstance(data, dict) and (
        "hookEventName" in data or "conversationId" in data or "toolCall" in data
    )


def _read_state(path):
    try:
        saved = json.loads(path.read_text())
        return saved if isinstance(saved, dict) else {}
    except (OSError, ValueError):
        return {}


def on_prompt(data):
    agy = is_antigravity(data)
    session_id = data.get("conversationId") if agy else data.get("session_id")
    path = state_file(session_id)
    if agy:
        raw_prompt = data.get("lastUserInput")
        prompt = raw_prompt if isinstance(raw_prompt, str) else ""
        raw_turn = data.get("initialNumSteps")
        turn = raw_turn if type(raw_turn) is int else None
        saved_turn = _read_state(path).get("turn")
        if turn is not None and type(saved_turn) is int and saved_turn == turn:
            print("{}")
            return
    else:
        prompt = data.get("prompt", "")
        turn = None

    match = PREFIX.match(prompt)
    if not match:
        if agy and turn is not None:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"mode": None, "turn": turn}))
        else:
            path.unlink(missing_ok=True)
        if agy:
            print("{}")
        return

    mode = match.group(1).lower()
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    state = {"mode": mode, "turn": turn} if agy else {"mode": mode}
    path.write_text(json.dumps(state))
    if agy:
        print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": INSTRUCTIONS[mode]}}]}))
    else:
        print(INSTRUCTIONS[mode])


def _deny_tool(agy, reason):
    if agy:
        print(json.dumps({"decision": "deny", "reason": reason}))
    else:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }}))


def on_tool(data):
    agy = is_antigravity(data)
    if agy:
        session_id = data.get("conversationId")
        tool_call = data.get("toolCall")
        if not isinstance(tool_call, dict):
            tool_call = {}
        raw_tool = tool_call.get("name")
        tool = raw_tool if isinstance(raw_tool, str) else ""
        args = tool_call.get("args")
        if not isinstance(args, dict):
            args = {}
        raw_cmd = args.get("CommandLine")
        command = raw_cmd if isinstance(raw_cmd, str) else ""
        is_shell = tool == "run_command"
    else:
        session_id = data.get("session_id")
        tool = data.get("tool_name", "")
        command = data.get("tool_input", {}).get("command", "")
        is_shell = tool == "Bash"

    reason = git_guard_reason(command) if is_shell else None
    if reason:
        _deny_tool(agy, reason)
        return

    mode = _read_state(state_file(session_id)).get("mode")
    if mode != "t":
        return

    blocked = tool in MUTATING_TOOLS or (is_shell and not bash_is_readonly(command))
    if blocked:
        _deny_tool(agy, (
            "Talk mode (t:) is active: this call was not shown to be read-only, so it is blocked. "
            "Read-only Bash still runs (ls, cat, rg, git log, psql with a single SELECT); "
            "split a mixed command or rewrite it as reads. The allowed commands are listed in "
            "bkf/tooling/agent_modes.py (READONLY_CMDS). Otherwise discuss, or ask the user to "
            "resend with 'w:' to implement."
        ))


def main():
    try:
        data = json.load(sys.stdin)
        agy = is_antigravity(data)
        event = data.get("hookEventName") if agy else data.get("hook_event_name")
        if event in ("UserPromptSubmit", "PreInvocation"):
            on_prompt(data)
        elif event == "PreToolUse":
            on_tool(data)
        elif agy:
            print("{}")
    except Exception as exc:
        detail = " ".join(str(exc).split()) or "no details"
        message = f"bkf hook modes failed: {type(exc).__name__}: {detail}"
        if len(message) > 300:
            message = message[:299] + "…"
        print(json.dumps({"systemMessage": message}, ensure_ascii=False))
        print(message, file=sys.stderr)


if __name__ == "__main__":
    main()
