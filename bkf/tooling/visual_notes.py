from __future__ import annotations

import html
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

VERSION = 1

BLOCK_FIELDS: Mapping[str, frozenset[str]] = {
    "text": frozenset({"text"}),
    "pre": frozenset({"text", "title"}),
    "list": frozenset({"items", "title", "tone"}),
    "diff": frozenset({"lines", "title"}),
    "warning": frozenset({"text"}),
}
TOP_FIELDS = frozenset({"version", "antes", "depois", "warnings", "blocks", "images"})
IMAGE_FIELDS = frozenset({"title", "blocks"})
LINE_FIELDS = frozenset({"sign", "text", "where"})
TONES: Mapping[str, str] = {"added": "add", "removed": "del"}
SIGNS: Mapping[str, str] = {"+": "add", "-": "del"}

STYLE = """
.nota { margin: 0 0 8px; color: var(--muted); }
h4 { font-size: 14px; margin: 12px 0 4px; overflow-wrap: anywhere; }
pre { margin: 8px 0; padding: 8px; background: var(--bg); border: 1px solid var(--border); border-radius: 6px; font: 13px/1.4 ui-monospace, monospace; white-space: pre-wrap; overflow-wrap: anywhere; }
.add { color: var(--added); }
.del { color: var(--removed); }
.path { color: var(--muted); }
.warn { margin: 8px 0; color: var(--removed); }
"""


@dataclass(frozen=True)
class Line:
    sign: str
    text: str
    where: str | None = None


@dataclass(frozen=True)
class Block:
    type: str
    text: str | None = None
    title: str | None = None
    items: tuple[str, ...] = ()
    tone: str | None = None
    lines: tuple[Line, ...] = ()


@dataclass(frozen=True)
class ImageNote:
    title: str | None = None
    blocks: tuple[Block, ...] = ()


@dataclass(frozen=True)
class Notes:
    antes: str | None = None
    depois: str | None = None
    warnings: tuple[str, ...] = ()
    blocks: tuple[Block, ...] = ()
    images: dict[str, ImageNote] = field(default_factory=dict)


def _key(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def _fail(source: str, path: str, message: str) -> ValueError:
    where = f"{path}: " if path else ""
    return ValueError(f"{source}: {where}{message}")


def _check_keys(obj: dict[str, Any], allowed: frozenset[str], source: str, path: str) -> None:
    for key in obj:
        if key not in allowed:
            raise _fail(source, path, f"unknown key {key!r}")


def _optional_text(obj: dict[str, Any], key: str, source: str, path: str) -> str | None:
    value = obj.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise _fail(source, _key(path, key), "must be text")
    return value


def _required_text(obj: dict[str, Any], key: str, source: str, path: str) -> str:
    if key not in obj:
        raise _fail(source, path, f"missing '{key}'")
    value = obj[key]
    if not isinstance(value, str):
        raise _fail(source, _key(path, key), "must be text")
    return value


def _text_list(obj: dict[str, Any], key: str, source: str, path: str, required: bool) -> tuple[str, ...]:
    if key not in obj:
        if required:
            raise _fail(source, path, f"missing '{key}'")
        return ()
    value = obj[key]
    if value is None and not required:
        return ()
    where = _key(path, key)
    if not isinstance(value, list):
        raise _fail(source, where, "must be a list of text")
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise _fail(source, f"{where}[{index}]", "must be text")
    return tuple(value)


def _line(obj: Any, source: str, path: str) -> Line:
    if not isinstance(obj, dict):
        raise _fail(source, path, "must be an object")
    _check_keys(obj, LINE_FIELDS, source, path)
    if "sign" not in obj:
        raise _fail(source, path, "missing 'sign'")
    sign = obj["sign"]
    if not isinstance(sign, str) or sign not in SIGNS:
        raise _fail(source, _key(path, "sign"), "must be '+' or '-'")
    return Line(
        sign=sign,
        text=_required_text(obj, "text", source, path),
        where=_optional_text(obj, "where", source, path),
    )


def _lines(obj: dict[str, Any], source: str, path: str) -> tuple[Line, ...]:
    where = _key(path, "lines")
    value = obj["lines"]
    if not isinstance(value, list):
        raise _fail(source, where, "must be a list of lines")
    return tuple(_line(entry, source, f"{where}[{index}]") for index, entry in enumerate(value))


def _tone(obj: dict[str, Any], source: str, path: str) -> str | None:
    value = obj.get("tone")
    if value is None:
        return None
    if not isinstance(value, str) or value not in TONES:
        raise _fail(source, _key(path, "tone"), "must be 'added' or 'removed'")
    return value


def _block(obj: Any, source: str, path: str) -> Block:
    if not isinstance(obj, dict):
        raise _fail(source, path, "must be an object")
    if "type" not in obj:
        raise _fail(source, path, "missing 'type'")
    kind = obj["type"]
    if not isinstance(kind, str) or kind not in BLOCK_FIELDS:
        raise _fail(source, _key(path, "type"), f"unknown type {kind!r}")
    _check_keys(obj, BLOCK_FIELDS[kind] | {"type"}, source, path)
    title = _optional_text(obj, "title", source, path)
    if kind == "text":
        return Block(type=kind, text=_required_text(obj, "text", source, path))
    if kind == "warning":
        return Block(type=kind, text=_required_text(obj, "text", source, path))
    if kind == "pre":
        return Block(type=kind, text=_required_text(obj, "text", source, path), title=title)
    if kind == "list":
        return Block(
            type=kind,
            items=_text_list(obj, "items", source, path, required=True),
            title=title,
            tone=_tone(obj, source, path),
        )
    if "lines" not in obj:
        raise _fail(source, path, "missing 'lines'")
    return Block(type=kind, lines=_lines(obj, source, path), title=title)


def _blocks(obj: dict[str, Any], key: str, source: str, path: str) -> tuple[Block, ...]:
    value = obj.get(key)
    if value is None:
        return ()
    where = _key(path, key)
    if not isinstance(value, list):
        raise _fail(source, where, "must be a list of blocks")
    return tuple(_block(entry, source, f"{where}[{index}]") for index, entry in enumerate(value))


def _images(data: dict[str, Any], source: str) -> dict[str, ImageNote]:
    value = data.get("images")
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise _fail(source, "images", "must be an object of relative paths")
    notes: dict[str, ImageNote] = {}
    for name, entry in value.items():
        path = f'images["{name}"]'
        if not isinstance(entry, dict):
            raise _fail(source, path, "must be an object")
        _check_keys(entry, IMAGE_FIELDS, source, path)
        notes[name] = ImageNote(
            title=_optional_text(entry, "title", source, path),
            blocks=_blocks(entry, "blocks", source, path),
        )
    return notes


def parse(data: object, source: str) -> Notes:
    if not isinstance(data, dict):
        raise _fail(source, "", "must be a JSON object")
    version = data.get("version")
    if type(version) is not int or version != VERSION:
        raise ValueError(f"{source}: version must be {VERSION}")
    _check_keys(data, TOP_FIELDS, source, "")
    return Notes(
        antes=_optional_text(data, "antes", source, ""),
        depois=_optional_text(data, "depois", source, ""),
        warnings=_text_list(data, "warnings", source, "", required=False),
        blocks=_blocks(data, "blocks", source, ""),
        images=_images(data, source),
    )


def load(path: str | Path) -> Notes:
    name = str(path)
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"{name}: cannot be read: {exc}") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{name}: not valid JSON: {exc}") from None
    return parse(data, name)


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _diff_line_html(line: Line) -> str:
    rendered = f'<span class="{SIGNS[line.sign]}">{line.sign} {_esc(line.text)}</span>'
    if line.where is not None:
        rendered += f' <span class="path">em {_esc(line.where)}</span>'
    return rendered


