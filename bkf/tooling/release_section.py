from __future__ import annotations

import dataclasses
import re
from collections.abc import Mapping

import bkf_common
import vault_section

SECTION = "release"
VERSIONS = (1, 2, 3)
AFTER_VERSION = 2
OPERATIONS_VERSION = 3
RELEASE = "release"
ROLLBACK = "rollback"
HOTFIX = "hotfix"
STATUS = "status"
OPERATION = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*")
OPERATION_LENGTH = 30
RESERVED_OPERATIONS = (RELEASE, STATUS)


@dataclasses.dataclass(frozen=True)
class Declaration:
    run: str | None = None
    after: str | None = None
    off: str | None = None
    problem: str | None = None
    operations: Mapping[str, str | None] = dataclasses.field(default_factory=dict)
    refuses: tuple[str, ...] = ()


def is_operation_name(name: str) -> bool:
    return (len(name) <= OPERATION_LENGTH and bool(OPERATION.fullmatch(name))
            and name not in RESERVED_OPERATIONS)


def _command(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _after(environments: dict, environment: str, version: int) -> tuple[str | None, str | None]:
    entry = environments[environment]
    if "after" not in entry:
        return None, None
    if version < AFTER_VERSION:
        return None, (f"bkf.json declares environments.{environment}.after, which needs release.version {AFTER_VERSION}: "
                      f"set release.version to {AFTER_VERSION}")
    target = entry["after"]
    if not isinstance(target, str) or target == environment or target not in environments:
        return None, f"environments.{environment}.after must name another environment of release.environments: fix it in bkf.json"
    return target, None


def _operation(where: str, name: str, value: object) -> tuple[str | None, str | None]:
    if not is_operation_name(name):
        return None, (f"{where} has a name bkf does not take: use lowercase letters and digits joined by single hyphens, "
                      f"starting with a letter, at most {OPERATION_LENGTH} characters, other than "
                      f"{' or '.join(RESERVED_OPERATIONS)}; rename it in bkf.json")
    if name == HOTFIX:
        refuses = value.get("refuses") if isinstance(value, dict) and set(value) == {"refuses"} else None
        if not isinstance(refuses, list) or not all(isinstance(prefix, str) and prefix for prefix in refuses):
            return None, (f'{where} must be exactly {{"refuses": [<path prefix>, ...]}}, a list that may be empty: '
                          "fix it in bkf.json")
        return None, None
    run = _command(value.get("run")) if isinstance(value, dict) and set(value) == {"run"} else None
    if run is None:
        return None, f'{where} must be exactly {{"run": "<command>"}}: fix it in bkf.json'
    return run, None


def _is_rotation(content: dict, environment: str) -> bool:
    vault = vault_section.parse(content)
    return vault is not None and any(entry.rotation == environment for entry in vault.environments.values())


def _operations(content: dict, environment: str, entry: dict, version: int) -> tuple[dict[str, str | None], str | None]:
    if "operations" not in entry:
        return {}, None
    where = f"environments.{environment}.operations"
    if version < OPERATIONS_VERSION:
        return {}, (f"bkf.json declares {where}, which needs release.version {OPERATIONS_VERSION}: "
                    f"set release.version to {OPERATIONS_VERSION}")
    declared = entry["operations"]
    if not isinstance(declared, dict):
        return {}, f"{where} must be an object of operations: fix it in bkf.json"
    try:
        if _is_rotation(content, environment):
            return {}, (f"{environment} is a rotation of the vault, which has no operations: take {where} out of bkf.json")
    except vault_section.SectionError as error:
        return {}, f"{error}; fix it"
    operations: dict[str, str | None] = {}
    for name, value in declared.items():
        operations[name], problem = _operation(f"{where}.{name}", name, value)
        if problem is not None:
            return {}, problem
    return operations, None


def parse(content: object, environment: str) -> Declaration:
    if not isinstance(content, dict):
        return Declaration()
    reason = bkf_common.off_reason(content, SECTION)
    if reason is not None:
        return Declaration(off=reason)
    release = content.get(SECTION)
    if not isinstance(release, dict) or type(release.get("version")) is not int or release["version"] not in VERSIONS:
        return Declaration()
    environments = release.get("environments")
    entry = environments.get(environment) if isinstance(environments, dict) else None
    if not isinstance(entry, dict):
        return Declaration()
    after, after_problem = _after(environments, environment, release["version"])
    operations, operations_problem = _operations(content, environment, entry, release["version"])
    refuses = tuple(entry["operations"][HOTFIX]["refuses"]) if HOTFIX in operations else ()
    return Declaration(run=_command(entry.get("run")), after=after, problem=after_problem or operations_problem,
                       operations=operations, refuses=refuses)
