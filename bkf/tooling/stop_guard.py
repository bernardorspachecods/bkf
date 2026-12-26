from __future__ import annotations

import os
import re
from collections.abc import Iterator
from typing import TYPE_CHECKING

from launch_guard import SHELL_CODE_FLAG, SHELLS, _deny, agy_tool_call, is_agy, program_inside_timeout
from verify_guard import XARGS_VALUE_OPTIONS, _after_options

if TYPE_CHECKING:
    from tree_sitter import Node

ENDS_PROCESSES = re.compile(r"(?<![\w.-])(?:p?kill|killall)(?![\w-])")
BY_PARENT = re.compile(r"-[A-Za-z]*P(?:[\d$].*)?|--parent(?:=.*)?", re.DOTALL)
MATCH_VALUE_OPTIONS = {"-F", "-G", "-U", "-d", "-g", "-s", "-t", "-u", "--signal"}
SUDO_VALUE_OPTIONS = {"-u", "-g", "-h", "-p", "-C", "-T"}
SSH_VALUE_OPTIONS = {f"-{letter}" for letter in "BbcDEeFIiJLlmOopQRSWw"}
PS_FILTERS = {"grep", "egrep", "fgrep", "awk", "gawk", "rg"}
READS = {"read", "mapfile", "readarray"}
EXPANSIONS = {"simple_expansion", "expansion"}
INPUTS = {"herestring_redirect", "heredoc_redirect"}
REDIRECTS = {"file_redirect", *INPUTS}
TRANSPARENT = {"declaration_command", "variable_assignments", "redirected_statement"}
ESCAPED_IN_QUOTES = re.compile(r"\\([\"$`\\])")
ESCAPED = re.compile(r"\\(.)", re.DOTALL)
REASON = (
    "This ends every process that matches, the user's other sessions included: they run the same commands on this "
    "machine. Stop a background command of yours with TaskStop and its task id. For another process, or in a "
    "session without TaskStop, list the matches first (`pgrep -fl TEXT`, or `lsof -nP -iTCP:PORT -sTCP:LISTEN`), "
    "keep the ones you started (`lsof -a -p PID -d cwd -Fn` shows a process's folder), and end those by number, "
    "`kill PID`, in a call of its own. The children of a process of yours: `pkill -P PID`."
)
UNIT_REASON = (
    "Your sandbox neither lists nor ends processes outside it. Stop a background command of yours with TaskStop "
    "and its task id."
)


def _nodes(root: Node) -> Iterator[Node]:
    pending = [root]
    while pending:
        node = pending.pop()
        yield node
        pending.extend(reversed(node.children))


def _text(node: Node) -> str:
    return node.text.decode("utf-8", "replace")


def _word(node: Node) -> str:
    text = _text(node)
    if node.type == "raw_string":
        return text[1:-1]
    if node.type == "string":
        return ESCAPED_IN_QUOTES.sub(r"\1", text[1:-1])
    if node.type in ("concatenation", "command_name"):
        return "".join(map(_word, node.children))
    return ESCAPED.sub(r"\1", text) if node.type == "word" else text


def _program(words: list[str]) -> tuple[str, list[str]]:
    found = program_inside_timeout(words)
    while found is not None and found[0] == "sudo":
        found = program_inside_timeout(_after_options(found[1], SUDO_VALUE_OPTIONS))
    if found is None or "command" in words and {"-v", "-V"} & set(words):
        return "", []
    return found


def _shell_code(words: list[str]) -> str | None:
    for position, word in enumerate(words[:-1]):
        before = words[:position]
        if SHELL_CODE_FLAG.fullmatch(word) and SHELLS & set(map(os.path.basename, before)) and not _program(before)[0]:
            return words[position + 1]
    name, args = _program(words)
    if name == "eval":
        return " ".join(args)
    if name == "ssh":
        return " ".join(_after_options(_after_options(args, SSH_VALUE_OPTIONS)[1:], SSH_VALUE_OPTIONS))
    return None


def _by_parent(args: list[str]) -> bool:
    while args and args[0].startswith("-"):
        if BY_PARENT.fullmatch(args[0]):
            return True
        args = args[2:] if args[0] in MATCH_VALUE_OPTIONS else args[1:]
    return False


def _variable(node: Node) -> str:
    return next((_text(inner) for inner in _nodes(node) if inner.type == "variable_name"), "")


