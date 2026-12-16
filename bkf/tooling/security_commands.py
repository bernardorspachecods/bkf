from __future__ import annotations

import fnmatch
import functools
import json
import os
import re
import tomllib
from collections.abc import Iterator
from itertools import chain, takewhile
from pathlib import PurePosixPath
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.comments import TaggedScalar
from ruamel.yaml.error import YAMLError

import bkf_comments
from security_rules import SecurityError

RUNNERS = frozenset({"npx", "pnpx", "pnpm", "yarn", "uvx", "pipx"})
SHELLS = frozenset({"bash", "sh", "zsh"})
SHELL_PROGRAMS = frozenset({"bash", "sh", "zsh", "eval", "su", "ssh"})
SHELL_NAMES = frozenset({".envrc", ".bashrc", ".zshrc", ".zprofile", ".zshenv", ".profile", ".bash_profile"})
SHELL_DIRECTORIES = frozenset({".husky", ".githooks"})
SSH_VALUED = frozenset({"-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J", "-L", "-l", "-m", "-O", "-o", "-p", "-Q",
                        "-R", "-S", "-W", "-w"})
NESTED_DATA_KEYS = frozenset({"name", "label", "description", "detail"})
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", "\n": "", "\\": "\\", "'": "'", '"': '"', "`": "`", "$": "$"}
ESCAPE = re.compile(r"\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|u\{[0-9a-fA-F]+\}|.)", re.DOTALL)
WRAPPERS = frozenset({
    "sudo", "doas", "env", "time", "timeout", "nohup", "exec", "command", "nice", "ionice", "setsid", "stdbuf",
    "caffeinate", "xargs", "parallel", "docker", "podman", "ssh", "find", "watch",
    "!", "{", "}", "(", ")", "if", "then", "else", "elif", "do", "while", "until", "function",
})
PYTHON_RUN_VALUED = frozenset({"--python", "-p", "--from", "--with", "--with-editable", "--index", "--index-url",
                               "--extra-index-url", "--spec", "--python-version"})
PYTHON_RUN_SOURCE = frozenset({"--from", "--spec"})
PYTHON_MODULES = frozenset({"subprocess", "os", "asyncio"})
PYTHON_LAUNCHERS = frozenset({
    "subprocess.run", "subprocess.Popen", "subprocess.call", "subprocess.check_call", "subprocess.check_output",
    "os.system", "os.popen", "asyncio.create_subprocess_shell",
})
JS_LAUNCHERS = frozenset({
    "exec", "execSync", "execFile", "execFileSync", "spawn", "spawnSync", "execa", "execaSync", "execaCommand",
    "execaCommandSync", "$",
})
JS_LANGUAGES = frozenset({"javascript", "typescript", "tsx"})
DATA_SUFFIXES = frozenset({".json", ".jsonc", ".yaml", ".yml", ".toml"})
SHELL_SUFFIXES = frozenset({".sh", ".bash", ".zsh", ".bat", ".cmd", ".ps1"})
COMMAND_KEYS = frozenset({
    "run", "command", "cmd", "script", "scripts", "before_script", "after_script", "entrypoint", "tasks", "lint-staged",
})
ARGV_KEYS = frozenset({"command", "cmd", "entrypoint"})
DOCKERFILE_PATTERNS = ("Dockerfile*", "*.dockerfile", "Containerfile")
MAKEFILE_NAMES = frozenset({"Makefile", "makefile", "GNUmakefile", "justfile"})
LISTS = frozenset({"list", "tuple", "array"})
LAUNCH_FREE_PREFIXES = ("assert", "expect")
QUOTES = frozenset({"string_start", "string_end", "\"", "'", "`"})
SUBSTITUTIONS = frozenset({"interpolation", "template_substitution"})
JSON_TOKEN = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/|,(\s*[}\]])', re.DOTALL)
PACKAGE_START = re.compile(r"[A-Za-z0-9@]")
SERVICE_EXEC = re.compile(r"\s*Exec\w*\s*=\s*[-@+!:]*\s*(.*)")
UNPARSED = object()


def unpinned_runs(name: str, text: str) -> list[str]:
    packages = (unpinned_package(argv) for argv in commands(name, text))
    return [package for package in packages if package is not None]


