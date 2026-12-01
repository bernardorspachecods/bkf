from __future__ import annotations

import ast
import dataclasses
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from bkf_comments import (
    COMMENT_TYPES,
    EXTENSIONS,
    CommentsError,
    _allowed,
    _file_comments,
    _language,
    _parsers,
    _shebang_language,
    _sql_bodies,
    find_comments,
    plural,
)

BOM = b"\xef\xbb\xbf"
OPENERS = (b":", b"{", b"(", b"[")
CLOSERS = (b"}", b")", b"]")
WHITE = b" \t\r\n\x0b\x0c"
SPACES = (b" ", b"\t")
JS_LANGUAGES = {"javascript", "typescript", "tsx"}
LINE_BREAK_LANGUAGES = JS_LANGUAGES | {"swift"}
BASH_OPENERS = {"then", "else", "do", "{"}
BASH_CLOSERS = {"fi", "elif", "else", "elif_clause", "else_clause", "done", "}", "esac"}


class Unfixable(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class Stripped:
    source: bytes
    removed: int
    empty_blocks: tuple[int, ...]


@dataclasses.dataclass(frozen=True)
class _Item:
    start: int
    end: int
    mode: str
    multi_line: bool = False
    semicolon: bool = False


def strip_source(source: bytes, language: str, parsers: dict[str, Any]) -> Stripped:
    tree = parsers[language].parse(source)
    root = tree.root_node
    comments, reads_doc = _file_comments(source, language, parsers)
    allowed = _allowed(comments, source, language, reads_doc)
    doomed = sorted((comment for comment in comments if comment.start not in allowed), key=lambda c: c.start)
    if not doomed:
        return Stripped(source, 0, ())
    items = _plan(source, language, root, doomed)
    new = source
    for item in sorted(items, key=lambda item: item.start, reverse=True):
        new = _remove(new, item, language)
    _check_comments(new, language, parsers)
    if _error_signature(source, language, parsers) != _error_signature(new, language, parsers):
        raise Unfixable("the fix changes the parse errors")
    _check_shape(source, new, language, parsers, items)
    empty = _empty_blocks(root, new, language, parsers, {comment.start for comment in doomed})
    return Stripped(new, len(doomed), empty)


def _plan(source: bytes, language: str, root: Any, doomed: list[Any]) -> list[_Item]:
    removed = {comment.start for comment in doomed}
    consumed: set[int] = set()
    items: list[_Item] = []
    for comment in doomed:
        if comment.start in consumed:
            continue
        node = root.descendant_for_byte_range(comment.start, comment.end)
        if root.has_error and _in_parse_error(node):
            raise Unfixable(f"line {comment.first_row + 1}: the comment is inside a parse error")
        if language == "python" and comment.kind in {"docstring", "module"}:
            items.append(_docstring_item(node, comment))
            continue
        if language == "bash" and node.type == "comment":
            _check_bash_block(node)
        if language in JS_LANGUAGES and node.type == "comment" and node.parent is not None:
            if node.parent.type == "jsx_expression" and node.parent.named_child_count == 1:
                if not _is_jsx_children_container(node.parent):
                    raise Unfixable(f"line {comment.first_row + 1}: the comment is the whole value of a JSX attribute")
            if _is_jsx_children_container(node.parent):
                container = node.parent
                inside = [child for child in container.named_children if child.type == "comment"]
                if len(inside) == container.named_child_count and all(child.start_byte in removed for child in inside):
                    _check_jsx_siblings(source, container)
                    consumed.update(child.start_byte for child in inside)
                    items.append(_Item(container.start_byte, container.end_byte, "container"))
                    continue
        end = comment.end
        if source[end - 1:end] == b"\r" and source[end:end + 1] == b"\n":
            end -= 1
        items.append(_Item(comment.start, end, "comment", comment.last_row != comment.first_row))
    return items


def _in_parse_error(node: Any) -> bool:
    while node is not None:
        if node.type == "ERROR":
            return True
        node = node.parent
    return False


def _error_signature(source: bytes, language: str, parsers: dict[str, Any]) -> list[tuple[str, bool, bytes]]:
    root = parsers[language].parse(source).root_node
    comments, _ = _file_comments(source, language, parsers)
    spans = sorted((comment.start, comment.end) for comment in comments)
    signature: list[tuple[str, bool, bytes]] = []
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "ERROR" or node.is_missing:
            pieces: list[bytes] = []
            cursor = node.start_byte
            for span_start, span_end in spans:
                if node.start_byte <= span_start and span_end <= node.end_byte:
                    pieces.append(source[cursor:span_start])
                    cursor = span_end
            pieces.append(source[cursor:node.end_byte])
            signature.append((node.type, bool(node.is_missing), b"".join(pieces).translate(None, WHITE)))
        stack.extend(reversed(node.children))
    return signature


def _docstring_item(node: Any, comment: Any) -> _Item:
    statement = node.parent if node.type in {"string", "concatenated_string"} else node
    if statement is None or statement.type != "expression_statement" or statement.parent is None:
        raise Unfixable("a docstring is not a statement")
    body = statement.parent
    named = [child for child in body.named_children if child.type != "comment"]
    if comment.kind == "docstring" and len(named) == 1:
        return _Item(comment.start, comment.end, "pass")
    return _Item(comment.start, comment.end, "comment", comment.last_row != comment.first_row, semicolon=True)


def _is_jsx_children_container(node: Any) -> bool:
    if node is None or node.type != "jsx_expression" or node.parent is None:
        return False
    return node.parent.type in {"jsx_element", "jsx_fragment"}


def _check_jsx_siblings(source: bytes, container: Any) -> None:
    for sibling in (container.prev_sibling, container.next_sibling):
        if sibling is None or sibling.type != "jsx_text":
            continue
        text = source[sibling.start_byte:sibling.end_byte]
        if text.strip(WHITE) or b"\n" not in text:
            line = container.start_point.row + 1
            raise Unfixable(f"line {line}: removing a comment in JSX text would change the rendered text")


def _check_bash_block(node: Any) -> None:
    previous = node.prev_sibling
    while previous is not None and previous.type == "comment":
        previous = previous.prev_sibling
    following = node.next_sibling
    while following is not None and following.type == "comment":
        following = following.next_sibling
    if previous is None:
        return
    opens = previous.type in BASH_OPENERS or (
        previous.type in {"else_clause", "elif_clause"} and previous.named_child_count == 0
    )
    if not opens:
        return
    if following is None or following.type in BASH_CLOSERS:
        line = node.start_point.row + 1
        raise Unfixable(f"line {line}: the comment is the only content of a block")


def _remove(out: bytes, item: _Item, language: str) -> bytes:
    start, end = item.start, item.end
    if item.mode == "pass":
        return out[:start] + b"pass" + out[end:]
    if item.semicolon:
        cursor = end
        while out[cursor:cursor + 1] in SPACES:
            cursor += 1
        if out[cursor:cursor + 1] == b";":
            cursor += 1
            while out[cursor:cursor + 1] in SPACES:
                cursor += 1
            end = cursor
    line_start = out.rfind(b"\n", 0, start) + 1
    if line_start == 0 and out.startswith(BOM):
        line_start = len(BOM)
    line_end = out.find(b"\n", end)
    if line_end < 0:
        line_end = len(out)
    before = out[line_start:start]
    after = out[end:line_end]
    code_before = before.strip(WHITE) != b""
    code_after = after.strip(WHITE) != b""
    if item.mode == "container":
        if code_before or code_after:
            return out[:start] + out[end:]
        return _drop_line(out, line_start, line_end)
    if not code_before and not code_after:
        return _drop_line(out, line_start, line_end)
    cut = len(before) - len(before.rstrip(b" \t"))
    skip = len(after) - len(after.lstrip(b" \t"))
    if code_before and not code_after:
        return out[:start - cut] + out[end:]
    if not code_before:
        return out[:start] + out[end + skip:]
    if language == "css" and not cut and not skip:
        line = out.count(b"\n", 0, start) + 1
        raise Unfixable(f"line {line}: a CSS comment between two glued pieces of code changes the meaning")
    separator = b"\n" if item.multi_line and language in LINE_BREAK_LANGUAGES else b" "
    return out[:start - cut] + separator + out[end + skip:]


def _drop_line(out: bytes, line_start: int, line_end: int) -> bytes:
    cut_to = line_end + 1 if line_end < len(out) else len(out)
    return _join(out[:line_start], out[cut_to:])


def _join(pre: bytes, post: bytes) -> bytes:
    lines_before = pre.removeprefix(BOM).split(b"\n")[:-1]
    blank_before = 0
    for line in reversed(lines_before):
        if line.strip(WHITE) != b"":
            break
        blank_before += 1
    cursor = 0
    blank_after = 0
    while True:
        newline = post.find(b"\n", cursor)
        if newline < 0 or post[cursor:newline].strip(WHITE) != b"":
            break
        blank_after += 1
        cursor = newline + 1
    code_line = lines_before[-1 - blank_before].rstrip(WHITE) if blank_before < len(lines_before) else b""
    if not code_line or (blank_before == 0 and code_line.endswith(OPENERS)):
        keep = 0
    else:
        keep = max(0, 1 - blank_before)
    following = post[cursor:].lstrip(b" \t")
    if blank_before == 1 and code_line and following.startswith(CLOSERS):
        pre = pre[:pre.rindex(b"\n", 0, len(pre) - 1) + 1]
        keep = 0
    dropped = max(0, blank_after - keep) if blank_before < 2 else 0
    index = 0
    for _ in range(dropped):
        index = post.index(b"\n", index) + 1
    return pre + post[index:]


def _check_comments(new: bytes, language: str, parsers: dict[str, Any]) -> None:
    comments, reads_doc = _file_comments(new, language, parsers)
    allowed = _allowed(comments, new, language, reads_doc)
    for comment in comments:
        if comment.start not in allowed:
            raise Unfixable(f"line {comment.first_row + 1}: a comment is left after the fix")


def _check_shape(source: bytes, new: bytes, language: str, parsers: dict[str, Any], items: list[_Item]) -> None:
    if language == "python":
        try:
            same = _python_shape(source) == _python_shape(new)
        except (SyntaxError, ValueError):
            raise Unfixable("the code cannot be compared after the fix") from None
        if not same:
            raise Unfixable("the code changes after the fix")
        return
    containers = {(item.start, item.end) for item in items if item.mode == "container"}
    if _leaves(source, language, parsers, containers) != _leaves(new, language, parsers, frozenset()):
        raise Unfixable("the code changes after the fix")


def _python_shape(source: bytes) -> str:
    tree = ast.parse(source)
    nodes = list(ast.walk(tree))
    for node in nodes:
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = node.body
            if body and _is_docstring(body[0]):
                body = body[1:]
            if len(body) == 1 and isinstance(body[0], ast.Pass):
                body = []
            node.body = body
    return ast.dump(tree)


def _is_docstring(statement: ast.stmt) -> bool:
    return (
        isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Constant)
        and isinstance(statement.value.value, str)
    )


