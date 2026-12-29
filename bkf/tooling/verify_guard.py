from __future__ import annotations

import dataclasses
import functools
import os
import posixpath
import re
import shlex
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import check_broker
from agent_modes import expansions
from command_folders import NOT_LITERAL, calls_with_folders, without_redirections
from launch_guard import _deny, command_segments, program_inside_timeout, shell_strings, top_segments

if TYPE_CHECKING:
    from check_ladder import Where
    from check_plan import Declaration, Step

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
Script = tuple[str, str, list[str]]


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
    found = _manager_call(name, args)
    return None if found is None else found[0]


def _manager_call(name: str, args: list[str]) -> Command | None:
    if name not in MANAGER_VALUE_OPTIONS:
        return None
    rest = _manager_words(name, args)
    if rest[:1] in (["run"], ["run-script"]):
        rest = _after_options(rest[1:], MANAGER_VALUE_OPTIONS[name])
    elif rest[:1] in (["t"], ["tst"]):
        rest = ["test", *rest[1:]]
    elif rest and (rest[0] not in ("test", "start") if name == "npm" else rest[0] in MANAGER_COMMANDS):
        return None
    if not rest:
        return None
    script, *given = rest
    return script, given[1:] if given[:1] == ["--"] else given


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


def _run_directly(words: list[str], command: Command) -> Command | None:
    name, args = command
    position = len(words) - len(args) - 1
    path = words[position].lstrip("({") if position >= 0 else ""
    return (path, args) if "/" in path and os.path.basename(path) == name else None


def _script_of(commands: list[Command], where: Where, direct: Command | None = None) -> Script | None:
    for name, args in reversed(commands):
        script = _manager_call(name, args)
        if script:
            return "script", *script
        if (position := _file_position(name, args)) is not None:
            return ("node" if name == "node" else "file"), where.path(args[position]), args[position + 1:]
    return None if direct is None else ("file", where.path(direct[0]), direct[1])


def _same_script(given: Script | None, declared: Script | None) -> bool:
    if given is None or declared is None or given[:2] != declared[:2]:
        return False
    if given[0] == "node":
        return True
    fixed = []
    for word in without_redirections(declared[2]):
        if any(placeholder in word for placeholder in PLACEHOLDERS_WITHOUT_THEIR_CLOSING_BRACE):
            break
        fixed.append(word)
    return given[2][:len(fixed)] == fixed


def _every_call(script: str, folder: Path | None) -> Iterator[tuple[list[str], Path | None]]:
    calls = calls_with_folders(script, folder)
    for words, at in calls:
        yield words, at
        for code in shell_strings(words) if _commands_unless_passing(words) is not None else ():
            yield from _every_call(code, at)
    around = {at for words, at in calls if any("$(" in word or "`" in word for word in words)}
    for inner in expansions(script):
        yield from _every_call(inner, next(iter(around)) if len(around) == 1 else None)


def _last_call(script: str) -> tuple[list[Command], Command | None]:
    last: list[str] = []
    starts = True
    for words, separator in top_segments(script):
        if starts and words:
            last, starts = words, False
        starts = starts or separator in CHAIN_SEPARATORS
    commands = _commands_unless_passing(last)
    if not commands:
        return [], None
    codes = list(shell_strings(last))
    return _last_call(codes[-1]) if codes else (commands, _run_directly(last, commands[-1]))


@dataclasses.dataclass(frozen=True)
class Repository:
    root: str
    declaration: Declaration

    @functools.cached_property
    def runs(self) -> list[tuple[Step, list[Command], Script | None]]:
        from check_ladder import Where

        templates = {kind.name: kind.run for kind in self.declaration.tests.kinds}
        found = []
        for step in self.declaration.steps:
            commands, direct = _last_call(templates.get(step.kind, step.run))
            where = Where("", "" if step.dir == "." else step.dir)
            found.append((step, commands, _script_of(commands, where, direct if self.declaration.placed else None)))
        return found

    def where(self, folder: str) -> Where:
        from check_ladder import Where

        base = posixpath.relpath(os.path.realpath(folder), self.root)
        return Where(self.root, "" if base == "." or base.startswith("..") else base)


def _repository(folder: str) -> Repository | None:
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=folder, capture_output=True, text=True,
                         check=False, timeout=1)
    if top.returncode != 0:
        return None
    import check_plan

    root = top.stdout.rstrip("\n")
    try:
        declaration = check_plan.declared(Path(root))
    except check_plan.CheckError:
        return None
    return None if declaration is None else Repository(root, declaration)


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


