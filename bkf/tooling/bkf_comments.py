from __future__ import annotations

import argparse
import dataclasses
import json
import os
import posixpath
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import bkf_common

ENFORCE_NAME = "comments-enforced"
MAX_TEXT = 80
FIX_LINE = (
    "fix: delete it; if it explains the code, rename, extract, or add a type or a test; "
    "if something outside the repository forces it, write `ext: <what forces it>`; "
    "a refused alternative goes to the area's document."
)
EXTENSIONS = {
    ".py": "python",
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "bash",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".css": "css",
    ".dart": "dart",
    ".swift": "swift",
    ".sql": "sql",
}
COMMENT_TYPES = {
    "bash": {"comment"},
    "css": {"comment", "js_comment"},
    "dart": {"comment", "documentation_comment"},
    "javascript": {"comment"},
    "python": {"comment"},
    "sql": {"comment", "marginalia"},
    "swift": {"comment", "multiline_comment"},
    "tsx": {"comment"},
    "typescript": {"comment"},
}
DART_DIRECTIVES = tuple(
    re.compile(pattern)
    for pattern in (
        r"ignore(?:_for_file)?:\s*[a-z]\w*(?:=\w+)?(?:\s*,\s*[a-z]\w*(?:=\w+)?)*$",
        r"dart format (?:on|off|width=\d+)$",
        r"@dart\s*=\s*\d+\.\d+$",
        r"coverage:ignore-(?:line|start|end|file)$",
    )
)
JS_LANGUAGES = frozenset({"javascript", "typescript", "tsx"})
TOOL_DIRECTIVES = tuple(
    re.compile(pattern)
    for pattern in (
        r"[a-z0-9][a-z0-9-]*-ignore(?=[\s:]|$)",
        r"(?:eslint|oxlint|stylelint)-(?:disable|enable)(?:-next-line|-line)?(?=\s|$)",
        r"@ts-expect-error(?=[\s:]|$)",
        r"@ts-check(?=\s|$)",
        r"noqa(?=[\s:]|$)",
        r"nosemgrep(?=[\s:]|$)",
        r"gitleaks:allow(?=\s|$)",
        r"pragma: no (?:cover|branch)(?=\s|$)",
        r"pyright:\s*(?:ignore(?:\[[^\]]*\])?|basic|strict|[A-Za-z]\w*=\S+)(?=\s|$)",
        r"mypy:\s*[A-Za-z][\w-]*(?:=\S+)?$",
        r"ruff:\s*(?:noqa|isort)(?=[\s:]|$)",
        r"fmt:\s*(?:on|off|skip)\s*$",
        r"shellcheck\s+[A-Za-z][\w-]*=\S+(?:\s+[A-Za-z][\w-]*=\S+)*$",
        r"swiftlint:\s*(?:disable|enable)(?=[\s:]|$)",
        r"swift-tools-version:\s*\d+(?:\.\d+)*\s*$",
        r"Stryker (?:disable|restore)(?=\s|$)",
        r"(?:v8|c8|istanbul) ignore (?:next|start|stop|if|else|file)(?=\s|$)",
        r"@(?:vitest-environment|jest-environment|jsx|jsxRuntime|jsxImportSource|jsxFrag) +\S+$",
        r"/ <reference(?=\s|$)",
        r"@vite-ignore(?=\s|$)",
        r"webpack[A-Za-z]+:(?=\s|$)",
        r"[@#]__PURE__(?=\s|$)",
    )
)
_ESLINT_NAME = r"[\w$]+(?:\s*:\s*(?:readonly|readable|writable|writeable|true|false|off))?"
ESLINT_NAMES = re.compile(rf"(?:globals?|exported)\s+{_ESLINT_NAME}(?:\s*,\s*{_ESLINT_NAME})*")
TYPE_IGNORE = re.compile(r"type: ignore(?:\[[^\]]*\])?")
LICENSE_PATTERN = re.compile(r"Copyright \(c\)|Copyright ©|Copyright \d{4}|SPDX-License-Identifier:|Licensed under the")
LINK_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://\S+")
RFC_PATTERN = re.compile(r"RFC \d+(?:(?: section | ?§)\d+(?:\.\d+)*)?")
PEP723_OPEN = re.compile(r"/// script\s*")
PEP723_CLOSE = "///"
SQL_TAG = re.compile(rb"(\$\w*\$).*", re.DOTALL)


