#!/usr/bin/env python3
"""Check BKF bundle structure, metadata, maps, and links."""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sys
import unicodedata
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from markdown_it import MarkdownIt
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from bkf_common import (
    BKFInputError,
    DECLARATION_NAME,
    DIAGRAM_NAME,
    MAP_NAME,
    OFF_KEY,
    SECTIONS,
    section,
    NOTES_NAME_RE,
    ParsedMarkdown,
    README_NAME,
    SEARCH_CONFIG_NAME,
    TAG_VOCABULARY_NAME,
    body_size,
    canonical_tag,
    current_bundle_root,
    discover_maps,
    in_linked_worktree,
    inventory_entries,
    is_notes_file,
    load_tag_vocabulary,
    needs_navigation_map,
    parse_markdown,
    read_text_preserving_newlines,
    render_inventory_entry,
    tracking_state,
)
import bkf_diagram
import check_plan
from search_attached import load_search_config
from navigation_map import GUIDANCE, LINK, WARNING_CODES, headings as bkf_headings, map_problems, navigation_rows


SUPPORTED_VERSION = (0, 3)
SUPPORTED_TEXT = f"{SUPPORTED_VERSION[0]}.{SUPPORTED_VERSION[1]}"
VERSION_RE = re.compile(r"^(\d+)\.(\d+)$")
DOCUMENT_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*\.md$")
PERCENT_ESCAPE_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")
REPO_LIBRARY_PATH_RE = re.compile(
    r"/"
    + "".join(f"(?:{re.escape(char)}|%{ord(char):02x})" for char in "repo-library")
    + r"(?:/|%2f)",
    re.IGNORECASE,
)
MARKDOWN = MarkdownIt("commonmark")
START_MARKER = "<!-- BKF:GENERATED-MEMBER-INVENTORY:START -->"
END_MARKER = "<!-- BKF:GENERATED-MEMBER-INVENTORY:END -->"
INVENTORY_REMEDY = (
    f"write the heading `## Member inventory`, below it the lines {START_MARKER} and {END_MARKER}, "
    "and run `bkf inventory --write`"
)
PROFILE_FIELDS = {
    "feedback": {"bkf", "description"},
    "ideas": {"bkf", "description"},
}
GENERIC_FIELDS = {"bkf", "description", "tags"}
EXT_SCHEMA_NAME = "ext-schema.yaml"
OPTIONAL_FIELDS = {
    "generic": {"ext"},
}
DESCRIPTION_REVIEW_RE = re.compile(r"\b(?:open\s+when|use\s+when)\b", re.IGNORECASE)
LOG_PROFILES = frozenset({"feedback", "ideas"})
AGENT_INSTRUCTION_NAMES = frozenset({"AGENTS.md", "CLAUDE.md"})
AGENT_INSTRUCTION_WORD_LIMIT = 250
MAP_SIZE_LIMIT = 4
ARTIFACT_EXPLANATION_LIMIT = 160
ARTIFACT_COUNT_LIMIT = 20
TEST_FILE_RE = re.compile(r"\.(?:test|spec)\.[^.]+$|^test_[^.]*\.[^.]+$|_test\.[^.]+$")


