from __future__ import annotations

import dataclasses
import re
from collections.abc import Mapping

SECTION = "vault"
VERSION = 1
OFF = "off"
DEFAULT_AGE = "default"
NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
NAME_LENGTH = 20
IDENTITY_LENGTHS = range(4, 33)
RESERVED_FOLDERS = ("bkf", "recovery")
VALUE_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
STEERING_NAMES = ("PATH", "HOME", "SHELL", "ENV", "IFS", "NODE_OPTIONS")
STEERING_PREFIXES = ("BASH_", "LD_", "DYLD_", "PYTHON", "GIT_", "GITHUB_", "RUNNER_", "ACTIONS_", "BKF_")
PROJECT = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
DIGITS = re.compile(r"[0-9]{1,20}")
SUBJECT = re.compile(r"repo:[A-Za-z0-9_.@-]+/[A-Za-z0-9_.@-]+")
AGE_RECIPIENT = re.compile(r"age1[02-9ac-hj-np-z]{58}|age1pq1[02-9ac-hj-np-z]{1952}")


class SectionError(ValueError):
    pass


@dataclasses.dataclass(frozen=True)
class Environment:
    name: str
    releases: Mapping[str, tuple[str, ...]]
    rotation: str
    sealing_key: str | None

    @property
    def folders(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(folder for folders in self.releases.values() for folder in folders))


@dataclasses.dataclass(frozen=True)
class Vault:
    name: str
    project: str
    number: str
    repository_id: str
    subject: str
    environments: Mapping[str, Environment]
    max_age_days: Mapping[str, int | None]

    @property
    def recovery_secret(self) -> str:
        return f"{self.name}--recovery"

    def record_secret(self, environment: str) -> str:
        return f"{self.name}-{environment}--bkf"

    def folder_secret(self, environment: str, folder: str) -> str:
        return f"{self.name}-{environment}--{folder}"


def value_name_problem(name: object) -> str | None:
    if not isinstance(name, str) or not VALUE_NAME.fullmatch(name):
        return "is not a value's name: use capital letters, digits and _, starting with a letter, at most 64 characters"
    if name in STEERING_NAMES or name.startswith(STEERING_PREFIXES):
        return "would steer the programs that receive it: give the value another name"
    return None


def _refuse(where: str, problem: str) -> SectionError:
    return SectionError(f"bkf.json: {where} {problem}")


def _keys(entry: object, where: str, required: tuple[str, ...], optional: tuple[str, ...] = ()) -> dict:
    if not isinstance(entry, dict):
        raise _refuse(where, "must be an object")
    missing = [key for key in required if key not in entry]
    unknown = sorted(set(entry) - set(required) - set(optional))
    if missing or unknown:
        problem = f"lacks {', '.join(missing)}" if missing else f"has unknown keys {', '.join(unknown)}"
        raise _refuse(where, f"{problem}; its keys are {', '.join((*required, *optional))}")
    return entry