def commands(name: str, text: str) -> list[list[str]]:
    path = PurePosixPath(name)
    base, suffix = path.name, path.suffix.lower()
    if any(fnmatch.fnmatchcase(base, pattern) for pattern in DOCKERFILE_PATTERNS):
        return _dockerfile(text)
    if base in MAKEFILE_NAMES or suffix == ".mk":
        return _makefile(text)
    if base.startswith("Procfile"):
        return _procfile(text)
    if suffix == ".service":
        return _unit(text)
    if suffix in DATA_SUFFIXES:
        return _data(base, text)
    if base in SHELL_NAMES or suffix in SHELL_SUFFIXES or SHELL_DIRECTORIES & set(path.parts[:-1]):
        return _shell(text)
    if suffix:
        language = bkf_comments.EXTENSIONS.get(suffix)
    else:
        language = bkf_comments.shebang_language(text.split("\n", 1)[0].encode("utf-8", "replace"))
    if language == "bash":
        return _shell(text)
    if language == "python":
        return _python(text)
    if language in JS_LANGUAGES:
        return _javascript(text, language)
    return []


def unpinned_package(argv: list[str]) -> str | None:
    index = _start(argv, RUNNERS)
    if index is None:
        return None
    name, rest = _name(argv[index]), argv[index + 1:]
    if name == "npx":
        package = _npx(rest)
    elif name == "pnpx":
        package = _first(rest)
    elif name in ("pnpm", "yarn"):
        package = _dlx(rest)
    elif name == "uvx":
        package = _python_run(rest)
    else:
        package = _python_run(rest[1:]) if rest[:1] == ["run"] else None
    if package is not None:
        package = package.strip()
    if package is None or PACKAGE_START.match(package) is None or "$" in package or "{" in package:
        return None
    return package


def _name(word: str) -> str:
    return os.path.basename(word)


def _start(words: list[str], names: frozenset[str] | set[str]) -> int | None:
    if not words or _name(words[0]) not in names | WRAPPERS:
        return None
    return next((index for index, word in enumerate(words) if _name(word) in names), None)


def _first(words: list[str]) -> str | None:
    return next((word for word in words if not word.startswith("-")), None)


def _dlx(words: list[str]) -> str | None:
    index = next((position for position, word in enumerate(words) if not word.startswith("-")), None)
    if index is None or words[index] != "dlx":
        return None
    return _first(words[index + 1:])


def _npx(words: list[str]) -> str | None:
    yes, flagged, index = False, None, 0
    while index < len(words) and words[index].startswith("-"):
        word = words[index]
        if word in ("-y", "--yes"):
            yes = True
        elif word in ("-p", "--package"):
            index += 1
            flagged = words[index] if index < len(words) else None
        elif word.startswith("--package="):
            flagged = word.partition("=")[2]
        index += 1
    if not yes:
        return None
    if flagged is not None:
        return flagged
    return words[index] if index < len(words) else None


def _python_run(words: list[str]) -> str | None:
    source, index = None, 0
    while index < len(words) and words[index].startswith("-"):
        option, _, value = words[index].partition("=")
        if option in PYTHON_RUN_VALUED and not value:
            index += 1
            value = words[index] if index < len(words) else ""
        if option in PYTHON_RUN_SOURCE:
            source = value
        index += 1
    if source:
        return source
    return words[index] if index < len(words) else None


def _argv(words: list[str]) -> list[list[str]]:
    return [words, *_nested(words, words)]


def _nested(words: list[str], raws: list[str]) -> list[list[str]]:
    return [argv for text in _shell_texts(words, raws) for argv in _shell(text)]


def _shell_texts(words: list[str], raws: list[str]) -> list[str]:
    index = _start(words, SHELL_PROGRAMS)
    if index is None:
        return []
    name = _name(words[index])
    if name == "eval":
        return [" ".join(_unquote(raw) for raw in raws[index + 1:])]
    if name == "ssh":
        position = index + 1
        while position < len(words) and words[position].startswith("-"):
            position += 2 if words[position] in SSH_VALUED else 1
        remote = raws[position + 1:]
        return [" ".join(_unquote(raw) for raw in remote)] if remote else []
    return _shell_flag_texts(words, raws, index, name == "su")