def _block_html(block: Block) -> str:
    title = f"<h4>{_esc(block.title)}</h4>\n" if block.title is not None else ""
    if block.type == "text":
        return f'<p class="nota">{_esc(block.text)}</p>'
    if block.type == "warning":
        return f'<p class="warn" role="alert"><strong>Aviso:</strong> {_esc(block.text)}</p>'
    if block.type == "pre":
        return f"{title}<pre>{_esc(block.text)}</pre>"
    if block.type == "list":
        classe = f' class="{TONES[block.tone]}"' if block.tone is not None else ""
        items = "".join(f"<li{classe}>{_esc(item)}</li>" for item in block.items)
        return f"{title}<ul>{items}</ul>"
    body = "\n".join(_diff_line_html(line) for line in block.lines)
    return f"{title}<pre>{body}</pre>"


def blocks_html(blocks: Iterable[Block]) -> str:
    return "\n".join(_block_html(block) for block in blocks)


def _fenced(language: str, body: Sequence[str]) -> list[str]:
    longest = max((len(run) for run in re.findall(r"`+", "\n".join(body))), default=0)
    fence = "`" * max(3, longest + 1)
    return [f"{fence}{language}", *body, fence]


def _block_markdown(block: Block) -> list[str]:
    head = [f"**{block.title}**"] if block.title is not None else []
    if block.type == "text":
        return [block.text]
    if block.type == "warning":
        return [f"> **AVISO:** {block.text}"]
    if block.type == "pre":
        return head + _fenced("", block.text.split("\n"))
    if block.type == "list":
        return head + [f"- {item}" for item in block.items]
    body = [f"{line.sign} {line.text}" + (f" em {line.where}" if line.where is not None else "") for line in block.lines]
    return head + _fenced("diff", body)


def blocks_markdown(blocks: Iterable[Block]) -> list[str]:
    lines: list[str] = []
    for number, block in enumerate(blocks):
        if number:
            lines.append("")
        for chunk in _block_markdown(block):
            lines.extend(chunk.split("\n"))
    return lines


def warnings_html(warnings: Iterable[str]) -> str:
    return blocks_html(Block(type="warning", text=text) for text in warnings)


def warnings_markdown(warnings: Iterable[str]) -> list[str]:
    return blocks_markdown(Block(type="warning", text=text) for text in warnings)