def _owners(given: Command, same: list[tuple[Step, list[Command]]]) -> list[Step]:
    exact = [step for step, last in same if last[-1:] == [given]]
    if exact or not same:
        return exact
    words = [(step, set(last[-1][1])) for step, last in same]
    shared_by_all = set.intersection(*(held for _, held in words))
    holding = [step for step, held in words if held & set(given[1]) - shared_by_all]
    return holding or [step for step, _ in words]


def _suite_owners(script: Script | None, steps: tuple[Step, ...]) -> list[Step]:
    if script is None:
        return []
    kind, target, args = script
    given = [target, *args] if kind == "script" else [target]
    return [step for step in steps
            if any(not NOT_LITERAL.intersection(name) and given[:len(name.split())] == name.split()
                   for name in step.suites)]


def _started(words: list[str], commands: list[Command], repository: Repository,
             where: Where) -> tuple[Script | None, list[Step]]:
    declaration = repository.declaration
    scripts: list[Script | None] = []
    if not any(shell_strings(words)):
        direct = _run_directly(words, commands[-1]) if declaration.placed else None
        scripts = [_script_of(commands, each, direct) for each in (where, dataclasses.replace(where, folder=""))]
    same = [(step, last) for step, last, theirs in repository.runs
            if any(_same_script(script, theirs) for script in scripts)]
    script = scripts[0] if scripts else None
    named = _suite_owners(script, declaration.steps) if declaration.placed else []
    return script, _owners(commands[-1], same) or named


def owners_by_hand(argv: list[str], repository: Repository) -> list[Step]:
    for words, at in _every_call(shlex.join(argv), Path(repository.root)):
        commands = _commands_unless_passing(words)
        if commands:
            owners = _started(words, commands, repository, repository.where(str(at or repository.root)))[1]
            if owners:
                return owners
    return []


def _may_be_a_test(words: list[str], commands: list[Command]) -> bool:
    if any(_runs_tests(*each) for each in commands):
        return True
    return not any(shell_strings(words)) and (_run_directly(words, commands[-1]) is not None or any(
        _manager_script(*each) or _file_position(*each) is not None for each in commands))


def _in_unit() -> bool:
    import unit_gate

    return bool(os.environ.get(unit_gate.UNIT_SANDBOX_VARIABLE))


def _too_high(args: list[str], repository: Repository, folder: str) -> str | None:
    import check_ladder
    import check_plan
    import check_store

    root = Path(repository.root)
    return check_ladder.refusal(repository.declaration, args, check_store.last_results(root), repository.where(folder),
                                check_plan.touched_by_work(root), _in_unit())


def _by_hand(words: list[str], commands: list[Command], repository: Repository, folder: str) -> str | None:
    import check_ladder
    import check_plan

    declaration = repository.declaration
    where = repository.where(folder)
    name, args = commands[-1]
    if declaration.placed and name in SHELLS and args[:1] == ["-n"]:
        return None
    runs_tests = any(_runs_tests(*each) for each in commands)
    script, owners = _started(words, commands, repository, where)
    is_a_test = (declaration.placed and script is not None and script[0] != "script"
                 and check_ladder.part_of(declaration, script[1], check_ladder.Where(repository.root)) is not None)
    if not (owners or runs_tests or is_a_test):
        return None
    if declaration.placed:
        given = args if script is None or script[0] == "script" else [
            f"{repository.root}/{script[1]}", *script[2]]
        touched = check_plan.touched_by_work(Path(repository.root))
        return check_ladder.by_hand(declaration, owners, given, where, touched, _in_unit())
    belongs = f" This command belongs to {', '.join(f'step `{step.name}`' for step in owners)}." if owners else ""
    return f"{_tests_reason(declaration.tests)}{belongs}"


def _refused_call(command: str, session: object) -> str | None:
    if not isinstance(session, str):
        return None
    repository = functools.cache(_repository)
    for words, at in _every_call(command, Path(session)):
        folder = session if at is None else str(at)
        found = _unwrapped(words)
        if found is not None and found[0] == "bkf":
            from check_ladder import JUDGED

            here = repository(folder) if JUDGED.intersection(found[1][:1]) else None
            reason = None if here is None else _too_high(without_redirections(found[1]), here, folder)
            if reason:
                return reason
            continue
        commands = _commands_unless_passing(words)
        here = repository(folder) if commands and _may_be_a_test(words, commands) else None
        reason = None if here is None else _by_hand(words, commands, here, folder)
        if reason:
            return reason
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
    reason = _refused_call(command, data.get("cwd"))
    return _deny(reason, False) if reason else None
