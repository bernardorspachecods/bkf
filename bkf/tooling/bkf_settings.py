from __future__ import annotations

import enum
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import bkf_models
import bkf_store

PACE = "pace"


class SettingsError(Exception):
    pass


class Pace(enum.Enum):
    FAST = "fast"
    STEADY = "steady"


@dataclass(frozen=True)
class Settings:
    models: bkf_models.Defaults
    pace_line: Pace | None = None

    @property
    def pace(self) -> Pace:
        return self.pace_line or Pace.STEADY


def config_path(environ: Mapping[str, str]) -> Path:
    folder = environ.get("XDG_CONFIG_HOME")
    return (Path(folder) if folder else Path(environ.get("HOME") or Path.home()) / ".config") / "bkf" / "settings"


def _not_a_line(line: str) -> SettingsError:
    paces = " or ".join(f"{PACE}: {pace.value}" for pace in Pace)
    return SettingsError(f"the line {line!r} is not <name>: <model> <effort> "
                         f"(name: {', '.join(bkf_models.NAMES)}), nor {bkf_models.ASK}, nor {paces}")


def parse(text: str) -> Settings:
    ask = False
    pace = None
    choices: dict[str, bkf_models.Choice] = {}
    for line in (line.strip() for line in text.splitlines()):
        if not line:
            continue
        if line == bkf_models.ASK:
            ask = True
            continue
        name, colon, value = line.partition(":")
        words = value.split()
        if colon and name == PACE:
            if pace is not None:
                raise SettingsError(f"{PACE} has two lines: keep one")
            try:
                pace = Pace(" ".join(words))
            except ValueError:
                raise _not_a_line(line) from None
            continue
        if not colon or len(words) != 2 or name not in bkf_models.NAMES:
            raise _not_a_line(line)
        if name in choices:
            raise SettingsError(f"{name} has two lines: keep one")
        choices[name] = bkf_models.checked(name, *words)
    on = bool(choices) and not ask
    if on:
        bkf_models.require_all(choices)
    return Settings(bkf_models.Defaults(on, choices), pace)


def read(path: Path) -> Settings:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Settings(bkf_models.Defaults(False, {}))
    try:
        return parse(text)
    except (SettingsError, bkf_models.ModelsError) as error:
        raise SettingsError(f"{path}: {error}") from error


def _text(settings: Settings) -> str:
    models = settings.models
    lines = [] if models.on else [bkf_models.ASK]
    lines += [f"{name}: {' '.join(models.choices[name])}" for name in bkf_models.NAMES if name in models.choices]
    if settings.pace_line is not None:
        lines.append(f"{PACE}: {settings.pace_line.value}")
    return "".join(f"{line}\n" for line in lines)


def write(path: Path, settings: Settings) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    bkf_store.write_atomic(path, _text(settings))


def pace(environ: Mapping[str, str]) -> Pace:
    return read(config_path(environ)).pace
