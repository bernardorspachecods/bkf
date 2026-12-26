from __future__ import annotations

import glob
import os
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from functools import lru_cache
from pathlib import Path

from bkf_common import find_bundle_root, is_notes_file
from credential_stores import SERVICES
from file_sweeps import (GREPS, Arguments, Word, filter_names, is_recursive, lists_names, opens, parse, parse_find,
                         shows_only_names)
from launch_guard import _ask, _deny, agy_tool_call, is_agy, program_inside_timeout, shell_strings

STORES = tuple(store for service in SERVICES for store in service.stores)
SSH_PUBLIC = ("*.pub", "config", "known_hosts*")
SHARED_FOLDERS = {"Library", "Application Support", "Preferences", ".local", "share", ".config", "config"}
NAMES = sorted({part for store in STORES for part in store.rstrip("/").split("/")
                if part not in SHARED_FOLDERS and len(part) > 3})
MAY_NAME_PRIVATE = re.compile("|".join([
    *map(re.escape, NAMES), "notes", r"\.kdbx", "-password", "keychain",
    r"/\*(?![\w.-])", r"(?<!\S)\*", r"[*?][\w.-]*\.(?:md|yml)\b",
    r"\b(?:find|xargs|rg|grep)\b", r"\bls\b[^;&\n]*\|", r"\$\(ls\b",
]))

READERS = {"cat", "head", "tail", "less", "more", "bat", "nl", "sed", "awk", "grep", "egrep", "fgrep", "rg", "cut",
           "jq", "yq", "strings", "base64", "xxd", "od", "cp", "diff"}
SCRIPT_FIRST = {*GREPS, "rg", "sed", "awk", "jq", "yq"}
SCRIPT_OPTIONS = {"-e", "-f", "--regexp", "--expression", "--file", "--from-file"}
FILE_OPTIONS = {"-f", "--file", "--from-file", "--slurpfile", "--rawfile"}
SECURITY_PASSWORDS = {"find-generic-password": "acCDGjls", "find-internet-password": "acCdDjlpPrst"}

VARIABLE = re.compile(r"\$(?:(\w+)|\{(\w+)\})")
UNKNOWN = "$"

SIGN_IN = "To know whether a CLI is signed in, run its own status command (`gh auth status`, `railway whoami`)"


@dataclass(frozen=True)
class Reason:
    text: str
    path: Path | None = None
    named: bool = True

    def message(self) -> str:
        if self.named or self.path is None:
            return self.text
        name = "notes*.md" if self.path.name.startswith("notes") else self.path.name
        return (f"{self.text} The call does not name it, so search a narrower folder or leave it out: "
                f"`--exclude='{name}'` for grep, `-g '!{name}'` after the other globs for rg, `! -name '{name}'` for find, "
                "`type` in place of `glob` for the Grep tool.")


@dataclass
class Shell:
    cwd: Path | None
    variables: dict[str, str] = field(default_factory=lambda: {"HOME": os.path.expanduser("~")})
    piped: bool = False
    names: list[str] = field(default_factory=list)

    def fork(self, **changes) -> Shell:
        return replace(self, **{"variables": dict(self.variables), **changes})


def private_reason(path: Path) -> str | None:
    for candidate in dict.fromkeys((path, path.resolve())):
        if candidate.suffix == ".kdbx" or _in_store(candidate):
            return f"{candidate} is a credential store, and this call would show you its content. {SIGN_IN}, or ask the user."
        root = find_bundle_root(candidate.parent) if candidate.name.startswith("notes") else None
        if root is not None and is_notes_file(root, candidate):
            return (f"{candidate} is the user's private notes file, and this call would show you its content. "
                    "Ask the user for what you need from it.")
    return None


def _in_store(path: Path) -> bool:
    for home in dict.fromkeys((Path.home(), Path.home().resolve())):
        if not path.is_relative_to(home):
            continue
        relative = path.relative_to(home).as_posix()
        for store in STORES:
            name = store.rstrip("/")
            if relative == name or store.endswith("/") and relative.startswith(store):
                return not (name == ".ssh" and relative != name and any(fnmatchcase(path.name, p) for p in SSH_PUBLIC))
    return False


def _reaches_store_unnamed(cwd: Path) -> bool:
    names = set(NAMES)
    paths = [home / store for home in dict.fromkeys((Path.home(), Path.home().resolve())) for store in STORES]
    return any(path.is_relative_to(cwd) and names.isdisjoint(path.relative_to(cwd).parts) for path in paths)


