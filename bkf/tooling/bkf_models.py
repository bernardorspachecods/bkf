"""Show or change the models agents use by default: the coordinator's and one for each level of unit difficulty.

With no action it prints the state. While it is `on`, agents use the models without asking; while it is `ask`, they
propose models and wait for the user. Its file can also be edited by hand: one `<name>: <model> <effort>` line each,
under a line `ask` when agents must ask. A plan already running keeps following the file in both states. A unit or
coordinator opened from inside Claude Code never runs on a stronger Claude model than that session: a stronger one is
lowered to the session's.
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import agent_models
import bkf_help

COORDINATOR = "coordinator"
LEVELS = ("hardest", "hard", "medium", "mechanical")
NAMES = (COORDINATOR, *LEVELS)
ASK = "ask"

Choice = tuple[str, str]


class ModelsError(Exception):
    pass


@dataclass(frozen=True)
class Defaults:
    on: bool
    choices: dict[str, Choice]

    def agreed(self, name: str) -> Choice:
        choice = self.choices.get(name)
        if choice is None:
            raise ModelsError(f"bkf models has no model for {name}: ask the user, "
                              f"then record it with bkf models set {name} <model> <effort>")
        return choice

    def default(self, name: str) -> Choice | None:
        return self.choices[name] if self.on else None


def checked(name: str, model: str, effort: str) -> Choice:
    if name not in NAMES:
        raise ModelsError(f"unknown name {name!r}: use one of {', '.join(NAMES)}")
    problem = agent_models.claude_problem(model, effort)
    if problem is not None:
        raise ModelsError(f"{name}: {problem}")
    return model, effort


def require_all(choices: dict[str, Choice]) -> None:
    missing = [name for name in NAMES if name not in choices]
    if missing:
        raise ModelsError(f"no model for {', '.join(missing)}: add each with bkf models set <name> <model> <effort>")


def changed(defaults: Defaults, words: list[str]) -> Defaults:
    if len(words) % 3:
        raise ModelsError("set takes <name> <model> <effort>, repeated for each name to change")
    choices = dict(defaults.choices)
    for index in range(0, len(words), 3):
        name, model, effort = words[index:index + 3]
        choices[name] = checked(name, model, effort)
    require_all(choices)
    return Defaults(True, choices)


def report(defaults: Defaults, path: Path) -> str:
    if defaults.on:
        state = "on: use these without asking; a model the user names for a task wins, up to this session's"
    elif defaults.choices:
        state = "ask: propose a model and effort and wait for the user; the last ones used were"
    else:
        state = "ask: propose a model and effort and wait for the user; none are set"
    lines = [state, *(f"  {name}: {' '.join(defaults.choices[name])}" for name in NAMES if name in defaults.choices)]
    return "\n".join([*lines, f"file: {path}"]) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = bkf_help.GroupParser(prog="bkf models", description=__doc__)
    actions = parser.add_subparsers(dest="action")
    setter = actions.add_parser(
        "set", help="change the models named, keep the others, and turn the defaults on",
        description="Change the models named, keep the others, and turn the defaults on. "
                    f"Names: {', '.join(NAMES)}. Example: bkf models set hard opus high medium sonnet high")
    setter.add_argument("words", nargs="+", metavar="NAME MODEL EFFORT")
    actions.add_parser("on", help="use the models already set without asking")
    actions.add_parser(ASK, help="keep the models set but make agents ask the user")
    return parser


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    import bkf_settings

    args = build_parser().parse_args(argv)
    path = bkf_settings.config_path(os.environ if environ is None else environ)
    try:
        settings = bkf_settings.read(path)
        defaults = settings.models
        if args.action is not None:
            if args.action == "set":
                defaults = changed(defaults, args.words)
            elif args.action == "on":
                defaults = changed(defaults, [])
            else:
                defaults = Defaults(False, defaults.choices)
            bkf_settings.write(path, dataclasses.replace(settings, models=defaults))
    except (ModelsError, bkf_settings.SettingsError, OSError) as error:
        print(f"bkf models: {error}", file=sys.stderr)
        return 1
    sys.stdout.write(report(defaults, path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