EPILOG = """\
Which comments are allowed is in bkf/tooling/bkf-json.md of the bkf repository, under Allowed comments.
Enforcement is off until --enforce on.

To merge branches started before a comment cleanup, set the merge driver up in the repository's shared git
configuration and attributes, skipped globs last because later attributes win:

  git config merge.bkf-comments.driver 'bkf comments --merge-driver %O %A %B %P %L'
  printf '%s\\n' '*.ts merge=bkf-comments' '<skipped glob> merge=text' >> "$(git rev-parse --git-common-dir)/info/attributes"

After such a merge, run bkf comments --fix for the files only the branch changed. Remove the driver when the
last old branch has landed."""


class CommentsError(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class Finding:
    path: str
    line: int
    text: str


@dataclasses.dataclass(frozen=True)
class _Comment:
    start: int
    end: int
    first_row: int
    last_row: int
    kind: str


def _git(root: Path, arguments: list[str]) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(["git", "-C", str(root), *arguments], capture_output=True, check=False)
    except FileNotFoundError:
        raise CommentsError("git is not installed") from None


def _git_failure(completed: subprocess.CompletedProcess[bytes], root: Path) -> CommentsError:
    detail = completed.stderr.decode("utf-8", "replace").strip()
    return CommentsError(detail or f"git failed in {root}")


def _skip_patterns(root: Path) -> list[str]:
    name = bkf_common.DECLARATION_NAME
    path = root / name
    if not os.path.lexists(path):
        return []
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CommentsError(f"{name} cannot be read as JSON: {exc}") from None
    if not isinstance(settings, dict):
        raise CommentsError(f"{name} must hold a JSON object")
    if "comments" not in settings:
        return []
    try:
        comments = bkf_common.section(settings, "comments")
        reason = bkf_common.off_reason(settings, "comments")
    except ValueError as exc:
        raise CommentsError(str(exc)) from None
    if reason is not None:
        return []
    if not isinstance(comments, dict):
        raise CommentsError(f"{name}: comments must be an object")
    unknown = sorted(set(comments) - {"skip"})
    if unknown:
        raise CommentsError(f"{name}: comments has an unknown key: {unknown[0]}")
    if "skip" not in comments:
        return []
    skip = comments["skip"]
    if not isinstance(skip, list) or not all(isinstance(item, str) and item for item in skip):
        raise CommentsError(f"{name}: comments.skip must be a list of non-empty strings")
    return skip


def _pathspec(path: str) -> str:
    relative = os.path.normpath(path)
    if os.path.isabs(relative) or relative == ".." or relative.startswith(".." + os.sep):
        raise CommentsError(f"path is outside the repository: {path}")
    if relative == ".":
        return "."
    return ":(literal)" + Path(relative).as_posix()


def _listing(root: Path, positives: list[str], skip: list[str]) -> list[str]:
    arguments = [
        "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--",
        *positives,
        *(f":(exclude,glob){pattern}" for pattern in skip),
    ]
    completed = _git(root, arguments)
    if completed.returncode != 0:
        raise _git_failure(completed, root)
    return [os.fsdecode(name) for name in completed.stdout.split(b"\0") if name]


def shebang_language(first_line: bytes) -> str | None:
    if not first_line.startswith(b"#!"):
        return None
    words = first_line[2:].split()
    if not words:
        return None
    name = os.path.basename(words[0].decode("utf-8", "replace"))
    if name == "env":
        arguments = [word for word in words[1:] if not word.startswith(b"-")]
        if not arguments:
            return None
        name = os.path.basename(arguments[0].decode("utf-8", "replace"))
    if name in {"sh", "bash", "zsh"}:
        return "bash"
    if re.fullmatch(r"python[0-9.]*", name):
        return "python"
    if name == "node":
        return "javascript"
    return None


def _language(path: Path) -> str | None:
    suffix = path.suffix.lower()
    if suffix:
        return EXTENSIONS.get(suffix)
    with path.open("rb") as handle:
        return shebang_language(handle.readline(512))


def parsers() -> dict[str, Any]:
    try:
        import tree_sitter
        import tree_sitter_bash
        import tree_sitter_css
        import tree_sitter_dart_orchard
        import tree_sitter_javascript
        import tree_sitter_python
        import tree_sitter_sql
        import tree_sitter_swift
        import tree_sitter_typescript
    except ImportError as exc:
        missing = getattr(exc, "name", None) or str(exc)
        raise CommentsError(f"the parser package {missing} is not installed; reinstall bkf") from None
    grammars = {
        "bash": tree_sitter_bash.language(),
        "css": tree_sitter_css.language(),
        "dart": tree_sitter_dart_orchard.language(),
        "javascript": tree_sitter_javascript.language(),
        "python": tree_sitter_python.language(),
        "sql": tree_sitter_sql.language(),
        "swift": tree_sitter_swift.language(),
        "typescript": tree_sitter_typescript.language_typescript(),
        "tsx": tree_sitter_typescript.language_tsx(),
    }
    return {name: tree_sitter.Parser(tree_sitter.Language(grammar)) for name, grammar in grammars.items()}


def _docstring(node: Any, source: bytes) -> _Comment | None:
    if node.type == "module":
        kind = "module"
    elif node.type == "block" and node.parent is not None and node.parent.type in {"function_definition", "class_definition"}:
        kind = "docstring"
    else:
        return None
    statement = next((child for child in node.children if child.is_named and child.type != "comment"), None)
    if statement is None or statement.type != "expression_statement":
        return None
    literal = next((child for child in statement.children if child.type in {"string", "concatenated_string"}), None)
    if literal is None:
        return None
    strings = [literal] if literal.type == "string" else [child for child in literal.children if child.type == "string"]
    for string in strings:
        opener = next((child for child in string.children if child.type == "string_start"), None)
        prefix = source[opener.start_byte:opener.end_byte].lower() if opener is not None else b""
        if b"f" in prefix or b"b" in prefix:
            return None
    return _Comment(literal.start_byte, literal.end_byte, literal.start_point.row, literal.end_point.row, kind)


def _scan(root: Any, source: bytes, language: str) -> tuple[list[_Comment], bool]:
    types = COMMENT_TYPES[language]
    found: dict[int, _Comment] = {}
    reads_doc = False
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type in types:
            found.setdefault(
                node.start_byte,
                _Comment(node.start_byte, node.end_byte, node.start_point.row, node.end_point.row, "comment"),
            )
            continue
        if language == "python":
            if node.type == "identifier" and source[node.start_byte:node.end_byte] == b"__doc__":
                reads_doc = True
            doc = _docstring(node, source)
            if doc is not None:
                found.setdefault(doc.start, doc)
        stack.extend(node.children)
    return list(found.values()), reads_doc


def _sql_bodies(root: Any, source: bytes) -> list[tuple[int, int]]:
    bodies: list[tuple[int, int]] = []
    pending: dict[bytes, Any] = {}
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "dollar_quote":
            delimiter = source[node.start_byte:node.end_byte]
            opener = pending.pop(delimiter, None)
            if opener is None:
                pending[delimiter] = node
            else:
                bodies.append((opener.end_byte, node.start_byte))
        elif node.type == "literal":
            text = source[node.start_byte:node.end_byte]
            match = SQL_TAG.fullmatch(text)
            if match is not None:
                tag = match.group(1)
                if len(text) >= 2 * len(tag) and text.endswith(tag):
                    bodies.append((node.start_byte + len(tag), node.end_byte - len(tag)))
        stack.extend(reversed(node.children))
    return bodies


def _file_comments(source: bytes, language: str, parsers: dict[str, Any]) -> tuple[list[_Comment], bool]:
    tree = parsers[language].parse(source)
    comments, reads_doc = _scan(tree.root_node, source, language)
    if language != "sql":
        return comments, reads_doc
    found = {comment.start: comment for comment in comments}
    for start, end in _sql_bodies(tree.root_node, source):
        body = source[start:end]
        base_row = source.count(b"\n", 0, start)
        body_comments, _ = _scan(parsers["sql"].parse(body).root_node, body, "sql")
        for comment in body_comments:
            found.setdefault(
                start + comment.start,
                _Comment(
                    start + comment.start,
                    start + comment.end,
                    base_row + comment.first_row,
                    base_row + comment.last_row,
                    "comment",
                ),
            )
    return list(found.values()), reads_doc


def _text(raw: bytes) -> str:
    if raw.startswith(b"#"):
        return raw[1:].decode("utf-8", "replace").strip()
    if raw.startswith((b"//", b"--")):
        return raw[2:].decode("utf-8", "replace").strip()
    if raw.startswith(b"/*"):
        body = raw[2:-2] if raw.endswith(b"*/") and len(raw) >= 4 else raw[2:]
        lines = body.decode("utf-8", "replace").split("\n")
        return "\n".join(re.sub(r"^\s*\*?", "", line).strip() for line in lines).strip()
    return raw.decode("utf-8", "replace").strip()


def _first_line(raw: bytes) -> str:
    return raw.decode("utf-8", "replace").split("\n", 1)[0].rstrip()[:MAX_TEXT]


def _is_shebang(comment: _Comment, source: bytes) -> bool:
    return comment.start == 0 and source.startswith(b"#!")


def _is_directive(text: str) -> bool:
    if any(pattern.match(text) for pattern in TOOL_DIRECTIVES):
        return True
    match = TYPE_IGNORE.match(text)
    if match is None:
        return False
    rest = text[match.end():].strip()
    return rest == "" or (rest.startswith("#") and any(pattern.match(rest[1:].strip()) for pattern in TOOL_DIRECTIVES))


def _allowed(comments: list[_Comment], source: bytes, language: str, reads_doc: bool) -> set[int]:
    ordered = sorted(comments, key=lambda comment: comment.start)
    texts = {comment.start: _text(source[comment.start:comment.end]) for comment in ordered}
    allowed: set[int] = set()

    rest = [comment for comment in ordered if not _is_shebang(comment, source)]
    prefix_start = source.find(b"\n") + 1 if source.startswith(b"#!") else 0
    if rest and not source[prefix_start:rest[0].start].strip():
        block = [rest[0]]
        for comment in rest[1:]:
            gap = source[block[-1].end:comment.start]
            if gap.strip() or gap.count(b"\n") > 1:
                break
            block.append(comment)
        if any(LICENSE_PATTERN.search(source[comment.start:comment.end].decode("utf-8", "replace")) for comment in block):
            allowed.update(comment.start for comment in block)

    if language == "python":
        for index, comment in enumerate(ordered):
            if not PEP723_OPEN.fullmatch(texts[comment.start]):
                continue
            for close in range(index + 1, len(ordered)):
                if ordered[close].first_row != ordered[close - 1].last_row + 1:
                    break
                if texts[ordered[close].start] == PEP723_CLOSE:
                    allowed.update(item.start for item in ordered[index:close + 1])
                    break

    for comment in ordered:
        text = texts[comment.start]
        if comment.kind == "module" and reads_doc:
            allowed.add(comment.start)
        elif _is_shebang(comment, source):
            allowed.add(comment.start)
        elif _is_directive(text):
            allowed.add(comment.start)
        elif language == "dart" and source.startswith(b"//", comment.start) and any(p.match(text) for p in DART_DIRECTIVES):
            allowed.add(comment.start)
        elif language in JS_LANGUAGES and source.startswith(b"/*", comment.start) and ESLINT_NAMES.fullmatch(text):
            allowed.add(comment.start)
        elif LINK_PATTERN.fullmatch(text) or RFC_PATTERN.fullmatch(text):
            allowed.add(comment.start)
        elif comment.first_row == comment.last_row and text.startswith("ext:") and text[4:].strip():
            allowed.add(comment.start)
    return allowed


def find_comments(root: Path, paths: list[str] | None = None) -> list[Finding]:
    root = Path(root)
    skip = _skip_patterns(root)
    grammars = parsers()
    positives = [_pathspec(path) for path in paths] if paths else ["."]
    findings: list[Finding] = []
    for name in sorted(set(_listing(root, positives, skip))):
        full = root / name
        if os.path.islink(full) or not full.is_file():
            continue
        language = _language(full)
        if language is None:
            continue
        source = full.read_bytes()
        comments, reads_doc = _file_comments(source, language, grammars)
        allowed = _allowed(comments, source, language, reads_doc)
        for comment in sorted(comments, key=lambda item: item.start):
            if comment.start not in allowed:
                findings.append(Finding(name, comment.first_row + 1, _first_line(source[comment.start:comment.end])))
    return findings


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}" + ("" if count == 1 else "s")


