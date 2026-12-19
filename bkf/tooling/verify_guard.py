from __future__ import annotations

import os
import posixpath
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

from agent_modes import expansions
from launch_guard import _deny, command_segments, program_inside_timeout, shell_strings, top_segments

SLEEP_LIMIT = 30
UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}
DURATION = re.compile(r"(\d+(?:\.\d*)?|\.\d+|inf(?:inity)?)([smhd]?)")
MANAGER_VALUE_OPTIONS = {
    "pnpm": {"--filter", "-F", "--dir", "-C", "--reporter", "--loglevel", "--workspace-concurrency"},
    "npm": {"--prefix", "-C", "--workspace", "-w", "--loglevel"},
    "yarn": {"--cwd"},
}
EXEC_COMMANDS = {"pnpm": {"exec", "dlx"}, "npm": {"exec", "x"}, "yarn": {"exec", "dlx"}}
EXEC_VALUE_OPTIONS = {"-p", "--package"}
XARGS_VALUE_OPTIONS = {"-n", "-I", "-i", "-L", "-l", "-P", "-s", "-E", "-e", "-d", "-a", "-J", "-R", "-S"}
FIND_EXEC = {"-exec", "-execdir", "-ok", "-okdir"}
FIND_EXEC_ENDS = {";", "+"}
MANAGER_COMMANDS = {"install", "i", "add", "remove", "rm", "update", "up", "ci"}
MANAGER_BINARIES = {"vitest", "playwright"}
NODE_VALUE_OPTIONS = {
    "-r", "--require", "--import", "--loader", "--experimental-loader", "--env-file", "--env-file-if-exists",
    "-C", "--conditions", "--input-type", "--test-reporter", "--test-reporter-destination", "--test-name-pattern",
    "--test-concurrency", "--test-shard", "--test-timeout",
}
NODE_CODE_OPTIONS = {"-e", "--eval", "-p", "--print"}
NODE_WRAPS = {"node", "pnpm", "npm", "yarn", "npx", "timeout", "gtimeout"}
PASSING_PROGRAMS = {"bkf", "homelab"}
INFORMATION_FLAGS = {"-h", "--help", "--version"}
TEST_PROGRAMS = {"vitest", "pytest", "py.test"}
TEST_SUBCOMMAND_PROGRAMS = {"playwright", "flutter", "dart", "deno", "swift"}
SUBCOMMAND_VALUE_OPTIONS = {"-c", "--config", "-d", "--device-id", "--package-path"}
PYTHON = re.compile(r"python[\d.]*")
PYTHON_MODULE_OPTION = re.compile(r"-[bBdEiIOPqRsSuvx]*m(.*)")
XCODE_TEST_ACTIONS = {"test", "test-without-building"}
XCODE_NAME_OPTIONS = {"-scheme", "-target", "-project", "-workspace", "-configuration"}
CHAIN_SEPARATORS = {"&&", ";", "\n"}
LOAD = re.compile(r"(?<![\w.$-])uptime(?![\w.=/-])|\bvm\.loadavg\b|/proc/loadavg\b")
LOOP_NODES = {"while_statement", "for_statement", "c_style_for_statement"}
WAIT_REASON = (
    "Do not wait by polling (a sleep over 30 seconds, or a loop that reads the load average): run the command "
    "you wait for with `run_in_background: true` and end your turn; you are woken when it exits."
)
TESTS_REASON = (
    "This repository runs its tests through bkf, not by hand: `bkf test FILE...` for test files, "
    "`bkf check --fast` or `bkf check STEP` for suites."
)

Command = tuple[str, list[str]]


def _scripts(command: str) -> Iterator[str]:
    yield command
    for words, _ in command_segments(command):
        for code in shell_strings(words):
            yield from _scripts(code)


def _after_options(words: list[str], valued: set[str]) -> list[str]:
    while words and words[0].startswith("-"):
        if words[0] == "--":
            return words[1:]
        words = words[2:] if words[0] in valued else words[1:]
    return words


def _manager_words(name: str, args: list[str]) -> list[str]:
    rest = _after_options(args, MANAGER_VALUE_OPTIONS[name])
    if name == "yarn" and rest[:1] == ["workspace"]:
        rest = _after_options(rest[2:], MANAGER_VALUE_OPTIONS[name])
    return rest


def _find_executes(args: list[str]) -> list[list[str]]:
    commands, current = [], None
    for word in args:
        if current is None:
            current = [] if word in FIND_EXEC else None
        elif word in FIND_EXEC_ENDS:
            commands.append(current)
            current = None
        else:
            current.append(word)
    return commands + ([current] if current else [])


def _unwrapped(words: list[str]) -> Command | None:
    if any(first == "command" and second in ("-v", "-V") for first, second in zip(words, words[1:])):
        return None
    codes = set(shell_strings(words))
    found = program_inside_timeout([word for word in words if word not in codes])
    if found is None:
        return None
    name, args = found
    if name in ("npx", "bunx"):
        return _unwrapped(_after_options(args, EXEC_VALUE_OPTIONS))
    if name == "xargs":
        rest = _after_options(args, XARGS_VALUE_OPTIONS)
        return _unwrapped(rest) if rest else found
    if name == "find" or name.startswith("-"):
        executed = [command for command in map(_unwrapped, _find_executes([name, *args])) if command is not None]
        return next((command for command in executed if _runs_tests(*command)), next(iter(executed), found))
    if name in MANAGER_VALUE_OPTIONS:
        rest = _manager_words(name, args)
        if rest and rest[0] in EXEC_COMMANDS[name]:
            return _unwrapped(_after_options(rest[1:], EXEC_VALUE_OPTIONS))
        if rest and name != "npm" and rest[0] in MANAGER_BINARIES:
            return _unwrapped(rest)
    return found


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


