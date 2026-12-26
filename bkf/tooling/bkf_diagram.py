from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import subprocess
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

import bkf_open
import bkf_store
import check_plan
from bkf_common import DIAGRAM_NAME


VERSION = 1
ID_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
APP_LENGTH = 40
ABOUT_LENGTH = 160
ROLE_LENGTH = 24
COLUMN_LENGTH = 32
NAME_LENGTH = 28
DOES_LENGTH = 95
SAYS_LENGTH = 60
STORY_LENGTH = 45
MOST_COLUMNS = 5
MOST_FEATURES = 30
MOST_STORIES = 5
STEPS = (2, 6)
DATA_MARK = "/*DATA*/"
PAGE = Path(__file__).with_name("diagram_page.html")

EXAMPLE = """\
{
  "version": 1,
  "app": "Pantry",
  "about": "A shared shopping list. One person plans the week and the other shops.",
  "roles": {"planner": "Who plans", "shopper": "Who shops"},
  "covers": ["lib/features/*"],
  "plumbing": ["lib/features/shared"],
  "columns": [
    {"name": "What people do", "features": [
      {"id": "meals", "name": "Meals", "roles": ["planner"], "does": "Picks what to cook on each day of the week.", "code": ["lib/features/meals"]},
      {"id": "stock", "name": "Cupboard", "does": "What is already at home, and how much of it.", "code": ["lib/features/stock"]}
    ]},
    {"name": "Where it shows", "features": [
      {"id": "list", "name": "Shopping list", "roles": ["planner", "shopper"], "does": "What to buy, ticked off in the shop.", "code": ["lib/features/list", "server/list.ts"]}
    ]}
  ],
  "base": {"name": "Under everything above", "features": [
    {"id": "home", "name": "Household", "does": "Who shares the list, and how they join.", "code": ["lib/features/household"]}
  ]},
  "links": [
    {"from": "meals", "to": "list", "says": "adds what the week needs", "at": "lib/features/meals/plan.dart"},
    {"from": "stock", "to": "list", "says": "takes off what is already at home", "at": "server/list.ts"},
    {"from": "list", "to": "stock", "says": "puts what was bought in the cupboard", "at": "lib/features/list/tick.dart"}
  ],
  "stories": [
    {"name": "They cook something new", "steps": [["meals", "list"], ["list", "stock"]]}
  ]
}
"""

EPILOG = f"""\
Run this when the user asks to see the features of an app. The page is built from {DIAGRAM_NAME} at the
repository root, which agents write and keep; bkf validate reports the same problems.
Exit status: 0 no problem; 1 the file is out of date, and the page is written and opened all the same;
2 the file is missing or cannot be drawn, and no page is written.

The format (an unknown key is a problem; lengths are in characters):
  version    {VERSION}
  app        the app's name, up to {APP_LENGTH}
  about      one or two sentences, up to {ABOUT_LENGTH}
  roles      optional; id to the name on its button, up to {ROLE_LENGTH}
  covers     optional list of folder patterns (* is one level, ** any depth); every folder one matches must
             be in the code of a feature, itself or a folder above it, or in plumbing
  plumbing   optional list of folders that are no feature
  columns    1 to {MOST_COLUMNS}, each with name (up to {COLUMN_LENGTH}) and features (at least one; up to {MOST_FEATURES} over all columns);
             the order in the file is the order on the screen
  a feature  id (a-z, 0-9 and -, unique in the file), name (up to {NAME_LENGTH}), does (up to {DOES_LENGTH}),
             code (at least one file or folder), and optional roles (ids of roles)
  base       optional, one object like a column: what every feature rests on, drawn in a strip below with
             no lines; its features take no roles
  links      each with from and to (two different features of the columns, never of base), says (up to {SAYS_LENGTH})
             and at (the file where it happens); one link per from-to pair
  stories    optional, up to {MOST_STORIES}, each with name (up to {STORY_LENGTH}) and steps, {STEPS[0]} to {STEPS[1]} pairs [from, to], each an
             existing link
Paths start at the repository root, with /. A path exists when git sees it: tracked, or untracked and not
ignored, in the same upper and lower case.

What no check can judge:
- A feature is something the people who use the app would name, not a module. Between 10 and 20 is a good
  diagram; join features before going past that.
- Columns tell a story from left to right. What touches everything goes in base, or its lines hide the others.
- Never derive the links from imports: write one only when a person using the app would notice it if it broke.
  Open the code before writing it, and point at to the file where it happens.
- says is in the user's words and reads after the arrow: Meals → Shopping list, adds what the week needs.
  name is what the app calls it.
- 3 to 5 stories, each something that really happens to a person.
- The step of bkf.json that runs bkf validate must declare inputs that cover the code named in the file, or
  a moved folder is not noticed.
- After a change: correct only the lines it made false, then run bkf validate.

Example:
{EXAMPLE}"""