def _leaves(source: bytes, language: str, parsers: dict[str, Any], skip: frozenset | set) -> list[bytes]:
    root = parsers[language].parse(source).root_node
    comment_types = COMMENT_TYPES[language]
    bodies = _sql_bodies(root, source) if language == "sql" else []
    comments, _ = _file_comments(source, language, parsers)
    spans = sorted((comment.start, comment.end) for comment in comments)
    tokens: list[bytes] = []
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type in comment_types:
            continue
        if node.type == "jsx_expression" and (node.start_byte, node.end_byte) in skip:
            continue
        if node.child_count:
            stack.extend(reversed(node.children))
            continue
        start, end = node.start_byte, node.end_byte
        inner = sorted((s, e) for s, e in bodies if start <= s and e <= end)
        if not inner:
            _emit(tokens, source, start, end, spans)
            continue
        cursor = start
        for body_start, body_end in inner:
            _emit(tokens, source, cursor, body_start, spans)
            tokens.extend(_leaves(source[body_start:body_end], "sql", parsers, frozenset()))
            cursor = body_end
        _emit(tokens, source, cursor, end, spans)
    return tokens


def _emit(tokens: list[bytes], source: bytes, start: int, end: int, spans: list[tuple[int, int]]) -> None:
    pieces: list[bytes] = []
    cursor = start
    for span_start, span_end in spans:
        if start <= span_start and span_end <= end:
            pieces.append(source[cursor:span_start])
            pieces.append(b" ")
            cursor = span_end
    pieces.append(source[cursor:end])
    tokens.extend(b"".join(pieces).split())


