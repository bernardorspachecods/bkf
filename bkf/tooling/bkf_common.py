from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote


MAP_NAME = "MAP.md"
README_NAME = "readme.md"
TAG_VOCABULARY_NAME = "tag-vocabulary.yaml"
SEARCH_CONFIG_NAME = "search.yaml"
DECLARATION_NAME = "bkf.json"
DIAGRAM_NAME = "features.json"
SECTIONS = ("worktree", "check", "comments", "security", "visual", "release", "open")
OFF_KEY = "off"


def _off_reason(content: dict, name: str) -> str | None:
    if name not in SECTIONS:
        raise ValueError(f"{DECLARATION_NAME}: {name} is not a section")
    value = content.get(name)
    if not isinstance(value, dict) or OFF_KEY not in value:
        return None
    if name == "security":
        raise ValueError(f'{DECLARATION_NAME}: security cannot be off; declare {{"version": 1}}')
    reason = value.get(OFF_KEY)
    if set(value) != {OFF_KEY} or not isinstance(reason, str) or not reason.strip():
        raise ValueError(f'{DECLARATION_NAME}: {name} must be {{"off": "<reason>"}} with a non-empty reason')
    return reason


def section(content: dict, name: str) -> object | None:
    if _off_reason(content, name) is not None:
        return None
    return content.get(name)


def off_reason(content: dict, name: str) -> str | None:
    return _off_reason(content, name)
NOTES_NAME_RE = re.compile(r"notes(?:[2-9]|[1-9][0-9]+)?\.md")


def is_notes_file(root: Path, path: Path) -> bool:
    return path.parent == root and NOTES_NAME_RE.fullmatch(path.name) is not None


def is_root_nonmember(root: Path, path: Path) -> bool:
    return path == root / README_NAME or is_notes_file(root, path)



NAVIGATION_MAP_REVIEW_LINES = 350
NAVIGATION_MAP_REVIEW_WORDS = 2_000


def body_size(body: str) -> tuple[int, int]:
    return len(body.splitlines()), len(re.findall(r"\b\w+\b", body))


def needs_navigation_map(body: str) -> bool:
    lines, words = body_size(body)
    return lines > NAVIGATION_MAP_REVIEW_LINES or words > NAVIGATION_MAP_REVIEW_WORDS


class BKFInputError(ValueError):
    pass


@dataclass(frozen=True)
class ParsedMarkdown:
    frontmatter: dict[str, object]
    body: str


@dataclass(frozen=True)
class InventoryEntry:
    path: Path
    label: str
    description: str


def read_text_preserving_newlines(path: Path) -> str:
    try:
        with path.open("r", encoding="utf-8", newline="") as source:
            return source.read()
    except (OSError, UnicodeError) as exc:
        raise BKFInputError(f"cannot read UTF-8 file: {exc}") from exc


def parse_markdown(path: Path) -> ParsedMarkdown:
    text = read_text_preserving_newlines(path)
    lines = text.splitlines(keepends=True)
    first = lines[0].rstrip("\r\n").removeprefix("\ufeff") if lines else ""
    if first != "---":
        return ParsedMarkdown(frontmatter={}, body="".join(lines))

    closing = next(
        (
            i
            for i, line in enumerate(lines[1:], 1)
            if line.rstrip("\r\n") == "---"
        ),
        None,
    )
    if closing is None:
        raise BKFInputError("unterminated YAML frontmatter: close it with a line `---`")

    from ruamel.yaml import YAML

    yaml = YAML(typ="safe")
    yaml.version = (1, 2)
    yaml.allow_duplicate_keys = False
    frontmatter_text = "".join(lines[1:closing])
    try:
        values = yaml.load(frontmatter_text)
    except Exception as exc:
        raise BKFInputError(f"invalid YAML frontmatter (quote a value that contains a colon and a space): {exc}") from exc
    if not isinstance(values, dict):
        raise BKFInputError("frontmatter must be a YAML mapping")

    return ParsedMarkdown(
        frontmatter=values,
        body="".join(lines[closing + 1 :]),
    )


def load_tag_vocabulary(root: Path) -> dict[str, list[str]] | None:
    path = root / TAG_VOCABULARY_NAME
    if not path.is_file():
        return None
    from ruamel.yaml import YAML
    from ruamel.yaml.error import YAMLError

    yaml = YAML(typ="safe")
    yaml.version = (1, 2)
    yaml.allow_duplicate_keys = False
    try:
        data = yaml.load(read_text_preserving_newlines(path))
    except (YAMLError, BKFInputError) as exc:
        raise BKFInputError(f"cannot use {TAG_VOCABULARY_NAME}: {exc}") from exc
    if not isinstance(data, dict):
        raise BKFInputError(f"{TAG_VOCABULARY_NAME} must be a mapping from each tag to a list of synonyms")
    keys = {key.casefold() for key in data if isinstance(key, str)}
    seen: dict[str, str] = {}
    for key, synonyms in data.items():
        if not isinstance(key, str) or not key.strip():
            raise BKFInputError(f"{TAG_VOCABULARY_NAME}: tag {key!r} must be a non-empty string")
        if not isinstance(synonyms, list):
            raise BKFInputError(f"{TAG_VOCABULARY_NAME}: synonyms of `{key}` must be a list")
        for synonym in synonyms:
            if not isinstance(synonym, str) or not synonym.strip():
                raise BKFInputError(f"{TAG_VOCABULARY_NAME}: synonyms of `{key}` must be non-empty strings")
            folded = synonym.casefold()
            if folded in keys:
                raise BKFInputError(f"{TAG_VOCABULARY_NAME}: synonym `{synonym}` of `{key}` equals a tag")
            if folded in seen:
                raise BKFInputError(
                    f"{TAG_VOCABULARY_NAME}: synonym `{synonym}` of `{key}` is already a synonym of `{seen[folded]}`"
                )
            seen[folded] = key
    return {key: list(synonyms) for key, synonyms in data.items()}