class DiagramError(Exception):
    def __init__(self, message: str, status: int = 2) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Checked:
    data: dict | None
    undrawable: tuple[str, ...] = ()
    outdated: tuple[str, ...] = ()


def check(text: str, files: Iterable[str]) -> Checked:
    try:
        data = json.loads(text)
    except ValueError as exc:
        return Checked(None, undrawable=(f"is not JSON: {exc}; correct it there",))
    undrawable = _Shape().read(data)
    if undrawable:
        return Checked(None, undrawable=tuple(undrawable))
    return Checked(data, outdated=tuple(_outdated(data, set(files))))


def _link_name(start: object, end: object) -> str:
    return f"{start} → {end}"


def _where(place: str, name: object) -> str:
    return f"{place} ({name})" if isinstance(name, str) and name else place


class _Shape:
    def __init__(self) -> None:
        self.problems: list[str] = []
        self.ids: dict[str, str] = {}

    def add(self, where: str, problem: str) -> None:
        self.problems.append(f"{where}: {problem}")

    def read(self, data: object) -> list[str]:
        required = ("version", "app", "about", "columns", "links")
        if not self.keys("the file", data, required, ("roles", "covers", "plumbing", "base", "stories")):
            return self.problems
        version = data.get("version", VERSION)
        if type(version) is not int or version != VERSION:
            self.add("version", f"must be {VERSION}: write \"version\": {VERSION}")
        self.text("app", data, "app", APP_LENGTH)
        self.text("about", data, "about", ABOUT_LENGTH)
        roles = self.roles(data)
        for key in ("covers", "plumbing"):
            self.paths(key, data, key)
        on_board = self.columns(data, roles)
        in_base = self.features("base", data["base"], None) if "base" in data else set()
        links = self.links(data, on_board, in_base)
        self.stories(data, links)
        return self.problems

    def keys(self, where: str, value: object, required: tuple[str, ...], optional: tuple[str, ...] = ()) -> bool:
        allowed = ", ".join((*required, *optional))
        if not isinstance(value, dict):
            self.add(where, f"must be an object with {allowed}")
            return False
        for key in value:
            if key not in required and key not in optional:
                self.add(where, f"has an unknown key {key!r}: remove it; the keys are {allowed}")
        for key in required:
            if key not in value:
                self.add(where, f"has no {key}: add it")
        return True

    def text(self, where: str, section: dict, key: str, limit: int) -> None:
        if key not in section:
            return
        value = section[key]
        if not isinstance(value, str) or not value.strip():
            self.add(where, f"must be a text of 1 to {limit} characters: write it")
        elif len(value) > limit:
            self.add(where, f"has {len(value)} characters: cut it to {limit}")

    def items(self, where: str, section: dict, key: str, least: int = 0, most: int | None = None) -> list | None:
        if key not in section:
            return None
        value = section[key]
        if not isinstance(value, list):
            self.add(where, "must be a list")
            return None
        if len(value) < least:
            self.add(where, f"has {len(value)} entries: write at least {least}")
        if most is not None and len(value) > most:
            self.add(where, f"has {len(value)} entries: keep at most {most}")
        return value

    def path(self, where: str, value: object) -> None:
        if not isinstance(value, str) or not value.strip():
            self.add(where, "must be a path from the repository root: write it")
        elif (value.startswith("/") or "\\" in value or value.split("/")[0] in (".", "..")
              or posixpath.normpath(value) != value):
            self.add(where, f"{value} must start at the repository root, with / between names and no leading /, "
                            "no . or .. and no / at the end: rewrite it that way")

    def paths(self, where: str, section: dict, key: str, least: int = 0) -> None:
        for at, path in enumerate(self.items(where, section, key, least) or []):
            self.path(f"{where}[{at}]", path)

    def roles(self, data: dict) -> set[str] | None:
        roles = data.get("roles", {})
        if not isinstance(roles, dict):
            self.add("roles", "must be an object from each role's id to the name on its button")
            return None
        for role in roles:
            self.text(f"roles.{role}", roles, role, ROLE_LENGTH)
        return set(roles)

    def columns(self, data: dict, roles: set[str] | None) -> set[str] | None:
        columns = self.items("columns", data, "columns", 1, MOST_COLUMNS)
        if columns is None:
            return None
        found: set[str] = set()
        for at, column in enumerate(columns):
            found |= self.features(f"columns[{at}]", column, roles, takes_roles=True)
        total = sum(len(column["features"]) for column in columns
                    if isinstance(column, dict) and isinstance(column.get("features"), list))
        if total > MOST_FEATURES:
            self.add("columns", f"hold {total} features: join some, down to at most {MOST_FEATURES}")
        return found

    def features(self, where: str, column: object, roles: set[str] | None, takes_roles: bool = False) -> set[str]:
        if not self.keys(where, column, ("name", "features")):
            return set()
        self.text(f"{where}.name", column, "name", COLUMN_LENGTH)
        found = set()
        for at, feature in enumerate(self.items(f"{where}.features", column, "features", 1) or []):
            name = self.feature(f"{where}.features[{at}]", feature, roles, takes_roles)
            if name is not None:
                found.add(name)
        return found

    def feature(self, place: str, feature: object, roles: set[str] | None, takes_roles: bool) -> str | None:
        optional = ("roles",) if takes_roles else ()
        name = feature.get("id") if isinstance(feature, dict) else None
        where = _where(place, name)
        if not self.keys(where, feature, ("id", "name", "does", "code"), optional):
            return None
        if "id" in feature:
            if not isinstance(name, str) or not ID_RE.fullmatch(name):
                self.add(f"{place}.id", f"{name!r} must hold only a-z, 0-9 and -, and not start with -: rename it")
            elif name in self.ids:
                self.add(where, f"repeats the id of {self.ids[name]}: rename one")
            else:
                self.ids[name] = place
        self.text(f"{where}.name", feature, "name", NAME_LENGTH)
        self.text(f"{where}.does", feature, "does", DOES_LENGTH)
        self.paths(f"{where}.code", feature, "code", 1)
        if takes_roles:
            for role in self.items(f"{where}.roles", feature, "roles") or []:
                if not isinstance(role, str) or (roles is not None and role not in roles):
                    self.add(f"{where}.roles", f"{role!r} is not in roles: correct the id or add it there")
        return name if isinstance(name, str) else None

    def links(self, data: dict, on_board: set[str] | None, in_base: set[str]) -> set[tuple[str, str]] | None:
        links = self.items("links", data, "links")
        if links is None:
            return None
        pairs: dict[tuple[str, str], str] = {}
        for at, link in enumerate(links):
            place = f"links[{at}]"
            ends = [link.get(key) for key in ("from", "to")] if isinstance(link, dict) else []
            named = len(ends) == 2 and all(isinstance(end, str) for end in ends)
            where = f"{place} ({_link_name(*ends)})" if named else place
            if not self.keys(where, link, ("from", "to", "says", "at")):
                continue
            for key in ("from", "to"):
                if key in link:
                    self.end(f"{where}.{key}", link[key], on_board, in_base)
            if named:
                pair = (ends[0], ends[1])
                if ends[0] == ends[1]:
                    self.add(where, "goes from a feature to itself: point it to another one or remove it")
                if pair in pairs:
                    self.add(where, f"repeats {pairs[pair]}: join the two in one link")
                pairs.setdefault(pair, place)
            self.text(f"{where}.says", link, "says", SAYS_LENGTH)
            if "at" in link:
                self.path(f"{where}.at", link["at"])
        return set(pairs)

    def end(self, where: str, end: object, on_board: set[str] | None, in_base: set[str]) -> None:
        if not isinstance(end, str):
            self.add(where, "must be the id of a feature in columns: write it")
        elif on_board is None or end in on_board:
            return
        elif end in in_base:
            self.add(where, f"{end} is in base, which takes no links: remove the link, or move the feature to a column")
        else:
            self.add(where, f"{end} is not a feature in columns: correct the id or add the feature")

    def stories(self, data: dict, links: set[tuple[str, str]] | None) -> None:
        for at, story in enumerate(self.items("stories", data, "stories", 0, MOST_STORIES) or []):
            where = _where(f"stories[{at}]", story.get("name") if isinstance(story, dict) else None)
            if not self.keys(where, story, ("name", "steps")):
                continue
            self.text(f"{where}.name", story, "name", STORY_LENGTH)
            for number, step in enumerate(self.items(f"{where}.steps", story, "steps", *STEPS) or []):
                place = f"{where}.steps[{number}]"
                if not isinstance(step, list) or len(step) != 2 or not all(isinstance(end, str) for end in step):
                    self.add(place, "must be a pair [from, to] of feature ids: write it so")
                elif links is not None and tuple(step) not in links:
                    self.add(place, f"{_link_name(*step)} is not a link: correct the step or add the link")


