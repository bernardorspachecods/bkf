from __future__ import annotations

import dataclasses
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import bkf_common
from bkf_common import DECLARATION_NAME

SECTION = "security"
SECTION_VERSION = 1
SECTION_KEYS = {"version", "local", "public", "accepted"}
ACCEPTED_KEYS = {"rule", "path", "subject", "reason"}


class SecurityError(Exception):
    pass


@dataclasses.dataclass(frozen=True, order=True)
class Finding:
    rule: str
    path: str
    subject: str
    message: str = dataclasses.field(compare=False)
    fix: str = dataclasses.field(compare=False)


@dataclasses.dataclass(frozen=True)
class Accepted:
    rule: str
    path: str
    subject: str | None
    reason: str

    def covers(self, finding: Finding) -> bool:
        return (self.rule, self.path) == (finding.rule, finding.path) and self.subject in (None, finding.subject)


@dataclasses.dataclass(frozen=True)
class Settings:
    local: frozenset[str] = frozenset()
    public: frozenset[str] = frozenset()
    accepted: tuple[Accepted, ...] = ()

    def allows(self, finding: Finding) -> bool:
        return any(entry.covers(finding) for entry in self.accepted)


def _names(section: dict[str, Any], key: str) -> frozenset[str]:
    value = section.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise SecurityError(f"{DECLARATION_NAME}: {SECTION}.{key} must be a list of variable names")
    return frozenset(value)


def _accepted(entry: Any) -> Accepted:
    texts = isinstance(entry, dict) and all(isinstance(value, str) and value.strip() for value in entry.values())
    if not texts or set(entry) - ACCEPTED_KEYS or not {"rule", "path", "reason"} <= set(entry):
        raise SecurityError(f"{DECLARATION_NAME}: each entry of {SECTION}.accepted holds rule, path and reason, and "
                            "subject when only one finding of that rule in that file is accepted")
    return Accepted(entry["rule"], entry["path"], entry.get("subject"), entry["reason"])


def settings(root: Path) -> Settings:
    try:
        content = json.loads((root / DECLARATION_NAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Settings()
    except ValueError as error:
        raise SecurityError(f"{DECLARATION_NAME} is not valid JSON: {error}") from None
    if not isinstance(content, dict):
        section = None
    else:
        try:
            section = bkf_common.section(content, SECTION)
        except ValueError as error:
            raise SecurityError(str(error)) from None
    if section is None:
        return Settings()
    if not isinstance(section, dict) or section.get("version") != SECTION_VERSION:
        raise SecurityError(f"{DECLARATION_NAME}: {SECTION}.version must be {SECTION_VERSION}")
    unknown = sorted(set(section) - SECTION_KEYS)
    if unknown:
        raise SecurityError(f"{DECLARATION_NAME}: {SECTION} has unknown keys: {', '.join(unknown)}")
    local, public = _names(section, "local"), _names(section, "public")
    if local & public:
        raise SecurityError(f"{DECLARATION_NAME}: {SECTION} declares these both local and public: "
                            f"{', '.join(sorted(local & public))}")
    accepted = section.get("accepted", [])
    if not isinstance(accepted, list):
        raise SecurityError(f"{DECLARATION_NAME}: {SECTION}.accepted must be a list")
    return Settings(local, public, tuple(_accepted(entry) for entry in accepted))


def run(command: list[str], cwd: Path, *, ok: tuple[int, ...] = (0,), text: str | None = None,
        environ: dict[str, str] | None = None, timeout: float = 600, errors: re.Pattern[str] | None = None) -> str:
    try:
        result = subprocess.run(
            command, cwd=cwd, input=text if text is not None else "", capture_output=True, text=True, check=False,
            errors="surrogateescape", env=environ, timeout=timeout,
        )
    except FileNotFoundError:
        raise SecurityError(f"{command[0]} is not installed") from None
    except subprocess.TimeoutExpired:
        raise SecurityError(f"{command[0]} took over {timeout:.0f} seconds") from None
    if result.returncode not in ok or errors is not None and errors.search(result.stderr):
        raise SecurityError(f"{' '.join(command[:2])} failed with exit {result.returncode}: {result.stderr.strip()[-800:]}")
    return result.stdout


def git(root: Path, *arguments: str, ok: tuple[int, ...] = (0,), text: str | None = None) -> str:
    return run(["git", "-C", str(root), *arguments], root, ok=ok, text=text)