@lru_cache(maxsize=None)
def _private_files_under(directory: Path) -> tuple[Path, ...]:
    found = [directory / name for pattern in ("notes*.md", "*.kdbx")
             for name in (*glob.glob(pattern, root_dir=directory), *glob.glob(f"*/{pattern}", root_dir=directory))]
    for home in dict.fromkeys((Path.home(), Path.home().resolve())):
        for store in STORES if home.is_relative_to(directory) or directory.is_relative_to(home) else ():
            path = home / store
            if path.is_relative_to(directory):
                found += [path] if path.is_file() else [item for item in path.rglob("*") if item.is_file()]
    return tuple(path for path in dict.fromkeys(found) if private_reason(path))


def _path(cwd: Path | None, name: str) -> Path | None:
    if cwd is None and not os.path.isabs(name):
        return None
    return Path(os.path.normpath(os.path.join(cwd or "/", name)))


def _names(word: Word, cwd: Path | None) -> list[str]:
    if word.pattern is None or not word.text:
        return []
    names = [word.text]
    if word.globs and (cwd is not None or os.path.isabs(word.pattern)):
        names += glob.glob(word.pattern, root_dir=cwd)
    return names


def _private(names: list[str], cwd: Path | None) -> Iterator[tuple[str, Reason]]:
    for name in names:
        path = _path(cwd, name)
        if path is not None and (text := private_reason(path)):
            yield name, Reason(text, path)


def _file_reason(word: Word, cwd: Path | None) -> Reason | None:
    return next((reason for _, reason in _private(_names(word, cwd), cwd)), None)


def _swept(reason: Reason | None) -> Reason | None:
    return None if reason is None else replace(reason, named=False)


def _operands(name: str, found: Arguments) -> list[Word]:
    positional = found.positional
    if name in SCRIPT_FIRST and not found.has(SCRIPT_OPTIONS | {"--files"}):
        positional = positional[1:]
    return positional[:-1] if name == "cp" else positional


def _searched(name: str, found: Arguments, shell: Shell) -> list[str]:
    if not is_recursive(name, found):
        return []
    operands = _operands(name, found)
    if not operands and name == "rg" and shell.piped:
        return []
    reached = []
    for start in [start for word in operands for start in _names(word, shell.cwd)] if operands else ["."]:
        root = _path(shell.cwd, start)
        if root is None or not root.is_dir():
            continue
        reached += [os.path.join(start, path.relative_to(root)) for path in _private_files_under(root)
                    if opens(name, found, root, path, shell.cwd)]
    return reached


def _reader_reason(name: str, args: list[Word], shell: Shell) -> Reason | None:
    if name not in READERS:
        return None
    found = parse(name, args)
    if shows_only_names(name, found):
        return None
    files = [word for flag, word in found.options if flag in FILE_OPTIONS and name in SCRIPT_FIRST and word is not None]
    for word in files + _operands(name, found):
        if reason := _file_reason(word, shell.cwd):
            return reason
    return _swept(next((reason for _, reason in _private(_searched(name, found, shell), shell.cwd)), None))


def _run_on(words: list[Word], names: list[str], placeholder: str | None, shell: Shell) -> Reason | None:
    given = [Word(name, glob.escape(name)) for name in names]
    if placeholder is None:
        filled = words + given
    else:
        filled = [Word(word.text.replace(placeholder, item.text), item.pattern) if placeholder in word.text else word
                  for word in words for item in (given if placeholder in word.text else given[:1])]
    texts = [word.text for word in filled]
    found = program_inside_timeout(texts) if names else None
    return None if found is None else _swept(_reader_reason(found[0], filled[len(filled) - len(found[1]):], shell))


def _found(args: list[Word], shell: Shell) -> list[str]:
    find = parse_find(args)
    names = []
    for start in find.starts:
        root = _path(shell.cwd, start)
        if root is None or not root.is_dir():
            continue
        for path in _private_files_under(root):
            inside = path.relative_to(root)
            if find.lists(start, inside, shell.cwd):
                names.append(os.path.join(start, inside))
    return names


def _find_reason(args: list[Word], shell: Shell) -> Reason | None:
    commands = [command for command in parse_find(args).commands if command]
    names = _found(args, shell) if commands else []
    return next((reason for command in commands if (reason := _run_on(command, names, "{}", shell))), None)


