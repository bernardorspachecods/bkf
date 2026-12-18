from __future__ import annotations

import os
import re
from collections.abc import Iterator

from launch_guard import _deny, command_segments, program, shell_strings

SLEEP_LIMIT = 30
UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}
DURATION = re.compile(r"(\d+(?:\.\d*)?|\.\d+|inf(?:inity)?)([smhd]?)")
TIMEOUTS = {"timeout", "gtimeout"}
TIMEOUT_VALUE_OPTIONS = {"-k", "--kill-after", "-s", "--signal"}
LOAD = re.compile(r"(?<![\w.$-])uptime(?![\w.=/-])|\bvm\.loadavg\b|/proc/loadavg\b")
LOOP_NODES = {"while_statement", "for_statement", "c_style_for_statement"}
WAIT_REASON = (
    "Do not wait by polling (a sleep over 30 seconds, or a loop that reads the load average): run the command "
    "you wait for with `run_in_background: true` and end your turn; you are woken when it exits."
)


def _scripts(command: str) -> Iterator[str]:
    yield command
    for words, _ in command_segments(command):
        for code in shell_strings(words):
            yield from _scripts(code)


def _unwrapped(words: list[str]) -> tuple[str, list[str]] | None:
    found = program(words)
    if found is None or found[0] not in TIMEOUTS:
        return found
    rest = found[1]
    while rest and rest[0].startswith("-"):
        rest = rest[2:] if rest[0] in TIMEOUT_VALUE_OPTIONS else rest[1:]
    return _unwrapped(rest[1:])


def _sleeps_too_long(words: list[str]) -> bool:
    found = _unwrapped(words)
    if found is None or found[0] != "sleep":
        return False
    total = 0.0
    for word in found[1]:
        duration = DURATION.fullmatch(word)
        if duration is None:
            break
        total += float(duration[1]) * UNITS[duration[2]]
    return total > SLEEP_LIMIT


def _loop_reads_load(script: str) -> bool:
    if not LOAD.search(script):
        return False
    import tree_sitter
    import tree_sitter_bash

    parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_bash.language()))
    pending = [parser.parse(script.encode("utf-8", "replace")).root_node]
    while pending:
        node = pending.pop()
        if node.type in LOOP_NODES and LOAD.search(os.fsdecode(node.text)):
            return True
        pending.extend(node.children)
    return False


def check(data: dict) -> dict | None:
    if data.get("tool_name") != "Bash":
        return None
    tool_input = data.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        return None
    for script in _scripts(command):
        if _loop_reads_load(script) or any(_sleeps_too_long(words) for words, _ in command_segments(script)):
            return _deny(WAIT_REASON, False)
    return None