def _text(value: object, where: str, pattern: re.Pattern[str], shape: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise _refuse(where, f"must be {shape}")
    return value


def _name(value: object, where: str) -> str:
    if not isinstance(value, str) or not NAME.fullmatch(value) or len(value) > NAME_LENGTH:
        raise _refuse(where, f"must be lowercase letters and digits, joined by single hyphens, at most {NAME_LENGTH} characters")
    return value


def _named(entry: object, where: str, what: str) -> dict:
    if not isinstance(entry, dict) or not entry:
        raise _refuse(where, f"must be an object with at least one {what}")
    for key in entry:
        _name(key, f"{where}.{key}")
    return entry


def _folders(value: object, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise _refuse(where, "must be a list with at least one folder")
    for folder in value:
        if _name(folder, f"{where} folder {folder!r}") in RESERVED_FOLDERS:
            raise _refuse(f"{where} folder {folder!r}", "is a name bkf keeps for itself: choose another")
    if len(set(value)) != len(value):
        raise _refuse(where, "names a folder twice: keep each once")
    return tuple(value)


def _environment(name: str, entry: object) -> Environment:
    where = f"vault.environments.{name}"
    entry = _keys(entry, where, ("releases", "rotation"), ("sealing_key",))
    releases = _named(entry["releases"], f"{where}.releases", "release environment")
    sealing_key = None
    if "sealing_key" in entry:
        sealing_key = _text(entry["sealing_key"], f"{where}.sealing_key", AGE_RECIPIENT,
                            "the public half that the creating rotation printed (age1...); leave it out until then")
    return Environment(name, {release: _folders(folders, f"{where}.releases.{release}") for release, folders in releases.items()},
                       _name(entry["rotation"], f"{where}.rotation"), sealing_key)


def _max_age_days(entry: object, folders: set[str]) -> dict[str, int | None]:
    where = "vault.max_age_days"
    if not isinstance(entry, dict) or DEFAULT_AGE not in entry:
        raise _refuse(where, f'must be an object with "{DEFAULT_AGE}"')
    for key, days in entry.items():
        if key != DEFAULT_AGE:
            folder, _, name = key.partition("/")
            if folder not in folders:
                raise _refuse(f"{where}.{key}", "must be <folder>/<NAME>, with a folder that a release reads")
            if problem := value_name_problem(name):
                raise _refuse(f"{where}.{key}", problem)
        if days is not None and (type(days) is not int or days < 1):
            raise _refuse(f"{where}.{key}", "must be a whole number of days, or null for a value that is not rotated")
    return dict(entry)


def _release_places(environments: Mapping[str, Environment]) -> list[tuple[str, str]]:
    places = []
    for environment in environments.values():
        where = f"vault.environments.{environment.name}"
        places += [(release, f"{where}.releases.{release}") for release in environment.releases]
        places.append((environment.rotation, f"{where}.rotation"))
    return places


def _check_identities(vault_name: str, environments: Mapping[str, Environment]) -> None:
    claimed: dict[str, str] = {}
    for release, place in _release_places(environments):
        if release in claimed:
            raise _refuse(place, f"names the release environment {release}, already used by {claimed[release]}: "
                          "each belongs to one place")
        if len(f"{vault_name}-{release}") not in IDENTITY_LENGTHS:
            raise _refuse(place, f"makes the identity {vault_name}-{release}, which must have {IDENTITY_LENGTHS.start} to "
                          f"{IDENTITY_LENGTHS.stop - 1} characters")
        claimed[release] = place


def _declared_releases(content: dict) -> set[str]:
    release = content.get("release")
    environments = release.get("environments") if isinstance(release, dict) else None
    return set(environments) if isinstance(environments, dict) else set()


def parse_section(entry: object) -> Vault:
    entry = _keys(entry, SECTION, ("version", "name", "google", "repository_id", "subject", "environments", "max_age_days"))
    if type(entry["version"]) is not int or entry["version"] != VERSION:
        raise _refuse("vault.version", f"must be {VERSION}")
    name = _name(entry["name"], "vault.name")
    google = _keys(entry["google"], "vault.google", ("project", "number"))
    environments = {key: _environment(key, value)
                    for key, value in _named(entry["environments"], "vault.environments", "environment").items()}
    _check_identities(name, environments)
    return Vault(
        name=name,
        project=_text(google["project"], "vault.google.project", PROJECT, "a Google project id"),
        number=_text(google["number"], "vault.google.number", DIGITS, "the Google project number, as a string of digits"),
        repository_id=_text(entry["repository_id"], "vault.repository_id", DIGITS, "GitHub's repository id, as a string of digits"),
        subject=_text(entry["subject"], "vault.subject", SUBJECT,
                      "the sub_claim_prefix GitHub answers, repo:<owner>/<name>"),
        environments=environments,
        max_age_days=_max_age_days(entry["max_age_days"],
                                   {folder for environment in environments.values() for folder in environment.folders}),
    )


def parse(content: object) -> Vault | None:
    if not isinstance(content, dict) or SECTION not in content:
        return None
    entry = content[SECTION]
    if isinstance(entry, dict) and OFF in entry:
        reason = entry[OFF]
        if set(entry) != {OFF} or not isinstance(reason, str) or not reason.strip():
            raise _refuse(SECTION, 'must be {"off": "<reason>"} with a non-empty reason')
        return None
    vault = parse_section(entry)
    declared = _declared_releases(content)
    for release, place in _release_places(vault.environments):
        if release not in declared:
            raise _refuse(place, f"names {release}, which is not in release.environments: declare it there")
    return vault