def _placed_features(data: dict) -> Iterator[tuple[str, dict]]:
    groups = [(f"columns[{at}]", column) for at, column in enumerate(data["columns"])]
    if "base" in data:
        groups.append(("base", data["base"]))
    for group, column in groups:
        for at, feature in enumerate(column["features"]):
            yield _where(f"{group}.features[{at}]", feature["id"]), feature


class _Seen:
    def __init__(self, files: set[str]) -> None:
        self.folders = {path[:at] for path in files for at, letter in enumerate(path) if letter == "/"}
        self.files = {path for path in files if not path.endswith("/")}
        self._by_lower_case = {path.casefold(): path for path in (*self.folders, *self.files)}

    def gone(self, path: str) -> str | None:
        if path in self.files or path in self.folders:
            return None
        other = self._by_lower_case.get(path.casefold())
        return f"git sees nothing at {path}" + (f", but it sees {other}" if other else "")


def _inside(path: str, folders: set[str]) -> bool:
    return any(path == folder or path.startswith(folder + "/") for folder in folders)


def _outdated(data: dict, files: set[str]) -> Iterator[str]:
    seen = _Seen(files)
    placed = list(_placed_features(data))
    for where, feature in placed:
        for path in feature["code"]:
            if gone := seen.gone(path):
                yield f"{where}.code: {gone}: point it to where the code went, or remove it"
    for at, link in enumerate(data["links"]):
        where = f"links[{at}] ({_link_name(link['from'], link['to'])}).at"
        if gone := seen.gone(link["at"]):
            yield f"{where}: {gone}: point it to where this happens now, or remove the link"
        elif link["at"] in seen.folders:
            yield f"{where}: {link['at']} is a folder: point it to the file where this happens"
    plumbing = data.get("plumbing", [])
    for at, path in enumerate(plumbing):
        if gone := seen.gone(path):
            yield f"plumbing[{at}]: {gone}: point it to where the folder went, or remove it"
        elif path not in seen.folders:
            yield f"plumbing[{at}]: {path} is a file: name a folder, or remove it"
    claimed = {path for _, feature in placed for path in feature["code"]} | set(plumbing)
    missing: dict[str, str] = {}
    for at, pattern in enumerate(data.get("covers", [])):
        covered = sorted(folder for folder in seen.folders if check_plan.matches(pattern, folder))
        if not covered:
            yield f"covers[{at}]: {pattern} matches no folder: point it to where the folders went, or remove it"
        for folder in covered:
            if not _inside(folder, claimed):
                missing.setdefault(folder, f"covers[{at}]")
    for folder, where in missing.items():
        yield (f"{where}: {folder} is on no feature: add it to the code of one, draw a new feature, "
               "or list it in plumbing")