class _Script:
    def __init__(self, text: str, searched: frozenset[str] = frozenset()) -> None:
        import tree_sitter
        import tree_sitter_bash

        parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_bash.language()))
        self.root = parser.parse(text.encode("utf-8", "replace")).root_node
        self.searched_outside = searched
        self.filled: list[tuple[str, bool, Node]] = []

    def ends_what_a_search_finds(self) -> bool:
        for node in _nodes(self.root):
            self._note_variables(node)
            if node.type == "command" and self._refused(node, self._words(node)):
                return True
        return False

    def _words(self, command: Node) -> list[str]:
        return [_word(node) for node in command.named_children if node.type not in {"variable_assignment", *REDIRECTS}]

    def _refused(self, node: Node, words: list[str], from_input: bool = False) -> bool:
        code = _shell_code(words)
        if code is not None:
            searched = {name for name, _, _ in self.filled} | self.searched_outside
            return _Script(code, frozenset(name for name in searched if self._searched(name, node))).ends_what_a_search_finds()
        name, args = _program(words)
        if name == "xargs":
            return self._refused(node, _after_options(args, XARGS_VALUE_OPTIONS), True)
        if name == "pkill":
            return not _by_parent(args)
        if name == "killall":
            return True
        if name != "kill" or args[:1] == ["-0"] or args[:2] in (["-s", "0"], ["-n", "0"]):
            return False
        return self._finds(node) or from_input and self._input_finds(node)

    def _note_variables(self, node: Node) -> None:
        if node.type == "variable_assignment":
            name = _variable(node)
            appends = any(child.type == "+=" for child in node.children)
            self._fill([name], self._finds(node) or appends and self._searched(name, node), node.parent)
        elif node.type == "for_statement":
            values = node.children_by_field_name("value")
            self._fill([_variable(node)], any(map(self._finds, values)), node)
        elif node.type == "command":
            name, args = _program(self._words(node))
            if name in READS:
                self._fill([word for word in args if not word.startswith("-")], self._input_finds(node), node.parent)

    def _fill(self, names: list[str], searched: bool, block: Node) -> None:
        while block.type in TRANSPARENT and block.parent is not None:
            block = block.parent
        self.filled.extend((name, searched, block) for name in names)

    def _searched(self, name: str, at: Node) -> bool:
        for filled, searched, block in reversed(self.filled):
            if filled == name:
                if searched:
                    return True
                if block.start_byte <= at.start_byte and at.end_byte <= block.end_byte:
                    return False
        return name in self.searched_outside

    def _finds(self, node: Node) -> bool:
        return any(
            inner.type == "command" and self._is_search(inner)
            or inner.type in EXPANSIONS and self._searched(_variable(inner), inner)
            for inner in _nodes(node)
        )

    def _input_finds(self, node: Node) -> bool:
        while (parent := node.parent) is not None:
            if parent.type == "pipeline" and (before := [child for child in parent.named_children if child.end_byte <= node.start_byte]):
                return any(map(self._finds, before))
            if parent.type == "redirected_statement" or parent.type == "command":
                inputs = [child for child in parent.named_children if child.type in INPUTS
                          or child.type == "file_redirect" and any(part.type == "<" for part in child.children)]
                if inputs:
                    return any(map(self._finds, inputs))
            node = parent
        return False

    def _is_search(self, command: Node) -> bool:
        words = self._words(command)
        code = _shell_code(words)
        if code is not None:
            inner = _Script(code)
            return inner._finds(inner.root)
        name, args = _program(words)
        return name == "lsof" or name == "pgrep" and not _by_parent(args) or name == "ps" and self._filtered(command)

    def _filtered(self, node: Node) -> bool:
        while (parent := node.parent) is not None:
            if parent.type == "pipeline":
                for stage in parent.named_children:
                    if stage.start_byte >= node.end_byte and any(
                        inner.type == "command" and _program(self._words(inner))[0] in PS_FILTERS for inner in _nodes(stage)
                    ):
                        return True
            node = parent
        return False


def check(data: dict) -> dict | None:
    agy = is_agy(data)
    if agy:
        call = agy_tool_call(data)
        command = call[1].get("CommandLine") if call is not None and call[0] == "run_command" else None
    else:
        tool_input = data.get("tool_input") if data.get("tool_name") == "Bash" else None
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not ENDS_PROCESSES.search(command):
        return None
    if not _Script(command).ends_what_a_search_finds():
        return None
    import unit_gate

    return _deny(UNIT_REASON if os.environ.get(unit_gate.UNIT_SANDBOX_VARIABLE) else REASON, agy)