class _HTMLIds(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if value and (name == "id" or (name == "name" and tag == "a")):
                self.ids.add(value)


def _github_slug(text: str) -> str:
    def keep(char: str) -> bool:
        category = unicodedata.category(char)
        return category[0] in "LM" or category in {"Nd", "Nl", "Pc"} or char in "- "

    return "".join(char for char in text.lower().strip() if keep(char)).replace(" ", "-")


def _anchor_names(body: str) -> set[str]:
    tokens = list(Validator._flatten(MARKDOWN.parse(body)))
    names = {heading["slug"] for heading in bkf_headings(body.splitlines())}

    taken: set[str] = set()
    for index, token in enumerate(tokens):
        if token.type != "heading_open":
            continue
        inline = tokens[index + 1]
        text = "".join(child.content for child in inline.children or [] if child.type in {"text", "code_inline"})
        base = _github_slug(text)
        slug, ordinal = base, 0
        while slug in taken:
            ordinal += 1
            slug = f"{base}-{ordinal}"
        taken.add(slug)
        names.add(slug)

    for token in tokens:
        if token.type in {"html_block", "html_inline"}:
            collector = _HTMLIds()
            collector.feed(token.content)
            collector.close()
            names |= collector.ids

    return {unicodedata.normalize("NFC", name) for name in names}


@dataclass(frozen=True)
class Finding:
    severity: str
    code: str
    path: str
    message: str


class Validator:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.findings: list[Finding] = []
        self.member_documents: dict[Path, ParsedMarkdown] = {}
        self.parsed_markdown_files: dict[Path, ParsedMarkdown] = {}
        self.markdown_files: list[Path] = []
        self._ext_validator: Draft202012Validator | None = None
        self._ext_schema_reported = False
        self._tag_vocabulary: dict[str, list[str]] | None = None
        self._navigation_sources: set[Path] = set()
        self._anchor_cache: dict[Path, frozenset[str] | None] = {}

    def add(self, severity: str, code: str, path: Path, message: str) -> None:
        try:
            label = path.relative_to(self.root).as_posix()
        except ValueError:
            label = str(path)
        self.findings.append(Finding(severity, code, label, message))

    def error(self, code: str, path: Path, message: str) -> None:
        self.add("ERROR", code, path, message)

    def warning(self, code: str, path: Path, message: str) -> None:
        self.add("WARNING", code, path, message)

    def validate(self) -> None:
        root_map = self.root / MAP_NAME
        if not root_map.is_file():
            self.error("ROOT_MAP_MISSING", root_map, f'bundle root must contain MAP.md, with `bkf_version: "{SUPPORTED_TEXT}"` in its frontmatter')
            return

        self.markdown_files = self._discover_markdown_files()
        maps = discover_maps(self.root)
        version = self._validate_root_map(root_map)
        self._check_version(version, root_map)
        self._validate_declaration()
        self._validate_diagram()

        self._load_tag_vocabulary()
        self._load_search_config()
        self._validate_documents()
        self._validate_agent_instructions_size()
        self._validate_notes_files()
        for map_path in maps:
            self._validate_map(map_path, root_map)
            self._validate_map_size(map_path, root_map)

        for path, parsed in list(self.member_documents.items()):
            self._validate_links(path, parsed.body)

        for map_path in maps:
            try:
                body = self._map_body(map_path, root_map)
            except BKFInputError:
                continue
            self._validate_links(map_path, body)

        self._validate_repo_library_links()

    def _validate_declaration(self) -> None:
        path = self.root / DECLARATION_NAME
        if not path.is_file():
            self.error(
                "BKF_JSON_SECTION_MISSING",
                self.root,
                f"{DECLARATION_NAME} is missing: declare each section ({', '.join(SECTIONS)}), "
                f'or turn each one off with {{"{OFF_KEY}": "<reason>"}}, except security, which is at least {{"version": 1}}',
            )
            return
        try:
            content = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            self.error("BKF_JSON_SECTION_INVALID", self.root, f"{DECLARATION_NAME} is not readable JSON: {exc}")
            return
        if not isinstance(content, dict):
            self.error("BKF_JSON_SECTION_INVALID", self.root, f"{DECLARATION_NAME} must hold an object")
            return
        for name in SECTIONS:
            if name not in content:
                remedy = (
                    'declare it, at least as {"version": 1}; it cannot be off' if name == "security"
                    else f'declare it, or turn it off with {{"{OFF_KEY}": "<reason>"}}'
                )
                self.error(
                    "BKF_JSON_SECTION_MISSING", self.root, f'{DECLARATION_NAME} has no "{name}" section: {remedy}',
                )
                continue
            try:
                section(content, name)
            except ValueError as exc:
                self.error("BKF_JSON_SECTION_INVALID", self.root, str(exc))
                continue
            if name == check_plan.SECTION:
                self._validate_check(content)

    def _validate_check(self, content: dict) -> None:
        try:
            check_plan.parse(json.dumps({check_plan.SECTION: content[check_plan.SECTION]}))
        except check_plan.CheckError as exc:
            self.error("BKF_JSON_SECTION_INVALID", self.root, str(exc))

    def _validate_diagram(self) -> None:
        path = self.root / DIAGRAM_NAME
        try:
            checked = bkf_diagram.inspect(self.root)
        except bkf_diagram.DiagramError as exc:
            self.error("FEATURES_UNCHECKED", path, str(exc))
            return
        if checked is None:
            return
        for problem in checked.undrawable:
            self.error("FEATURES_INVALID", path, problem)
        for problem in checked.outdated:
            self.error("FEATURES_OUTDATED", path, problem)

    def _load_tag_vocabulary(self) -> None:
        try:
            self._tag_vocabulary = load_tag_vocabulary(self.root)
        except BKFInputError as exc:
            self.error("TAG_VOCABULARY_INVALID", self.root / TAG_VOCABULARY_NAME, str(exc))

    def _load_search_config(self) -> None:
        try:
            load_search_config(self.root)
        except BKFInputError as exc:
            self.error("SEARCH_CONFIG_INVALID", self.root / SEARCH_CONFIG_NAME, str(exc))

    def _validate_tag_vocabulary(self, path: Path, tags: list[str]) -> None:
        vocabulary = self._tag_vocabulary
        if vocabulary is None:
            return
        for tag in tags:
            if tag in vocabulary:
                continue
            canonical = canonical_tag(vocabulary, tag)
            if canonical is not None:
                self.error("TAG_UNKNOWN", path, f"tag `{tag}` is a synonym; use `{canonical}`")
                continue
            close = difflib.get_close_matches(tag, list(vocabulary), n=3)
            hint = f"; closest tags: {', '.join(f'`{key}`' for key in close)}" if close else ""
            self.error("TAG_UNKNOWN", path, f"tag `{tag}` is not in {TAG_VOCABULARY_NAME}: use one of its tags or add it there{hint}")

    def _validate_repo_library_links(self) -> None:
        repo_library = self.root / "repo-library"
        if not repo_library.is_dir():
            return

        entries = [
            path
            for path in repo_library.rglob("*")
            if path.is_file() and path.suffix.lower() == ".md" and path.name != MAP_NAME
        ]
        if not entries:
            return
        entry_targets = {entry.resolve() for entry in entries}

        linked_entries: set[Path] = set()
        for source in self.markdown_files:
            if source.is_relative_to(repo_library):
                continue
            parsed = self.parsed_markdown_files.get(source)
            if parsed is None:
                try:
                    parsed = parse_markdown(source)
                except BKFInputError:
                    continue
            markdown = parsed.body
            if REPO_LIBRARY_PATH_RE.search(markdown) is None:
                continue
            for destination in self._link_destinations(markdown):
                try:
                    parsed = urlsplit(destination)
                    if (
                        parsed.scheme
                        or parsed.netloc
                        or not parsed.path.startswith("/")
                        or destination.startswith("//")
                        or any(character.isspace() for character in destination)
                        or PERCENT_ESCAPE_RE.search(parsed.path)
                        or any(character.isspace() or ord(character) > 127 for character in parsed.path)
                    ):
                        continue
                    decoded = unquote(parsed.path, encoding="utf-8", errors="strict")
                except (ValueError, UnicodeDecodeError):
                    continue
                target = (self.root / decoded.lstrip("/")).resolve()
                if target.is_relative_to(self.root) and target in entry_targets:
                    linked_entries.add(target)

        for entry in sorted(entries, key=lambda path: path.relative_to(self.root).as_posix()):
            if entry.resolve() in linked_entries:
                continue
            self.warning(
                "REPO_LIBRARY_ENTRY_UNLINKED",
                entry,
                "No document outside repo-library/ links to this entry, so nothing sends an agent to it. "
                "Link it from the document where this activity starts, or from a task route in the nearest map.",
            )

    def _parse(self, path: Path):
        try:
            return parse_markdown(path)
        except BKFInputError as exc:
            self.error("FRONTMATTER_INVALID", path, str(exc))
            return None

    def _validate_root_map(self, path: Path) -> str | None:
        parsed = self._parse(path)
        if parsed is None:
            return None
        self.parsed_markdown_files[path] = parsed
        fields = set(parsed.frontmatter)
        if not {"bkf_version"} <= fields or not fields <= {"bkf_version", "description"}:
            self.error(
                "ROOT_MAP_FRONTMATTER",
                path,
                "root MAP.md frontmatter must contain bkf_version and may contain description only",
            )
        description = parsed.frontmatter.get("description")
        if "description" in parsed.frontmatter and (
            not isinstance(description, str) or not description.strip()
        ):
            self.error(
                "MAP_DESCRIPTION_MISSING",
                path,
                "map needs a non-empty string `description`",
            )
        version = parsed.frontmatter.get("bkf_version")
        if not isinstance(version, str) or VERSION_RE.fullmatch(version) is None:
            self.error(
                "VERSION_INVALID",
                path,
                f'bkf_version must be a quoted <major>.<minor> string, such as "{SUPPORTED_TEXT}"',
            )
            return None
        return version

    def _check_version(self, version: str | None, path: Path) -> None:
        if version is None:
            return
        match = VERSION_RE.fullmatch(version)
        assert match is not None
        declared = (int(match.group(1)), int(match.group(2)))
        if declared == SUPPORTED_VERSION:
            return

        self.warning(
            "VERSION_UNSUPPORTED",
            path,
            f"validator supports {SUPPORTED_VERSION[0]}.{SUPPORTED_VERSION[1]}, while this bundle declares {version}; checks are best-effort",
        )
        if declared[0] < SUPPORTED_VERSION[0]:
            self.warning(
                "MIGRATION_RECOMMENDED",
                path,
                "run `bkf upgrade <bundle-root>` on this bundle to migrate it to the supported major version 0",
            )
        elif declared[0] == SUPPORTED_VERSION[0] and declared[1] < SUPPORTED_VERSION[1]:
            self.warning(
                "MINOR_MIGRATION_RECOMMENDED",
                path,
                f"run `bkf upgrade <bundle-root>` on this bundle to migrate it to the supported version {SUPPORTED_VERSION[0]}.{SUPPORTED_VERSION[1]}",
            )
        elif declared[0] > SUPPORTED_VERSION[0]:
            self.warning(
                "VALIDATOR_UPDATE_MAY_BE_NEEDED",
                path,
                "the validator may need an update for this newer major version",
            )
        elif declared[1] > SUPPORTED_VERSION[1]:
            self.warning(
                "VALIDATOR_UPDATE_RECOMMENDED",
                path,
                "update the validator to check all rules in this newer minor version",
            )

    def _map_body(self, path: Path, root_map: Path) -> str:
        return parse_markdown(path).body

    def _section_headings(self, body: str) -> list[tuple[str, int, int]]:
        tokens = MARKDOWN.parse(body)
        headings: list[tuple[str, int, int]] = []
        for index, token in enumerate(tokens):
            if token.type != "heading_open" or token.tag != "h2" or not token.map:
                continue
            inline = tokens[index + 1] if index + 1 < len(tokens) else None
            title = inline.content.strip() if inline and inline.type == "inline" else ""
            headings.append((title, token.map[0], token.map[1]))
        return headings

    def _validate_map(self, path: Path, root_map: Path) -> None:
        try:
            parsed = parse_markdown(path)
            body = self._map_body(path, root_map)
        except (BKFInputError, OSError, UnicodeError) as exc:
            self.error("MAP_INVALID", path, str(exc))
            return
        self.parsed_markdown_files[path] = parsed

        if path != root_map:
            if "bkf_version" in parsed.frontmatter:
                self.error(
                    "NESTED_BUNDLE_REMOVED",
                    path,
                    "a nested MAP.md must not declare bkf_version: nested bundles were removed in format 0.3; "
                    "run `bkf upgrade <bundle-root>` to remove it"
                    + self._root_only_files_message(path.parent),
                )
            elif set(parsed.frontmatter) != {"description"}:
                self.error(
                    "MAP_FRONTMATTER",
                    path,
                    "nested MAP.md frontmatter must contain only description",
                )
            description = parsed.frontmatter.get("description")
            if not isinstance(description, str) or not description.strip():
                self.error(
                    "MAP_DESCRIPTION_MISSING",
                    path,
                    "map needs a non-empty string `description`",
                )
        description = parsed.frontmatter.get("description")
        if isinstance(description, str) and DESCRIPTION_REVIEW_RE.search(description):
            self.warning(
                "DESCRIPTION_REVIEW",
                path,
                "description says when to open the file (`open when` or `use when`); say what the file owns instead",
            )

        headings = self._section_headings(body)
        named = [title for title, _, _ in headings]
        known = [title for title in named if title in {"Task routes", "Member inventory", "Artifact references"}]
        if named.count("Member inventory") != 1:
            self.error("MAP_INVENTORY_HEADING", path, f"map must have exactly one `## Member inventory` section: {INVENTORY_REMEDY}")
        if any(known.count(title) > 1 for title in {"Task routes", "Artifact references"}):
            self.error("MAP_SECTION_DUPLICATE", path, "map has a section twice: keep one `## Task routes` and one `## Artifact references`")
        order = ["Task routes", "Member inventory", "Artifact references"]
        order_positions = [order.index(title) for title in known]
        if order_positions != sorted(order_positions):
            self.error("MAP_SECTION_ORDER", path, "put the map sections in this order: " + ", ".join(f"`## {title}`" for title in order))

        lines = body.splitlines()
        inventory_heading = next(
            (heading for heading in headings if heading[0] == "Member inventory"),
            None,
        )
        if inventory_heading is None:
            return

        starts = [i for i, line in enumerate(lines) if line == START_MARKER]
        ends = [i for i, line in enumerate(lines) if line == END_MARKER]
        heading_line = inventory_heading[1]
        if len(starts) != 1 or len(ends) != 1:
            self.error("MAP_MARKERS", path, f"map must have each inventory marker exactly once: {INVENTORY_REMEDY}")
            return
        start, end = starts[0], ends[0]
        if not (heading_line < start < end):
            self.error("MAP_MARKERS", path, f"inventory markers are misplaced or reversed: {INVENTORY_REMEDY}")
            return
        if any(line.strip() for line in lines[heading_line + 1 : start]):
            self.error("MAP_MARKERS", path, "inventory markers must directly follow the `## Member inventory` heading: move the text between them elsewhere")
            return

        actual = lines[start + 1 : end]
        try:
            expected = [
                "| What it is | Document |",
                "| --- | --- |",
                *(
                render_inventory_entry(self.root, entry)
                for entry in inventory_entries(self.root, path)
                ),
            ]
        except BKFInputError as exc:
            message = str(exc)
            missing_path = message.partition(": ")[0]
            reported = {f.path for f in self.findings if f.severity == "ERROR"}
            if missing_path in reported:
                return
            if "map needs a non-empty string `description`" in message:
                self.error(
                    "MAP_DESCRIPTION_MISSING",
                    self.root / missing_path,
                    "map needs a non-empty string `description`",
                )
            else:
                self.error("MAP_MEMBERSHIP", path, message)
            return
        if actual != expected:
            self.error(
                "MAP_INVENTORY_STALE",
                path,
                "member inventory does not match the documents and maps it covers: run `bkf inventory --write`",
            )

        for title, section_start, section_end in headings:
            if title == "Task routes":
                self._validate_task_routes(path, lines[section_end : self._next_heading_start(headings, section_start, len(lines))])
            elif title == "Artifact references":
                self._validate_artifact_references(path, body, section_start, self._next_heading_start(headings, section_start, len(lines)))

    def _validate_map_size(self, path: Path, root_map: Path) -> None:
        if path == root_map:
            return
        try:
            entries = inventory_entries(self.root, path)
            body = self._map_body(path, root_map)
        except (BKFInputError, OSError, UnicodeError):
            return
        size = len(entries)

        lines = body.splitlines()
        headings = self._section_headings(body)
        for title, start, end in headings:
            section_end = self._next_heading_start(headings, start, len(lines))
            if title == "Artifact references":
                tokens = MARKDOWN.parse("\n".join(lines[start:section_end]))
                size += sum(1 for token in tokens if token.type == "list_item_open")
            elif title == "Task routes":
                rows = [line for line in lines[end:section_end] if line.strip().startswith("|")]
                size += max(len(rows) - 2, 0)

        if size <= MAP_SIZE_LIMIT:
            self.warning(
                "MAP_TOO_SMALL",
                path,
                f"map covers {size} items (limit {MAP_SIZE_LIMIT}). Folders without a distinct navigation "
                "purpose use their nearest ancestor map. If that is obvious here, delete this MAP.md and let "
                "the parent map list its contents; if it is not obvious, ignore it.",
            )

    @staticmethod
    def _next_heading_start(
        headings: list[tuple[str, int, int]], current_start: int, default: int
    ) -> int:
        later = [start for _, start, _ in headings if start > current_start]
        return min(later) if later else default

    def _validate_task_routes(self, path: Path, section_lines: list[str]) -> None:
        content = [line.strip() for line in section_lines if line.strip()]
        rows = [line for line in content if line.startswith("|")]
        if len(rows) < 2:
            self.error("MAP_ROUTES_TABLE", path, "Task routes must be a Markdown table with the columns `Task` and `Start here`; without routes, delete the section")
            return

        header = self._table_cells(rows[0])
        separator = self._table_cells(rows[1])
        if header != ["Task", "Start here"] or len(separator) != 2 or any(
            re.fullmatch(r":?-{3,}:?", cell.replace(" ", "")) is None for cell in separator
        ):
            self.error("MAP_ROUTES_TABLE", path, "Task routes table must have exactly the columns `Task` and `Start here`")
            return
        if any(not line.startswith("|") for line in content):
            self.error("MAP_ROUTES_TABLE", path, "Task routes section may contain only its table: move the text above the section")
        for row in rows[2:]:
            cells = self._table_cells(row)
            if len(cells) != 2 or not cells[0]:
                self.error("MAP_ROUTES_ROW", path, "each Task routes row needs a task and a link to where it starts")
                continue
            destinations = self._link_destinations(cells[1])
            if len(destinations) != 1 or len(self._link_destinations(row)) != 1:
                self.error("MAP_ROUTES_ROW", path, "each route must contain exactly one link, in the `Start here` column")
            else:
                self._require_member_target(path, destinations[0], "route start")

    @staticmethod
    def _table_cells(row: str) -> list[str]:
        return [cell.strip() for cell in row.strip().strip("|").split("|")]

    @staticmethod
    def _flatten(tokens):
        for token in tokens:
            yield token
            if token.children:
                yield from Validator._flatten(token.children)

    def _validate_artifact_references(
        self, path: Path, body: str, start: int, end: int
    ) -> None:
        section = "\n".join(body.splitlines()[start:end])
        tokens = MARKDOWN.parse(section)
        list_items = [i for i, token in enumerate(tokens) if token.type == "list_item_open"]
        if not list_items:
            self.error("MAP_ARTIFACT_REFERENCES", path, "Artifact references must be list items such as `- [schema.sql](/db/schema.sql): when to open it`; without any, delete the section")
            return
        if len(list_items) > ARTIFACT_COUNT_LIMIT:
            self.warning(
                "MAP_ARTIFACT_COUNT", path,
                f"{len(list_items)} artifact references (limit {ARTIFACT_COUNT_LIMIT}): this is a listing of the folder. "
                "Keep the files a reader would not find by listing the folder or from the files that use them, "
                "and delete the rest without moving it elsewhere.",
            )
        long: list[str] = []
        tests: list[str] = []
        for index in list_items:
            depth = 0
            in_link = False
            explanation = ""
            destinations: list[str] = []
            for token in self._flatten(tokens[index:]):
                if token.type == "list_item_open":
                    depth += 1
                elif token.type == "list_item_close":
                    depth -= 1
                    if depth == 0:
                        break
                elif token.type == "link_open":
                    destination = token.attrGet("href")
                    if destination is not None:
                        destinations.append(destination)
                    in_link = True
                elif token.type == "link_close":
                    in_link = False
                elif token.type in {"softbreak", "hardbreak"}:
                    explanation += " "
                elif token.type in {"text", "code_inline"} and not in_link:
                    explanation += token.content
            if len(destinations) != 1:
                self.error("MAP_ARTIFACT_REFERENCES", path, "each artifact reference must contain exactly one link")
                continue
            self._require_scoped_nonmember_target(path, destinations[0])
            if len(explanation.strip(" —–-:")) > ARTIFACT_EXPLANATION_LIMIT:
                long.append(destinations[0])
            if TEST_FILE_RE.search(unquote(destinations[0]).rpartition("/")[2]):
                tests.append(destinations[0])
        self._warn_artifact_references(
            path, "MAP_ARTIFACT_LONG", long,
            f"explained in more than {ARTIFACT_EXPLANATION_LIMIT} characters. Say only when to open the file; "
            "do not move the rest elsewhere, the file already shows what it does.",
        )
        self._warn_artifact_references(
            path, "MAP_ARTIFACT_TEST", tests,
            "to a test file. Remove it: a test is found next to what it covers, or by running the suite.",
        )

    def _warn_artifact_references(self, path: Path, code: str, destinations: list[str], problem: str) -> None:
        if not destinations:
            return
        noun = "artifact reference" if len(destinations) == 1 else "artifact references"
        shown = ", ".join(destinations[:3]) + (", ..." if len(destinations) > 3 else "")
        self.warning(code, path, f"{len(destinations)} {noun} {problem} Found: {shown}")

    @staticmethod
    def _link_destinations(markdown: str) -> list[str]:
        destinations = []
        for token in Validator._flatten(MARKDOWN.parse(markdown)):
            if token.type == "link_open":
                destination = token.attrGet("href")
                if destination is not None:
                    destinations.append(destination)
        return destinations

    def _require_member_target(self, source: Path, destination: str, relation: str) -> None:
        try:
            parsed = urlsplit(destination)
        except ValueError as exc:
            self.error("MAP_ROUTE_TARGET", source, f"invalid {relation} URL: {exc}")
            return
        if parsed.scheme or parsed.netloc or not parsed.path.startswith("/"):
            self.error("MAP_ROUTE_TARGET", source, f"{relation} {destination} must be the path of a tracked document from the bundle root, starting with /")
            return
        target = self._resolve_internal_target(source, parsed.path)
        if target is not None and target not in self.member_documents:
            self.error("MAP_ROUTE_TARGET", source, f"{relation} {destination} is not a tracked document: link to the document where the task starts, not to a map or another kind of file")

    def _require_scoped_nonmember_target(self, source: Path, destination: str) -> None:
        try:
            parsed = urlsplit(destination)
        except ValueError as exc:
            self.error("MAP_ARTIFACT_TARGET", source, f"invalid artifact URL: {exc}")
            return
        if parsed.scheme or parsed.netloc or not parsed.path.startswith("/"):
            self.error("MAP_ARTIFACT_TARGET", source, f"artifact reference {destination} must be the path of a file from the bundle root, starting with /")
            return
        target = self._resolve_internal_target(source, parsed.path)
        if target is None:
            return
        if target in self.member_documents:
            self.error("MAP_ARTIFACT_TARGET", source, f"artifact reference {destination} is a tracked document, which the inventory already lists: remove it")
        scope = source.parent.resolve()
        if not target.is_relative_to(scope):
            self.error("MAP_ARTIFACT_TARGET", source, f"artifact reference {destination} is outside this map's folder: move it to the map that covers it")
            return
        for parent in target.parents:
            if parent == scope:
                break
            if parent != scope and (parent / MAP_NAME).is_file():
                self.error("MAP_ARTIFACT_TARGET", source, f"artifact reference {destination} belongs to a map below this one: move it to {MAP_NAME} in that folder")
                return

    def _discover_markdown_files(self) -> list[Path]:
        cache: dict[Path, bool] = {}
        return sorted(
            (
                path for path in self.root.rglob("*")
                if path.is_file() and path.suffix.lower() == ".md"
                and not is_notes_file(self.root, path)
                and not in_linked_worktree(self.root, path, cache)
            ),
            key=lambda path: path.relative_to(self.root).as_posix(),
        )

    def _validate_notes_files(self) -> None:
        for path in sorted(self.root.iterdir()):
            if not path.is_file() or not is_notes_file(self.root, path):
                continue
            try:
                frontmatter = parse_markdown(path).frontmatter
            except BKFInputError:
                continue
            if "bkf" in frontmatter:
                self.error(
                    "NOTES_TRACKED",
                    path,
                    "a notes file holds the user's private notes and must not carry a `bkf` field; "
                    "ask the user before editing it",
                )

    def _is_notes_target(self, target: Path) -> bool:
        return any(
            is_notes_file(self.root, self.root / name) and os.path.samefile(self.root / name, target)
            for name in os.listdir(self.root)
        )

    def _validate_documents(self) -> None:
        markdown_files = self.markdown_files
        for path in markdown_files:
            if path.name == MAP_NAME:
                continue
            if not path.resolve().is_relative_to(self.root):
                self.error("DOCUMENT_OUTSIDE_ROOT", path, "Markdown file resolves outside the bundle root: replace the symbolic link with a file, or remove it")
                continue
            if path == self.root / README_NAME:
                continue
            parsed = self._parse(path)
            if parsed is None:
                continue
            self.parsed_markdown_files[path] = parsed
            metadata = parsed.frontmatter
            try:
                tracked = tracking_state(metadata, path=path.relative_to(self.root).as_posix())
            except BKFInputError as exc:
                self.error("METADATA_TYPE", path, str(exc).split(": ", 1)[-1])
                continue
            if not tracked:
                for reserved, fields in (
                    ("AGENTS.md", "`bkf: document`, `description` and `tags`"),
                    ("feedback.md", "`bkf: feedback` and `description`"),
                    ("ideas.md", "`bkf: ideas` and `description`"),
                ):
                    if path == self.root / reserved:
                        self.error(
                            f"ROOT_{reserved.removesuffix('.md').upper()}_UNTRACKED",
                            path,
                            f"bundle-root {reserved} must be a tracked document: give it frontmatter with {fields}",
                        )
                continue

            profile = metadata.get("bkf")
            if path.name == "feedback.md" and not self._is_log_location(path):
                self.error("FEEDBACK_LOCATION", path, "feedback.md belongs at the bundle root or in a folder with a MAP.md")
            elif path.name == "feedback.md" and profile != "feedback":
                self.error("FEEDBACK_PROFILE", path, "feedback.md must use `bkf: feedback`")
            if profile == "feedback" and path.name != "feedback.md":
                self.error("FEEDBACK_PROFILE", path, "`bkf: feedback` is only for a file named feedback.md; use `bkf: document`")
            if path.name == "ideas.md" and not self._is_log_location(path):
                self.error("IDEAS_LOCATION", path, "ideas.md belongs at the bundle root or in a folder with a MAP.md")
            elif path.name == "ideas.md" and profile != "ideas":
                self.error("IDEAS_PROFILE", path, "ideas.md must use `bkf: ideas`")
            if profile == "ideas" and path.name != "ideas.md":
                self.error("IDEAS_PROFILE", path, "`bkf: ideas` is only for a file named ideas.md; use `bkf: document`")

            if path.name != "AGENTS.md":
                if not DOCUMENT_NAME_RE.fullmatch(path.name):
                    self.error("DOCUMENT_FILENAME", path, "rename the file with lowercase letters, digits and single hyphens, such as release-planning.md; `bkf mv` fixes its links")
            self.member_documents[path.resolve()] = parsed
            self._validate_metadata(path, metadata, profile if profile in PROFILE_FIELDS else "generic")
            description = metadata.get("description")
            if isinstance(description, str) and DESCRIPTION_REVIEW_RE.search(description):
                self.warning(
                    "DESCRIPTION_REVIEW",
                    path,
                    "description says when to open the file (`open when` or `use when`); say what the file owns instead",
                )
            if profile not in LOG_PROFILES:
                self._validate_navigation_map(path, parsed.body)
                self._navigation_sources.add(path.resolve())

    def _is_log_location(self, path: Path) -> bool:
        return path.parent == self.root or (path.parent / MAP_NAME).is_file()

    def _validate_agent_instructions_size(self) -> None:
        for path in self.markdown_files:
            if path.name not in AGENT_INSTRUCTION_NAMES:
                continue
            try:
                body = parse_markdown(path).body
            except (BKFInputError, OSError, UnicodeError):
                continue
            _, words = body_size(body)
            if words > AGENT_INSTRUCTION_WORD_LIMIT:
                self.warning(
                    "AGENT_INSTRUCTIONS_LONG",
                    path,
                    f"{path.name} is loaded into every session; its body has {words} words "
                    f"(limit {AGENT_INSTRUCTION_WORD_LIMIT}). Move rules that a hook or a script can check into "
                    "that hook or script, move detail into the document that owns it, and leave a pointer to it.",
                )

    def _validate_navigation_map(self, path: Path, body: str) -> None:
        has_map, problems = map_problems(body)
        if not has_map:
            if needs_navigation_map(body):
                line_count, word_count = body_size(body)
                self.warning(
                    "NAVIGATION_MAP_REVIEW",
                    path,
                    f"body has {line_count} lines and {word_count} words but lacks a `## Navigation map` table",
                )
            return
        for problem in problems:
            self.warning("NAVIGATION_MAP_STALE", path, problem)

    def _root_only_files_message(self, folder: Path) -> str:
        names = sorted(
            entry.name for entry in folder.iterdir()
            if entry.is_file() and (
                entry.name in {README_NAME, EXT_SCHEMA_NAME, TAG_VOCABULARY_NAME, SEARCH_CONFIG_NAME}
                or NOTES_NAME_RE.fullmatch(entry.name)
            )
        )
        if not names:
            return ""
        return (
            f". Merge these bundle-root files into the root by hand, because only the root may hold them: "
            f"{', '.join(names)}"
        )

    def _validate_metadata(self, path: Path, metadata: dict[str, object], profile: str) -> None:
        fields = PROFILE_FIELDS[profile] if profile in PROFILE_FIELDS else GENERIC_FIELDS
        if profile == "generic" and metadata.get("bkf") != "document":
            self.error("METADATA_PROFILE", path, "`bkf` must be `document`, or `feedback` or `ideas` in the file of that name")
        for field in sorted(fields - set(metadata)):
            self.error("METADATA_MISSING", path, f"missing required field `{field}`")
        for field in sorted(set(metadata) - fields - OPTIONAL_FIELDS.get(profile, set())):
            remedy = (
                f"remove it, or move it under `ext` and describe it in {EXT_SCHEMA_NAME}" if profile == "generic"
                else f"`bkf: {profile}` takes only {', '.join(f'`{name}`' for name in sorted(fields))}"
            )
            self.error("METADATA_UNKNOWN_FIELD", path, f"unknown field `{field}`: {remedy}")
        description = metadata.get("description")
        if "description" in fields and not isinstance(description, str):
            self.error("METADATA_DESCRIPTION", path, "`description` must be a string")
        if profile == "generic":
            tags = metadata.get("tags")
            if not isinstance(tags, list) or not tags or not all(
                isinstance(tag, str) and bool(tag.strip()) for tag in tags
            ):
                self.error("METADATA_TAGS", path, "`tags` must be a non-empty list of non-empty strings, such as `tags: [release, api]`")
            else:
                self._validate_tag_vocabulary(path, tags)
            if "ext" in metadata:
                self._validate_ext(path, metadata["ext"])

    def _validate_ext(self, path: Path, value: object) -> None:
        if not isinstance(value, dict):
            self.error("EXT_INVALID", path, "`ext` must be a mapping of field names to values")
            return
        validator = self._load_ext_validator(path)
        if validator is None:
            return
        for error in sorted(validator.iter_errors({"ext": value}), key=lambda item: list(map(str, item.absolute_path))):
            location = "/".join(str(part) for part in error.absolute_path) or "ext"
            self.error("EXT_INVALID", path, f"`{location}`: {error.message}")

    def _load_ext_validator(self, path: Path) -> Draft202012Validator | None:
        if self._ext_validator is not None:
            return self._ext_validator
        if self._ext_schema_reported:
            return None
        self._ext_schema_reported = True
        schema_path = self.root / EXT_SCHEMA_NAME
        if not schema_path.is_file():
            self.error("EXT_SCHEMA_MISSING", path, f"`ext` needs {EXT_SCHEMA_NAME} at the bundle root: add the schema that describes it, or remove `ext`")
            return None
        yaml = YAML(typ="safe")
        yaml.version = (1, 2)
        yaml.allow_duplicate_keys = False
        try:
            schema = yaml.load(schema_path.read_text(encoding="utf-8"))
            Draft202012Validator.check_schema(schema)
        except (OSError, UnicodeError, YAMLError, SchemaError) as exc:
            self.error("EXT_SCHEMA_INVALID", schema_path, f"cannot use {EXT_SCHEMA_NAME}: {exc}")
            return None
        if not isinstance(schema, dict) or "ext" not in schema.get("properties", {}):
            self.error(
                "EXT_SCHEMA_INVALID",
                schema_path,
                f"{EXT_SCHEMA_NAME} does not describe `ext`, so its rules reach no field: put the schema of the "
                "fields under `properties: {ext: ...}`",
            )
            return None
        self._ext_validator = Draft202012Validator(schema)
        return self._ext_validator

    def _validate_links(self, source: Path, markdown: str) -> None:
        if source in self._navigation_sources:
            markdown = self._neutralize_navigation_links(markdown)
        for token in self._flatten(MARKDOWN.parse(markdown)):
            if token.type == "link_open":
                destination = token.attrGet("href")
            elif token.type == "image":
                destination = token.attrGet("src")
            else:
                continue
            if destination is None:
                continue
            self._validate_destination(source, destination)

    @staticmethod
    def _neutralize_navigation_links(markdown: str) -> str:
        def blank(match: re.Match[str]) -> str:
            if not match.group(2).startswith("#"):
                return match.group(0)
            return f"[{match.group(1)}](#)"

        lines = markdown.splitlines(keepends=True)
        for number, _, _ in navigation_rows(markdown.splitlines()):
            parts = lines[number - 1].split("|")
            if len(parts) > 2:
                parts[2] = LINK.sub(blank, parts[2])
            lines[number - 1] = "|".join(parts)
        return "".join(lines)

    def _validate_destination(self, source: Path, destination: str) -> None:
        if (
            not destination
            or any(character.isspace() for character in destination)
            or PERCENT_ESCAPE_RE.search(destination)
        ):
            self.error(
                "LINK_INVALID",
                source,
                f"link destination `{destination}` is empty, or has a space (write %20) or a % that starts no percent-encoding",
            )
            return
        try:
            parsed = urlsplit(destination)
        except ValueError as exc:
            self.error("LINK_INVALID", source, f"invalid link destination {destination}: {exc}")
            return

        if parsed.scheme:
            if parsed.scheme in {"http", "https"}:
                try:
                    if not parsed.hostname:
                        raise ValueError("missing host")
                    _ = parsed.port
                except ValueError as exc:
                    self.error("LINK_INVALID", source, f"invalid web URL {destination}: {exc}")
            return
        if parsed.netloc:
            self.error("LINK_INVALID", source, f"link {destination} has no protocol: write it with https://")
            return
        if not parsed.path:
            if destination.startswith("#"):
                self._check_anchor(source, destination, source.resolve(), parsed.fragment)
                return
            self.error("LINK_INVALID", source, f"link {destination} names no file: write its path from the bundle root, starting with /")
            return
        if not parsed.path.startswith("/"):
            self.error("LINK_PATH", source, f"link {destination} is relative: write the path from the bundle root, starting with /")
            return
        target = self._resolve_internal_target(source, parsed.path)
        if target is None:
            return
        if self._is_notes_target(target):
            self.error("NOTES_LINKED", source, f"link {parsed.path} leads to the user's private notes: remove the link")
        else:
            self._check_anchor(source, destination, target, parsed.fragment)

    def _check_anchor(self, source: Path, destination: str, target: Path, fragment: str) -> None:
        if not fragment or target.suffix.lower() != ".md":
            return
        wanted = unicodedata.normalize("NFC", unquote(fragment))
        names = self._anchors(target)
        if names is None or wanted in names:
            return
        close = difflib.get_close_matches(wanted, sorted(names), n=3)
        hint = f"; closest: {', '.join(f'#{name}' for name in close)}" if close else ""
        self.error(
            "LINK_ANCHOR_MISSING",
            source,
            f"link {destination} names no heading or anchor `#{fragment}` in its target{hint}",
        )

    def _anchors(self, target: Path) -> frozenset[str] | None:
        if target not in self._anchor_cache:
            try:
                body = parse_markdown(target).body
            except BKFInputError:
                try:
                    body = read_text_preserving_newlines(target)
                except BKFInputError:
                    body = None
            self._anchor_cache[target] = None if body is None else frozenset(_anchor_names(body))
        return self._anchor_cache[target]

    def _resolve_internal_target(self, source: Path, target: str) -> Path | None:
        if not target.startswith("/") or PERCENT_ESCAPE_RE.search(target):
            self.error("LINK_PATH", source, f"link {target} must be a path from the bundle root, starting with /, with any % written as %25")
            return None
        if target.startswith("//") or any(
            character.isspace() or ord(character) > 127 for character in target
        ):
            self.error("LINK_PATH", source, f"link {target} must be one path from the bundle root, with spaces and accents percent-encoded (a space is %20)")
            return None
        try:
            decoded = unquote(target, encoding="utf-8", errors="strict")
        except UnicodeDecodeError:
            self.error("LINK_PATH", source, f"link {target} has percent-encoding that is not UTF-8")
            return None
        resolved = (self.root / decoded.lstrip("/")).resolve()
        if not resolved.is_relative_to(self.root):
            self.error("LINK_PATH", source, f"link {target} leads outside the bundle root")
            return None
        if resolved.is_dir():
            self.error("LINK_TARGET_MISSING", source, f"link {target} is a folder: link to a file in it, such as its {MAP_NAME}")
            return None
        if not resolved.is_file():
            self.error("LINK_TARGET_MISSING", source, f"link {target} leads to a file that does not exist; if it was moved, `bkf relink` repairs the links")
            return None
        return resolved


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bkf validate", description=__doc__)
    parser.add_argument("bundle_root", type=Path, nargs="?",
                        help="directory containing the root MAP.md (default: the bundle of the current folder)")
    return parser


def validate_one(root: Path, validator: Validator | None = None) -> int:
    if validator is None:
        validator = Validator(root)
        validator.validate()
    for finding in validator.findings:
        print(f"{finding.severity} {finding.code} {finding.path}: {finding.message}")
    if any(finding.code in WARNING_CODES for finding in validator.findings):
        print(GUIDANCE)

    errors = any(finding.severity == "ERROR" for finding in validator.findings)
    incomplete = any(
        finding.code == "VERSION_UNSUPPORTED" for finding in validator.findings
    )
    if errors:
        print("Result: NONCONFORMANT")
        return 1
    if incomplete:
        print("Result: INCOMPLETE — validator cannot assess the declared version fully")
        return 2
    print(f"Result: CONFORMANT with BKF {SUPPORTED_TEXT}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        root = current_bundle_root() if args.bundle_root is None else args.bundle_root.resolve()
    except BKFInputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not root.is_dir():
        print(f"error: bundle root is not a directory: {root}", file=sys.stderr)
        return 2

    return validate_one(root)


if __name__ == "__main__":
    raise SystemExit(main())