def _git_files(root: Path, *which: str) -> set[str]:
    try:
        result = subprocess.run(["git", "-C", str(root), "ls-files", "-z", *which], capture_output=True, check=False)
    except OSError as exc:
        raise DiagramError(f"cannot run git to list the files of {root}: {exc}") from None
    if result.returncode != 0:
        detail = " ".join(os.fsdecode(result.stderr).split())
        raise DiagramError(f"git cannot list the files of {root}: {detail}")
    return {os.fsdecode(name) for name in result.stdout.split(b"\0") if name}


def inspect(root: Path) -> Checked | None:
    path = root / DIAGRAM_NAME
    if not os.path.lexists(path):
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return Checked(None, undrawable=(f"cannot be read: {exc}; write it as a UTF-8 file",))
    files = _git_files(root, "--cached", "--others", "--exclude-standard") - _git_files(root, "--deleted")
    return check(text, files)


def page(data: dict) -> str:
    return PAGE.read_text(encoding="utf-8").replace(DATA_MARK, json.dumps(data).replace("<", "\\u003c"))


def _write(root: Path, data: dict) -> Path:
    path = bkf_store.store_dir(os.environ).absolute() / "diagram" / f"{bkf_store.repo_key(str(root))}.html"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        bkf_store.write_atomic(path, page(data))
    except OSError as exc:
        raise DiagramError(f"cannot write {path}: {exc.strerror}; set BKF_STATE_DIR to a folder you can write") from None
    return path


def _run(no_browser: bool) -> int:
    checkout = bkf_store.checkout_root(Path.cwd())
    if checkout is None:
        raise DiagramError("not inside a git repository")
    root = Path(checkout)
    checked = inspect(root)
    if checked is None:
        raise DiagramError(f"no {DIAGRAM_NAME} in {root}: write it as bkf help diagram says")
    for problem in (*checked.undrawable, *checked.outdated):
        print(f"{DIAGRAM_NAME}: {problem}", file=sys.stderr)
    if checked.data is None:
        raise DiagramError(f"no page written: {DIAGRAM_NAME} cannot be drawn until this is corrected (bkf help diagram)")
    path = _write(root, checked.data)
    print(f"page: {path}", flush=True)
    if not no_browser:
        bkf_open.open_browser(path.as_uri(), "bkf diagram")
    return 1 if checked.outdated else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bkf diagram",
        description=f"Draw the features of the app and how they connect, from {DIAGRAM_NAME}, and open the page.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--no-browser", action="store_true", help="write the page without opening the browser")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code)
    try:
        return _run(args.no_browser)
    except DiagramError as exc:
        print(f"bkf diagram: {exc}", file=sys.stderr)
        return exc.status


if __name__ == "__main__":
    raise SystemExit(main())