def count_line(findings: list[Finding]) -> str:
    return f"{plural(len(findings), 'comment')} in {plural(len({finding.path for finding in findings}), 'file')}"


def listing(findings: list[Finding], per_file: int, total: int | None = None) -> list[str]:
    grouped: dict[str, list[Finding]] = {}
    for finding in findings:
        grouped.setdefault(finding.path, []).append(finding)
    budget = len(findings) if total is None else total
    lines: list[str] = []
    for path in sorted(grouped):
        items = grouped[path]
        shown = items[:min(per_file, budget)]
        budget -= len(shown)
        lines.append(f"{path}: {plural(len(items), 'comment')}")
        lines.extend(f"  {finding.line}: {finding.text}" for finding in shown)
        if len(items) > len(shown):
            lines.append(f"  ... {len(items) - len(shown)} more")
    return lines


def toplevel(directory: Path) -> Path | None:
    completed = _git(Path(directory), ["rev-parse", "--show-toplevel"])
    if completed.returncode != 0:
        return None
    return Path(completed.stdout.decode("utf-8", "replace").strip())


def enforcement_path(home: Path | None = None) -> Path:
    return (Path.home() if home is None else Path(home)) / ".agent-hooks" / ENFORCE_NAME


def enforced(home: Path | None = None) -> bool:
    return os.path.lexists(enforcement_path(home))