def canonical_tag(vocabulary: dict[str, list[str]], tag: str) -> str | None:
    folded = tag.casefold()
    for key, synonyms in vocabulary.items():
        if any(synonym.casefold() == folded for synonym in synonyms):
            return key
    return None


def tracking_state(frontmatter: dict[str, object], *, path: str) -> bool:
    if "bkf" not in frontmatter:
        return False

    profile = frontmatter["bkf"]
    if not isinstance(profile, str) or not profile.strip():
        raise BKFInputError(f"{path}: `bkf` must be a non-empty profile name string")

    description = frontmatter.get("description")
    if isinstance(description, str) and description.strip():
        return True
    if "description" in frontmatter:
        raise BKFInputError(f"{path}: `description` must be a non-empty string")
    raise BKFInputError(
        f"{path}: tracked BKF document needs a non-empty string `description`, which the maps list; "
        "or remove `bkf` to leave the file untracked"
    )


def is_bundle_root_map(map_path: Path) -> bool:
    try:
        return "bkf_version" in parse_markdown(map_path).frontmatter
    except BKFInputError:
        return False


def find_bundle_root(path: Path) -> Path | None:
    root = None
    for directory in (path, *path.parents):
        if is_bundle_root_map(directory / MAP_NAME):
            root = directory
        if (directory / ".git").exists():
            break
    return root


def current_bundle_root() -> Path:
    here = Path.cwd().resolve()
    root = find_bundle_root(here)
    if root is None:
        raise BKFInputError(f"no BKF bundle holds {here}: run this inside one, or give the folder of its root {MAP_NAME}")
    return root


def is_linked_worktree(directory: Path) -> bool:
    return (directory / ".git").is_file()


def in_linked_worktree(root: Path, path: Path, cache: dict[Path, bool] | None = None) -> bool:
    cache = {} if cache is None else cache
    try:
        parents = path.relative_to(root).parents
    except ValueError:
        return False
    for parent in parents:
        if parent == Path("."):
            continue
        directory = root / parent
        if directory not in cache:
            cache[directory] = is_linked_worktree(directory)
        if cache[directory]:
            return True
    return False


def discover_maps(root: Path) -> list[Path]:
    cache: dict[Path, bool] = {}
    return sorted(
        (
            path for path in root.rglob(MAP_NAME)
            if not in_linked_worktree(root, path, cache)
        ),
        key=lambda path: path.relative_to(root).as_posix(),
    )


def _child_map_description(root: Path, map_path: Path) -> str:
    relative = map_path.relative_to(root).as_posix()
    try:
        description = parse_markdown(map_path).frontmatter.get("description")
    except BKFInputError as exc:
        raise BKFInputError(f"{relative}: {exc}") from exc
    if not isinstance(description, str) or not description.strip():
        raise BKFInputError(
            f"{relative}: map needs a non-empty string `description`"
        )
    return " ".join(description.split())


def inventory_entries(
    root: Path, map_path: Path, *, on_parse_error: Callable[[str], None] | None = None,
) -> list[InventoryEntry]:
    scope = map_path.parent
    entries: list[InventoryEntry] = []

    for directory, directories, filenames in os.walk(scope):
        directory_path = Path(directory)
        directories[:] = sorted(name for name in directories if not is_linked_worktree(directory_path / name))
        filenames.sort()

        if directory_path != scope and MAP_NAME in filenames:
            child_map = directory_path / MAP_NAME
            entries.append(
                InventoryEntry(
                    path=child_map,
                    label=MAP_NAME,
                    description=_child_map_description(root, child_map),
                )
            )
            directories.clear()
            continue

        for filename in filenames:
            if Path(filename).suffix.lower() != ".md" or filename == MAP_NAME:
                continue
            document = directory_path / filename
            if is_root_nonmember(root, document):
                continue
            relative = document.relative_to(root).as_posix()
            if not document.resolve().is_relative_to(root):
                raise BKFInputError(f"{relative}: Markdown file resolves outside the bundle root")
            try:
                parsed = parse_markdown(document)
            except BKFInputError as exc:
                if on_parse_error is None:
                    raise BKFInputError(f"{relative}: {exc}") from exc
                on_parse_error(f"{document}: {exc}")
                continue

            if not tracking_state(parsed.frontmatter, path=relative):
                continue

            description = parsed.frontmatter.get("description")
            if not isinstance(description, str) or not description.strip():
                raise BKFInputError(
                    f"{document.relative_to(root).as_posix()}: BKF document needs a non-empty string `description`"
                )
            entries.append(
                InventoryEntry(
                    path=document,
                    label=filename,
                    description=" ".join(description.split()),
                )
            )

    entries.sort(key=lambda entry: entry.path.relative_to(root).as_posix())
    return entries


def markdown_path(root: Path, target: Path) -> str:
    return "/" + quote(target.relative_to(root).as_posix(), safe="/-._~")


def render_inventory_entry(root: Path, entry: InventoryEntry) -> str:
    description = entry.description.replace("|", "\\|")
    return f"| {description} | [{entry.label}]({markdown_path(root, entry.path)}) |"