def _shell_flag_texts(words: list[str], raws: list[str], index: int, user_first: bool) -> list[str]:
    position = index + 1
    while position < len(words):
        word = words[position]
        if word == "--command" or word.startswith("--command="):
            if word != "--command":
                return [word.partition("=")[2]]
            return [_unquote(raws[position + 1])] if position + 1 < len(words) else []
        if word.startswith("--"):
            position += 1
            continue
        if word.startswith("-") and len(word) > 1:
            letters = word[1:]
            if "c" in letters:
                return [_unquote(raws[position + 1])] if position + 1 < len(words) else []
            if "o" in letters or "O" in letters:
                position += 1
        elif not user_first:
            break
        position += 1
    return []


def _unquote(raw: str) -> str:
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    return raw


@functools.cache
def _parser(language: str) -> Any:
    try:
        return bkf_comments.parsers()[language]
    except bkf_comments.CommentsError as error:
        raise SecurityError(str(error)) from None


def _nodes(root: Any) -> list[Any]:
    found, stack = [], [root]
    while stack:
        node = stack.pop()
        found.append(node)
        stack.extend(reversed(node.children))
    return found


def _raw(node: Any, source: bytes) -> str:
    return source[node.start_byte:node.end_byte].decode("utf-8", "replace")


def _shell(text: str) -> list[list[str]]:
    source = text.encode("utf-8", "replace")
    found: list[list[str]] = []
    for node in _nodes(_parser("bash").parse(source).root_node):
        if node.type == "command":
            found += _shell_command(node, source)
    return found


def _shell_command(node: Any, source: bytes) -> list[list[str]]:
    name = node.child_by_field_name("name")
    if name is None:
        return []
    parts = [name, *node.children_by_field_name("argument")]
    words = [re.sub(r'["\'\\]', "", _raw(part, source)) for part in parts]
    raws = [_raw(part, source) for part in parts]
    found = [words, *_nested(words, raws)]
    for text in _heredocs(node, source, _start(words, SHELLS) is not None):
        found += _shell(text)
    return found


def _heredocs(node: Any, source: bytes, shell_command: bool) -> list[str]:
    parent = node.parent
    if parent is None or parent.type != "redirected_statement":
        return []
    found: list[str] = []
    for redirect in parent.children:
        if redirect.type != "heredoc_redirect":
            continue
        piped = any(child.type == "pipeline" and _pipes_into_shell(child, source) for child in redirect.children)
        if shell_command or piped:
            found += [_raw(body, source) for body in redirect.children if body.type == "heredoc_body"]
    return found


def _pipes_into_shell(pipeline: Any, source: bytes) -> bool:
    for command in pipeline.children:
        name = command.child_by_field_name("name") if command.type == "command" else None
        if name is not None and _name(re.sub(r'["\'\\]', "", _raw(name, source))) in SHELLS:
            return True
    return False


def _python(text: str) -> list[list[str]]:
    source = text.encode("utf-8", "replace")
    nodes = _nodes(_parser("python").parse(source).root_node)
    modules = {module: module for module in PYTHON_MODULES}
    bare: dict[str, str] = {}
    for node in nodes:
        if node.type == "aliased_import" and node.parent is not None and node.parent.type == "import_statement":
            modules[_raw(node.child_by_field_name("alias"), source)] = _raw(node.child_by_field_name("name"), source)
        elif node.type == "import_from_statement":
            module = node.child_by_field_name("module_name")
            if module is None or _raw(module, source) not in PYTHON_MODULES:
                continue
            for item in node.children_by_field_name("name"):
                if item.type == "aliased_import":
                    original = _raw(item.child_by_field_name("name"), source)
                    local = _raw(item.child_by_field_name("alias"), source)
                else:
                    original = local = _raw(item, source)
                bare[local] = f"{_raw(module, source)}.{original}"
    found: list[list[str]] = []
    for node in nodes:
        if node.type != "call":
            continue
        function, arguments = node.child_by_field_name("function"), node.child_by_field_name("arguments")
        if function is None or arguments is None or arguments.type != "argument_list":
            continue
        if _callee_name(function, source).startswith(LAUNCH_FREE_PREFIXES):
            continue
        items = [item for item in arguments.named_children if item.type not in ("keyword_argument", "comment")]
        found += _invoke(items, _python_callee(function, source, modules, bare) in PYTHON_LAUNCHERS, source)
    return found