def _xargs_reason(args: list[Word], shell: Shell) -> Reason | None:
    found = parse("xargs", args)
    return _run_on(found.positional, shell.names, next(iter(found.values("-I", "-J")), None), shell)


def _listed(node, shell: Shell) -> list[str]:
    if node.type == "pipeline":
        names = shell.names
        for child in node.named_children:
            names = _listed(child, shell.fork(names=names))
        return names
    if node.type == "redirected_statement":
        body = node.child_by_field_name("body")
        return [] if body is None else _listed(body, shell)
    if node.type in ("command_substitution", "process_substitution", "subshell", "list", "program"):
        shell = shell.fork()
        return [name for child in node.named_children for name in _listed(child, shell)]
    if node.type != "command":
        return []
    called = _called(node, shell, [])
    if called is None:
        return []
    name, args = called
    if name in ("cd", "pushd", "popd"):
        _change_directory(name, args, shell)
        return []
    if name == "find":
        return _found(args, shell) if parse_find(args).prints else []
    if name in ("ls", "echo", "printf"):
        words = [word for word in args if not word.text.startswith("-")]
        if name == "ls" and not words:
            words = [Word("*", "*", True)]
        return [item for item, _ in _private([name for word in words for name in _names(word, shell.cwd)], shell.cwd)]
    found = parse(name, args)
    if lists_names(name, found):
        named = [item for word in _operands(name, found) for item in _names(word, shell.cwd)]
        return [item for item, _ in _private(named, shell.cwd)] + _searched(name, found, shell)
    if name == "xargs":
        words = found.positional
        inner = program_inside_timeout([word.text for word in words])
        return shell.names if inner and lists_names(inner[0], parse(inner[0], words[len(words) - len(inner[1]):])) else []
    return filter_names(name, args, shell.names)


def _keychain_reason(args: list[Word]) -> Reason | None:
    rest = [word.text for word in args]
    while rest and rest[0].startswith("-"):
        rest = rest[2:] if rest[0] == "-p" else rest[1:]
    if not rest:
        return None
    shows = rest[0] == "dump-keychain"
    valued = SECURITY_PASSWORDS.get(rest[0])
    if valued is not None:
        options = iter(rest[1:])
        for word in options:
            if not word.startswith("-"):
                continue
            for index, letter in enumerate(word[1:], start=1):
                shows = shows or letter in "wg"
                if letter in valued:
                    if index == len(word) - 1:
                        next(options, None)
                    break
    if not shows:
        return None
    return Reason(f"`security {rest[0]}` prints secrets from the user's keychain. {SIGN_IN}, or ask the user.")


def _expanded(text: str, shell: Shell) -> str | None:
    if "$(" in text or "`" in text:
        return None
    names = [first or second for first, second in VARIABLE.findall(text)]
    if any(name not in shell.variables for name in names):
        return None
    return VARIABLE.sub(lambda match: shell.variables[match[1] or match[2]], text)


def _parts(node, shell: Shell) -> tuple[str, str, bool] | None:
    text = os.fsdecode(node.text)
    if node.type in ("word", "number"):
        literal = re.sub(r"\\(.)", r"\1", text)
        pattern = re.sub(r"\\(.)|([^\\]+)", lambda m: glob.escape(m[1]) if m[1] else m[2], text)
        return literal, pattern, bool(re.search(r"(?<!\\)[*?\[]", text))
    if node.type == "raw_string":
        return text[1:-1], glob.escape(text[1:-1]), False
    if node.type in ("string", "simple_expansion", "expansion"):
        found = _expanded(text[1:-1] if node.type == "string" else text, shell)
        return None if found is None else (found, glob.escape(found), False)
    if node.type == "command_name" or node.type == "concatenation":
        parts = [_parts(child, shell) if child.is_named else (os.fsdecode(child.text),) * 2 + (False,)
                 for child in node.children]
        if any(part is None for part in parts):
            return None
        return "".join(p[0] for p in parts), "".join(p[1] for p in parts), any(p[2] for p in parts)
    return None


def _word(node, shell: Shell) -> Word:
    parts = _parts(node, shell)
    if parts is None:
        return Word(UNKNOWN, None)
    literal, pattern, globs = parts
    if os.fsdecode(node.text).startswith("~"):
        literal, pattern = os.path.expanduser(literal), os.path.expanduser(pattern)
    return Word(literal, pattern, globs)