def set_enforcement(on: bool, home: Path | None = None) -> None:
    path = enforcement_path(home)
    try:
        if on:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        else:
            path.unlink(missing_ok=True)
    except OSError as exc:
        raise CommentsError(f"cannot change {path}: {exc}") from None


def _summary_lines(findings: list[Finding]) -> list[str]:
    counts = Counter(posixpath.dirname(finding.path) or "." for finding in findings)
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return [f"{count}  {folder}" for folder, count in ordered]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bkf comments",
        description="Report the comments in the repository's code that are not on the allowed list.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "paths", nargs="*", metavar="PATH",
        help="a file or folder inside the repository (default: the whole repository)",
    )
    parser.add_argument(
        "--summary", action="store_true",
        help="print the number of comments per folder instead of each comment",
    )
    parser.add_argument(
        "--fix", action="store_true",
        help="delete the reported comments from the files, each file only when it is proven unchanged apart from them",
    )
    parser.add_argument(
        "--merge-driver", nargs=5, metavar=("BASE", "OURS", "THEIRS", "PATH", "MARKER_SIZE"),
        help="for git: merge one file after deleting the comments of its three versions",
    )
    parser.add_argument(
        "--enforce", choices=("on", "off", "status"),
        help="turn the check of merges and edits on or off, or show it; takes no PATH and no --summary",
    )
    return parser