def _manager_script(name: str, args: list[str]) -> str | None:
    if name not in MANAGER_VALUE_OPTIONS:
        return None
    rest = _manager_words(name, args)
    if rest[:1] in (["run"], ["run-script"]):
        rest = _after_options(rest[1:], MANAGER_VALUE_OPTIONS[name])
        return rest[0] if rest else None
    if not rest:
        return None
    if rest[0] in ("t", "tst"):
        return "test"
    if name == "npm":
        return rest[0] if rest[0] in ("test", "start") else None
    return None if rest[0] in MANAGER_COMMANDS else rest[0]


def _node_file(args: list[str]) -> int:
    position = 0
    while position < len(args) and args[position].startswith("-"):
        if args[position] in NODE_CODE_OPTIONS:
            return len(args)
        position += 2 if args[position] in NODE_VALUE_OPTIONS else 1
    return position


def _python_module(args: list[str]) -> str | None:
    position = 0
    while position < len(args) and args[position].startswith("-") and args[position] != "-c":
        module = PYTHON_MODULE_OPTION.fullmatch(args[position])
        if module:
            return module[1] or next(iter(args[position + 1:]), None)
        position += 2 if args[position] in ("-W", "-X") else 1
    return None


def _runs_tests(name: str, args: list[str]) -> bool:
    if INFORMATION_FLAGS.intersection(args):
        return False
    if name in TEST_PROGRAMS:
        return True
    if name == "node":
        return "--test" in args[:_node_file(args)]
    if name in MANAGER_VALUE_OPTIONS:
        script = _manager_script(name, args) or ""
        return script == "test" or script.startswith("test:")
    if PYTHON.fullmatch(name):
        return _python_module(args) in ("unittest", "pytest")
    if name == "xcodebuild":
        return any(word in XCODE_TEST_ACTIONS and before not in XCODE_NAME_OPTIONS
                   for before, word in zip(["", *args], args))
    return name in TEST_SUBCOMMAND_PROGRAMS and _after_options(args, SUBCOMMAND_VALUE_OPTIONS)[:1] == ["test"]


def _commands_unless_passing(words: list[str]) -> list[Command] | None:
    found = _unwrapped(words)
    if found is None:
        return []
    name, args = found
    if name in PASSING_PROGRAMS:
        return None
    if name == "node":
        for position in range(_node_file(args) + 1, len(args)):
            if os.path.basename(args[position]) in NODE_WRAPS:
                return [found, *(_commands_unless_passing(args[position:]) or [])]
    return [found]


def _script_of(commands: list[Command], root: str = "") -> tuple[str, str] | None:
    for name, args in reversed(commands):
        script = _manager_script(name, args)
        if script:
            return "script", script
        if name == "node" and (position := _node_file(args)) < len(args):
            return "node", posixpath.normpath(args[position]).removeprefix(f"{root}/")
    return None


def _every_command(script: str) -> Iterator[tuple[list[Command], bool]]:
    for words, _ in top_segments(script):
        commands = _commands_unless_passing(words)
        if commands is None:
            continue
        codes = list(shell_strings(words))
        if commands:
            wraps_shell_code = bool(codes)
            yield commands, wraps_shell_code
        for code in codes:
            yield from _every_command(code)
    for inner in expansions(script):
        yield from _every_command(inner)


def _last_commands(script: str) -> list[Command]:
    last: list[str] = []
    starts = True
    for words, separator in top_segments(script):
        if starts and words:
            last, starts = words, False
        starts = starts or separator in CHAIN_SEPARATORS
    commands = _commands_unless_passing(last)
    if commands is None:
        return []
    codes = list(shell_strings(last))
    return _last_commands(codes[-1]) if codes else commands


def _version_2(cwd: object) -> tuple | None:
    if not isinstance(cwd, str):
        return None
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True, text=True,
                         check=False, timeout=1)
    if top.returncode != 0:
        return None
    import check_plan

    root = top.stdout.rstrip("\n")
    try:
        declaration = check_plan.declared(Path(root))
    except check_plan.CheckError:
        return None
    return (root, declaration) if declaration is not None and declaration.version == 2 else None


def _tests_by_hand(command: str, cwd: object) -> str | None:
    suspects = [
        (commands, wraps) for commands, wraps in _every_command(command)
        if any(_runs_tests(*each) for each in commands) or not wraps and _script_of(commands)
    ]
    found = _version_2(cwd) if suspects else None
    if found is None:
        return None
    root, declaration = found
    runs = [(f"step `{step.name}`", step.run) for step in declaration.steps]
    runs += [(f"test kind `{kind.name}`", kind.run) for kind in declaration.tests.kinds]
    declared = [(label, _last_commands(run)) for label, run in runs]
    for commands, wraps in suspects:
        script = None if wraps else _script_of(commands, root)
        same = [(label, last) for label, last in declared if script and _script_of(last) == script]
        if same or any(_runs_tests(*each) for each in commands):
            labels = [label for label, last in same if last[-1] == commands[-1]] or [label for label, _ in same]
            return f"{TESTS_REASON} This command belongs to {', '.join(labels)}." if labels else TESTS_REASON
    return None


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
    reason = _tests_by_hand(command, data.get("cwd"))
    return _deny(reason, False) if reason else None
