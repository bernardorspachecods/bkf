from __future__ import annotations

import os
import posixpath
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

import check_broker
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
PASSING_PROGRAMS = {"bkf"}
INFORMATION_FLAGS = {"-h", "--help", "--version"}
TEST_PROGRAMS = {"vitest", "pytest", "py.test"}
TEST_SUBCOMMAND_PROGRAMS = {"playwright", "flutter", "dart", "deno", "swift"}
SUBCOMMAND_VALUE_OPTIONS = {"-c", "--config", "-d", "--device-id", "--package-path"}
PYTHON = re.compile(r"python[\d.]*")
PYTHON_MODULE_OPTION = re.compile(r"-[bBdEiIOPqRsSuvx]*m(.*)")
PYTHON_VALUE_OPTIONS = {"-W", "-X"}
SHELLS = {"bash", "sh", "zsh", "dash"}
SHELL_VALUE_OPTIONS = {"-o", "-O", "+o", "+O"}
PLACEHOLDERS_WITHOUT_THEIR_CLOSING_BRACE = ("{files", "{cases")
XCODE_TEST_ACTIONS = {"test", "test-without-building"}
XCODE_NAME_OPTIONS = {"-scheme", "-target", "-project", "-workspace", "-configuration"}
CHAIN_SEPARATORS = {"&&", ";", "\n"}
LOAD = re.compile(r"(?<![\w.$-])uptime(?![\w.=/-])|\bvm\.loadavg\b|/proc/loadavg\b")
LOOP_NODES = {"while_statement", "for_statement", "c_style_for_statement"}
WAIT_REASON = (
    "Do not wait by polling (a sleep over 30 seconds, or a loop that reads the load average): run the command "
    "you wait for with `run_in_background: true` and end your turn; you are woken when it exits."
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
    if args is not None and (shell := _shell_running(words, name, args)) is not None:
        return shell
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


def _shell_running(words: list[str], name: str, args: list[str]) -> Command | None:
    position = len(words) - len(args) - 1
    if position < 1 or os.path.basename(words[position]) != name:
        return None
    before = position - 1
    while before >= 0 and words[before].startswith(("-", "+")):
        before -= 1
    shell = os.path.basename(words[before]) if before >= 0 else ""
    return (shell, words[before + 1:]) if shell in SHELLS else None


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
    if name in PASSING_PROGRAMS or name == check_broker.program_name(os.environ):
        return None
    if name == "node":
        for position in range(_node_file(args) + 1, len(args)):
            if os.path.basename(args[position]) in NODE_WRAPS:
                return [found, *(_commands_unless_passing(args[position:]) or [])]
    return [found]


def _file_position(name: str, args: list[str]) -> int | None:
    if name == "node":
        position = _node_file(args)
    elif PYTHON.fullmatch(name) or name in SHELLS:
        valued = PYTHON_VALUE_OPTIONS if name not in SHELLS else SHELL_VALUE_OPTIONS
        position = 0
        while position < len(args) and args[position].startswith(("-", "+")) and args[position] != "--":
            option = args[position]
            if name in SHELLS and not option.startswith("--") and "c" in option[1:]:
                return None
            if name not in SHELLS and (option == "-c" or PYTHON_MODULE_OPTION.fullmatch(option)):
                return None
            position += 2 if option in valued else 1
        position += position < len(args) and args[position] == "--"
    else:
        return None
    return position if position < len(args) else None


def _script_of(commands: list[Command], root: str = "", base: str = "") -> tuple[str, str, list[str]] | None:
    for name, args in reversed(commands):
        script = _manager_script(name, args)
        if script:
            return "script", script, []
        if (position := _file_position(name, args)) is not None:
            path = args[position]
            if posixpath.isabs(path):
                path = path.removeprefix(f"{root}/") if root else path
            else:
                path = posixpath.normpath(posixpath.join(base, path))
            return ("node" if name == "node" else "file"), path, args[position + 1:]
    return None


def _same_script(given: tuple[str, str, list[str]] | None, declared: tuple[str, str, list[str]] | None) -> bool:
    if given is None or declared is None or given[:2] != declared[:2]:
        return False
    if given[0] != "file":
        return True
    fixed = []
    for word in declared[2]:
        if any(placeholder in word for placeholder in PLACEHOLDERS_WITHOUT_THEIR_CLOSING_BRACE):
            break
        fixed.append(word)
    return given[2][:len(fixed)] == fixed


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
    return None if declaration is None else (root, declaration)


def _tests_reason(tests) -> str:
    import check_plan
    import unit_gate

    in_unit = os.environ.get(unit_gate.UNIT_SANDBOX_VARIABLE)
    prefix, whole = (".plan-porteiro/ponte ", "gate") if in_unit else ("", unit_gate.DECLARED_CHECK_GATE)
    forms = ", ".join(f"`{prefix}{form}`" for form in check_plan.case_forms(tests))
    return (
        f"This repository runs its tests through bkf, not by hand: `{prefix}bkf test FILE...` for test files, "
        f"`{prefix}{whole}` or `{prefix}bkf check STEP...` for suites."
    ) + (f" Named cases of a suite: {forms}." if forms else "")


def _owners(given: Command, same: list[tuple[str, list[Command]]]) -> list[str]:
    exact = [label for label, last in same if last[-1] == given]
    if exact or not same:
        return exact
    words = {label: set(last[-1][1]) for label, last in same}
    shared_by_all = set.intersection(*words.values())
    holding = [label for label, held in words.items() if held & set(given[1]) - shared_by_all]
    return holding or list(words)


def _tests_by_hand(command: str, cwd: object) -> str | None:
    suspects = [
        (commands, wraps) for commands, wraps in _every_command(command)
        if any(_runs_tests(*each) for each in commands) or not wraps and _script_of(commands)
    ]
    found = _version_2(cwd) if suspects else None
    if found is None:
        return None
    root, declaration = found
    templates = {kind.name: kind.run for kind in declaration.tests.kinds}
    runs = [(f"step `{step.name}`", templates.get(step.kind, step.run), "" if step.dir == "." else step.dir)
            for step in declaration.steps]
    declared = [(label, _last_commands(run), _script_of(_last_commands(run), base=folder))
                for label, run, folder in runs]
    base = posixpath.relpath(os.path.realpath(cwd), root) if isinstance(cwd, str) else "."
    base = "" if base == "." or base.startswith("..") else base
    for commands, wraps in suspects:
        scripts = [] if wraps else [_script_of(commands, root, base), _script_of(commands, root)]
        same = [(label, last) for label, last, theirs in declared
                if any(_same_script(script, theirs) for script in scripts)]
        if same or any(_runs_tests(*each) for each in commands):
            labels = _owners(commands[-1], same)
            belongs = f" This command belongs to {', '.join(labels)}." if labels else ""
            return f"{_tests_reason(declaration.tests)}{belongs}"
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