def _callee_name(node: Any, source: bytes) -> str:
    if node.type == "identifier":
        return _raw(node, source)
    if node.type == "attribute":
        attribute = node.child_by_field_name("attribute")
        return _raw(attribute, source) if attribute is not None else ""
    return ""


def _python_callee(node: Any, source: bytes, modules: dict[str, str], bare: dict[str, str]) -> str | None:
    if node.type == "identifier":
        return bare.get(_raw(node, source))
    if node.type == "attribute":
        owner, attribute = node.child_by_field_name("object"), node.child_by_field_name("attribute")
        if owner is not None and owner.type == "identifier" and _raw(owner, source) in modules:
            return f"{modules[_raw(owner, source)]}.{_raw(attribute, source)}"
    return None


def _javascript(text: str, language: str) -> list[list[str]]:
    source = text.encode("utf-8", "replace")
    found: list[list[str]] = []
    for node in _nodes(_parser(language).parse(source).root_node):
        if node.type != "call_expression":
            continue
        function, arguments = node.child_by_field_name("function"), node.child_by_field_name("arguments")
        if function is None or arguments is None:
            continue
        name = _javascript_callee(function, source)
        if name is None or name.startswith(LAUNCH_FREE_PREFIXES):
            continue
        items = [arguments] if arguments.type == "template_string" else [
            item for item in arguments.named_children if item.type != "comment"]
        found += _invoke(items, name in JS_LAUNCHERS, source)
    return found


def _javascript_callee(node: Any, source: bytes) -> str | None:
    if node.type == "identifier":
        return _raw(node, source)
    if node.type == "member_expression":
        owner, prop = node.child_by_field_name("object"), node.child_by_field_name("property")
        if owner is None or owner.type == "regex":
            return None
        return _raw(prop, source) if prop is not None else ""
    return ""


def _invoke(items: list[Any], launcher: bool, source: bytes) -> list[list[str]]:
    if not items:
        return []
    head = _literal(items[0], source)
    if head in RUNNERS:
        words = [head]
        for item in items[1:]:
            words += _spread(item, source)
        return _argv(words)
    if items[0].type in LISTS:
        words = _spread(items[0], source)
        if launcher or (words and words[0] in RUNNERS):
            return _argv(words)
        return []
    if launcher and head is not None:
        return _shell(head)
    return []


def _spread(node: Any, source: bytes) -> list[str]:
    if node.type in LISTS:
        return [_argument(item, source) for item in node.named_children if item.type != "comment"]
    return [_argument(node, source)]


def _argument(node: Any, source: bytes) -> str:
    value = _literal(node, source)
    return "$" if value is None else value


def _decode(match: re.Match[str]) -> str:
    body = match[1]
    digits = body[2:-1] if body.startswith("u{") else body[1:]
    if body.startswith("u{") or body[:1] == "x" and len(body) == 3 or body[:1] == "u" and len(body) == 5:
        value = int(digits, 16)
        if value < 0x110000 and not 0xD800 <= value <= 0xDFFF:
            return chr(value)
        return match[0]
    return ESCAPES.get(body, body)


def _literal(node: Any, source: bytes) -> str | None:
    if node.type in ("string", "template_string"):
        children = node.children
        opener = next((child for child in children if child.type == "string_start"), None)
        raw_mode = opener is not None and "r" in _raw(opener, source).lower()
        start, end = node.start_byte, node.end_byte
        if children and children[0].type in QUOTES:
            start = children[0].end_byte
        if len(children) > 1 and children[-1].type in QUOTES:
            end = children[-1].start_byte
        parts, position = [], start
        for child in children:
            if child.type in SUBSTITUTIONS:
                parts.append(_segment(source, position, child.start_byte, raw_mode))
                parts.append("$x")
                position = child.end_byte
        parts.append(_segment(source, position, end, raw_mode))
        return "".join(parts)
    if node.type == "concatenated_string":
        values = [_literal(child, source) for child in node.children if child.type == "string"]
        return None if None in values else "".join(values)
    return None


def _segment(source: bytes, start: int, end: int, raw_mode: bool) -> str:
    text = source[start:end].decode("utf-8", "replace")
    return text if raw_mode else ESCAPE.sub(_decode, text)


def _data(name: str, text: str) -> list[list[str]]:
    documents = _documents(name, text)
    if documents is None:
        return _shell(text)
    found: list[list[str]] = []
    for document in documents:
        _visit(document, name == "bkf.json", False, found)
    return found