def _change_directory(name: str, args: list[Word], shell: Shell) -> None:
    targets = [word for word in args if not word.text.startswith("-") or word.text == "-"]
    if name == "popd" or targets and (targets[0].pattern is None or targets[0].text == "-"):
        shell.cwd = None
        return
    target = _path(shell.cwd, targets[0].text if targets else shell.variables["HOME"])
    if target is None or target.is_dir():
        shell.cwd = target


def _command_words(node, shell: Shell, extra: list) -> list[Word]:
    name_node = node.child_by_field_name("name")
    if name_node is None:
        return []
    return [_word(child, shell) for child in (name_node, *node.children_by_field_name("argument"), *extra)]


def _called(node, shell: Shell, extra: list) -> tuple[str, list[Word]] | None:
    words = _command_words(node, shell, extra)
    found = program_inside_timeout([word.text for word in words])
    if found is None:
        return None
    return found[0], words[len(words) - len(found[1]):]


def _command(node, shell: Shell, extra: list) -> Reason | None:
    for child in node.named_children:
        if reason := _walk(child, shell.fork()):
            return reason
    for code in shell_strings([word.text for word in _command_words(node, shell, extra)]):
        if reason := _script_reason(code, shell.fork()):
            return reason
    called = _called(node, shell, extra)
    if called is None:
        return None
    name, args = called
    if name in ("cd", "pushd", "popd"):
        _change_directory(name, args, shell)
    if name == "security":
        return _keychain_reason(args)
    if name == "find":
        return _find_reason(args, shell)
    if name == "xargs":
        return _xargs_reason(args, shell)
    if reason := _reader_reason(name, args, shell):
        return reason
    given = [item for child in node.children_by_field_name("argument") if child.type == "command_substitution"
             for item in _listed(child, shell)]
    return _run_on([Word(name, name), *args], given, None, shell)


def _loop_reason(variable: str, names: list[str], body, shell: Shell) -> Reason | None:
    for name, _ in _private(names, shell.cwd):
        if reason := _walk(body, shell.fork(variables={**shell.variables, variable: name})):
            return reason
    return None


def _for_reason(node, shell: Shell) -> Reason | None:
    variable, body = node.child_by_field_name("variable"), node.child_by_field_name("body")
    if variable is None or body is None:
        return None
    for value in node.children_by_field_name("value"):
        listed = value.type == "command_substitution"
        names = _listed(value, shell) if listed else _names(_word(value, shell), shell.cwd)
        if reason := _loop_reason(os.fsdecode(variable.text), names, body, shell):
            return _swept(reason) if listed else reason
    return None


def _while_reason(node, shell: Shell) -> Reason | None:
    condition, body = node.child_by_field_name("condition"), node.child_by_field_name("body")
    if not shell.names or condition is None or body is None or condition.type != "command":
        return None
    called = _called(condition, shell, [])
    if called is None or called[0] != "read":
        return None
    variables = [word.text for word in called[1] if not word.text.startswith("-") and word.text]
    return _swept(_loop_reason(variables[0], shell.names, body, shell)) if variables else None


def _walk_all(nodes: Iterable, shell: Shell, extra: list) -> Reason | None:
    nodes = list(nodes)
    for position, child in enumerate(nodes, start=1):
        if reason := _walk(child, shell, extra if position == len(nodes) else []):
            return reason
    return None