def _blocks(root: Any) -> list[Any]:
    found: list[Any] = []
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "statement_block":
            found.append(node)
        stack.extend(reversed(node.children))
    return found


def _empty_blocks(
    old_root: Any, new: bytes, language: str, parsers: dict[str, Any], removed: set[int]
) -> tuple[int, ...]:
    if language not in JS_LANGUAGES:
        return ()
    old_blocks = _blocks(old_root)
    new_blocks = _blocks(parsers[language].parse(new).root_node)
    if len(old_blocks) != len(new_blocks):
        raise Unfixable("the number of blocks changes after the fix")
    lines = []
    for old, new_block in zip(old_blocks, new_blocks):
        named = old.named_children
        comments = [child for child in named if child.type == "comment"]
        if len(comments) == len(named) and any(child.start_byte in removed for child in comments):
            lines.append(new_block.start_point.row + 1)
    return tuple(lines)


def _replace(path: Path, data: bytes) -> None:
    mode = stat.S_IMODE(os.stat(path).st_mode)
    descriptor, temporary = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        if os.path.lexists(temporary):
            os.unlink(temporary)
        raise


def fix_paths(root: Path, paths: list[str] | None) -> tuple[list[str], int]:
    parsers = _parsers()
    names = sorted({finding.path for finding in find_comments(root, paths)})
    results: list[tuple[str, Path, bytes, Stripped | None, str | None]] = []
    for name in names:
        full = root / name
        try:
            source = full.read_bytes()
        except OSError as exc:
            raise CommentsError(f"cannot read {name}: {exc}") from None
        try:
            stripped = strip_source(source, _language(full), parsers)
            results.append((name, full, source, stripped, None))
        except Unfixable as exc:
            results.append((name, full, source, None, str(exc)))
    lines: list[str] = []
    removed = 0
    written = 0
    failed = False
    for name, full, source, stripped, reason in results:
        if reason is not None:
            failed = True
            lines.append(f"{name}: not fixed: {reason}")
            continue
        if stripped.source != source:
            _replace(full, stripped.source)
            removed += stripped.removed
            written += 1
    fixed_line = f"fixed {plural(removed, 'comment')} in {plural(written, 'file')}"
    summary = [fixed_line]
    summary.extend(lines)
    for name, _, _, stripped, _ in results:
        if stripped is not None:
            summary.extend(f"{name}:{line}: empty block" for line in stripped.empty_blocks)
    return summary, 1 if failed else 0


def _strip_sides(files: list[Path], path: str) -> None:
    sources = [file.read_bytes() for file in files]
    suffix = Path(path).suffix.lower()
    if suffix:
        language = EXTENSIONS.get(suffix)
    else:
        language = next((found for source in sources if (found := _shebang_language(source.split(b"\n", 1)[0]))), None)
    if language is None:
        return
    parsers = _parsers()
    stripped = [strip_source(source, language, parsers).source for source in sources]
    for file, source in zip(files, stripped):
        file.write_bytes(source)


def merge_sides(base: str, ours: str, theirs: str, path: str, marker_size: str) -> int:
    files = [Path(ours), Path(base), Path(theirs)]
    try:
        _strip_sides(files, path)
    except Unfixable as exc:
        print(f"bkf comments: {path}: merged with its comments: {exc}", file=sys.stderr)
    except Exception as exc:
        print(f"bkf comments: {path}: merged with its comments: {type(exc).__name__}: {exc}", file=sys.stderr)
    command = ["git", "merge-file", f"--marker-size={int(marker_size)}", "-L", "ours", "-L", "base", "-L", "theirs", *map(str, files)]
    status = subprocess.run(command, check=False).returncode
    return 1 if 0 < status < 128 else status