def _documents(name: str, text: str) -> list[Any] | None:
    suffix = PurePosixPath(name).suffix.lower()
    try:
        if suffix in (".yaml", ".yml"):
            return list(YAML(typ="rt").load_all(text))
        if suffix == ".toml":
            return [tomllib.loads(text)]
        return [json.loads(JSON_TOKEN.sub(_json_text, text))]
    except (ValueError, TypeError, YAMLError):
        return None


def _json_text(match: re.Match[str]) -> str:
    if match[1] is not None:
        return match[1]
    if match[2] is not None:
        return match[2]
    return ""


def _visit(value: Any, extra: bool, in_command: bool, found: list[list[str]], direct: bool = False) -> None:
    if isinstance(value, TaggedScalar):
        value = value.value
    if isinstance(value, dict):
        pair = _pair(value)
        skipped = {"command", "entrypoint", "args"} if pair is not None else set()
        if pair is not None:
            found += _argv(pair)
        for key, child in value.items():
            key = str(key)
            if key in skipped or (in_command and not direct and key in NESTED_DATA_KEYS):
                continue
            if key in ARGV_KEYS and isinstance(child, list) and child and all(isinstance(item, str) for item in child):
                found += _argv(list(child))
                continue
            command = _command_key(key, extra)
            _visit(child, extra, in_command or command, found, direct=command)
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, str):
                if in_command:
                    found += _shell(item)
            else:
                _visit(item, extra, in_command, found)
    elif isinstance(value, str) and in_command:
        found += _shell(value)


def _pair(value: dict[Any, Any]) -> list[str] | None:
    args = value.get("args")
    if not isinstance(args, list) or not all(isinstance(item, str) for item in args):
        return None
    for key in ("command", "entrypoint"):
        head = value.get(key)
        if isinstance(head, str):
            return [*head.split(), *args]
    return None


def _command_key(key: str, extra: bool) -> bool:
    return key in COMMAND_KEYS or key.endswith("Command") or (extra and key == "tools")


def _statements(lines: Iterator[str]) -> Iterator[str]:
    pending = ""
    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.endswith("\\"):
            pending += stripped[:-1] + " "
            continue
        yield pending + stripped
        pending = ""
    if pending.strip():
        yield pending.rstrip()


def _dockerfile(text: str) -> list[list[str]]:
    lines = iter(text.split("\n"))
    found: list[list[str]] = []
    for line in _statements(lines):
        parts = line.split(None, 1)
        if not parts or parts[0].upper() not in ("RUN", "CMD", "ENTRYPOINT"):
            continue
        rest = parts[1].strip() if len(parts) > 1 else ""
        if parts[0].upper() == "RUN":
            while rest.startswith("--"):
                flag = rest.split(None, 1)
                rest = flag[1] if len(flag) > 1 else ""
            heredoc = re.search(r"<<-?\s*[\"']?([A-Za-z_][\w.-]*)[\"']?", rest)
            if heredoc is not None:
                body = list(takewhile(lambda item: item.strip() != heredoc[1], lines))
                found += _shell("\n".join(body))
                continue
        found += _exec_form(rest)
    return found


def _exec_form(rest: str) -> list[list[str]]:
    if rest.startswith("["):
        try:
            value = json.loads(rest)
        except ValueError:
            value = None
        if isinstance(value, list) and value and all(isinstance(item, str) for item in value):
            return _argv(value)
    return _shell(rest)


def _makefile(text: str) -> list[list[str]]:
    lines = iter(text.split("\n"))
    found: list[list[str]] = []
    for raw in lines:
        if raw[:1] in (" ", "\t") and raw.strip():
            recipe = next(_statements(chain([raw], lines)), "")
            found += _shell(re.sub(r"^[@\-+]+", "", recipe).strip())
    return found


def _procfile(text: str) -> list[list[str]]:
    found: list[list[str]] = []
    for line in text.split("\n"):
        name, separator, command = line.partition(":")
        if separator and not name.lstrip().startswith("#"):
            found += _shell(command)
    return found


def _unit(text: str) -> list[list[str]]:
    found: list[list[str]] = []
    for line in _statements(iter(text.split("\n"))):
        match = SERVICE_EXEC.match(line)
        if match is not None:
            found += _shell(match[1])
    return found