def _walk(node, shell: Shell, extra: list | None = None) -> Reason | None:
    extra = extra or []
    if node.type == "command":
        return _command(node, shell, extra)
    if node.type == "file_redirect":
        reads = any(child.type == "<" for child in node.children)
        target = node.child_by_field_name("destination")
        if reads and target is not None and (reason := _file_reason(_word(target, shell), shell.cwd)):
            return reason
    if node.type == "redirected_statement":
        redirects = node.children_by_field_name("redirect")
        trailing = [word for redirect in redirects if redirect.type == "file_redirect"
                    for word in redirect.children_by_field_name("destination")[1:]]
        body = node.child_by_field_name("body")
        given = [name for redirect in redirects if any(child.type == "<" for child in redirect.children)
                 for source in redirect.named_children if source.type == "process_substitution"
                 for name in _listed(source, shell)]
        if body is not None and given:
            if reason := _walk(body, shell.fork(names=given), extra + trailing):
                return reason
        elif body is not None and (reason := _walk(body, shell, extra + trailing)):
            return reason
        return _walk_all(redirects, shell, [])
    if node.type == "pipeline":
        names = shell.names
        for position, child in enumerate(node.named_children, start=1):
            stage = shell.fork(names=names, piped=shell.piped or position > 1)
            if reason := _walk(child, stage, extra if position == node.named_child_count else []):
                return reason
            names = _listed(child, shell.fork(names=names, piped=stage.piped))
        return None
    if node.type == "for_statement" and (reason := _for_reason(node, shell)):
        return reason
    if node.type == "while_statement" and (reason := _while_reason(node, shell)):
        return reason
    if node.type in ("subshell", "command_substitution", "process_substitution"):
        shell = shell.fork()
    if reason := _walk_all(node.named_children, shell, extra):
        return reason
    if node.type == "variable_assignment":
        name, value = node.child_by_field_name("name"), node.child_by_field_name("value")
        if name is not None:
            word = Word("", "") if value is None else _word(value, shell)
            if word.pattern is None:
                shell.variables.pop(os.fsdecode(name.text), None)
            else:
                shell.variables[os.fsdecode(name.text)] = word.text
    return None


def _script_reason(script: str, shell: Shell) -> Reason | None:
    import tree_sitter
    import tree_sitter_bash

    parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_bash.language()))
    return _walk(parser.parse(script.encode("utf-8", "replace")).root_node, shell)


def _command_reason(command: object, cwd: Path | None) -> Reason | None:
    if not isinstance(command, str):
        return None
    if not MAY_NAME_PRIVATE.search(command) and (
            cwd is None or not (_in_store(cwd) or _reaches_store_unnamed(cwd))):
        return None
    return _script_reason(command, Shell(cwd))


def _search_reason(cwd: Path | None, pattern: str, folder: object, globs: list[str], types: list[str]) -> Reason | None:
    words = ["--hidden", *(f"--glob={value}" for value in globs), *(f"--type={value}" for value in types), "--", pattern]
    words += [os.path.expanduser(folder)] if isinstance(folder, str) and folder else []
    return _reader_reason("rg", [Word(word, glob.escape(word)) for word in words], Shell(cwd))


def _grep_tool_reason(tool_input: dict, cwd: Path | None) -> Reason | None:
    if tool_input.get("output_mode") != "content":
        return None
    globs, kind = tool_input.get("glob"), tool_input.get("type")
    return _search_reason(cwd, "x", tool_input.get("path"),
                          re.split(r"[\s,]+(?![^{]*\})", globs.strip()) if isinstance(globs, str) and globs.strip() else [],
                          [kind] if isinstance(kind, str) and kind else [])


def _agy_search_reason(args: dict, cwd: Path | None) -> Reason | None:
    includes = args.get("Includes")
    return None if args.get("MatchPerLine") is not True else _search_reason(
        cwd, "x", args.get("SearchPath"), [item for item in includes if isinstance(item, str)] if isinstance(includes, list) else [], [])


def _call_reason(data: dict) -> Reason | None:
    raw = data.get("cwd")
    cwd = Path(raw) if isinstance(raw, str) and os.path.isabs(raw) else None
    if is_agy(data):
        call = agy_tool_call(data)
        if call is None:
            return None
        tool, tool_input = call
        if tool == "run_command":
            return _command_reason(tool_input.get("CommandLine"), cwd)
        if tool == "grep_search":
            return _agy_search_reason(tool_input, cwd)
        key = {"read_file": "Path", "view_file": "AbsolutePath"}.get(tool)
        target = tool_input.get(key) if key else None
    else:
        tool, tool_input = data.get("tool_name"), data.get("tool_input")
        if not isinstance(tool_input, dict):
            return None
        if tool == "Bash":
            return _command_reason(tool_input.get("command"), cwd)
        if tool == "Grep":
            return _grep_tool_reason(tool_input, cwd)
        target = tool_input.get("file_path") if tool == "Read" else None
    if not isinstance(target, str) or not target:
        return None
    path = _path(cwd, os.path.expanduser(target))
    return None if path is None else next((reason for _, reason in _private([str(path)], None)), None)


def check(data: dict) -> dict | None:
    reason = _call_reason(data)
    if reason is None:
        return None
    stops = _deny if os.environ.get("BKF_DELEGATED") or not reason.named else _ask
    return stops(reason.message(), is_agy(data))