def _enforce(action: str) -> int:
    if action == "on":
        parsers()
        set_enforcement(True)
    elif action == "off":
        set_enforcement(False)
    sys.stdout.write(f"enforcement: {'on' if enforced() else 'off'}\n")
    return 0


def _run(arguments: argparse.Namespace) -> int:
    if arguments.merge_driver is not None:
        if arguments.fix or arguments.summary or arguments.enforce is not None or arguments.paths:
            raise CommentsError("--merge-driver takes no other option and no PATH")
        from comments_fix import merge_sides

        return merge_sides(*arguments.merge_driver)
    if arguments.fix and (arguments.summary or arguments.enforce is not None):
        raise CommentsError("--fix takes no --summary and no --enforce")
    if arguments.enforce is not None:
        if arguments.paths or arguments.summary:
            raise CommentsError("--enforce takes no PATH and no --summary")
        return _enforce(arguments.enforce)
    cwd = Path.cwd().resolve()
    completed = _git(cwd, ["rev-parse", "--show-toplevel"])
    if completed.returncode != 0:
        raise CommentsError(f"not inside a git repository: {cwd}")
    root = Path(completed.stdout.decode("utf-8", "replace").strip())
    relatives: list[str] = []
    for given in arguments.paths:
        target = os.path.normpath(os.path.join(cwd, given))
        try:
            relative = Path(target).relative_to(root).as_posix()
        except ValueError:
            raise CommentsError(f"path is outside the repository: {given}") from None
        if not os.path.lexists(target):
            raise CommentsError(f"no such path: {given}")
        relatives.append(relative)
    if arguments.fix:
        from comments_fix import fix_paths

        lines, status = fix_paths(root, relatives or None)
        sys.stdout.write("\n".join(lines) + "\n")
        return status
    findings = find_comments(root, relatives or None)
    lines = _summary_lines(findings) if arguments.summary else [
        f"{finding.path}:{finding.line}: {finding.text}" for finding in findings
    ]
    lines.append(count_line(findings))
    if findings:
        lines.append(FIX_LINE)
    sys.stdout.write("\n".join(lines) + "\n")
    return 1 if findings else 0


def main(argv: list[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    try:
        return _run(arguments)
    except CommentsError as exc:
        print(f"bkf comments: {exc}", file=sys.stderr)
        return 2
