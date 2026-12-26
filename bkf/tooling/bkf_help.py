from __future__ import annotations

import argparse
import textwrap


WIDTH = 100


class GroupParser(argparse.ArgumentParser):
    def __init__(self, *args, without_subcommand: argparse.ArgumentParser | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.without_subcommand = without_subcommand

    def format_help(self) -> str:
        subcommands = next((a for a in self._actions if isinstance(a, argparse._SubParsersAction)), None)
        if subcommands is None:
            return super().format_help()
        return group_help(self, subcommands)


def _call(parser: argparse.ArgumentParser) -> str:
    return " ".join(parser.format_usage().split()).removeprefix("usage: ").replace(" [-h]", "")


def _options(parser: argparse.ArgumentParser) -> list[argparse.Action]:
    return [action for action in parser._actions
            if action.option_strings and action.dest != "help" and action.help != argparse.SUPPRESS]


def _has_more(parser: argparse.ArgumentParser, summary: str) -> bool:
    return bool(_options(parser)) or parser.description not in (None, summary)


def group_help(group: GroupParser, subcommands: argparse._SubParsersAction) -> str:
    without_subcommand = group.without_subcommand
    if without_subcommand is not None:
        usage = _call(without_subcommand)
    elif not subcommands.required:
        usage = group.prog
    elif len(subcommands.choices) == 1:
        usage = _call(next(iter(subcommands.choices.values())))
    else:
        usage = f"{group.prog} <subcommand> [arguments]"
    blocks = [f"usage: {usage}"]
    description = (without_subcommand or group).description
    if description:
        blocks.append(textwrap.fill(" ".join(description.split()), WIDTH, break_on_hyphens=False))
    if without_subcommand is not None and _options(without_subcommand):
        formatter = without_subcommand._get_formatter()
        formatter.start_section("options")
        formatter.add_arguments(_options(without_subcommand))
        formatter.end_section()
        blocks.append(formatter.format_help().rstrip())
    summaries = {choice.dest: choice.help for choice in subcommands._choices_actions}
    entries = ["subcommands:"]
    for name, parser in subcommands.choices.items():
        entries.append(f"  {_call(parser)}")
        entries.append(textwrap.fill(summaries[name], WIDTH, initial_indent="      ", subsequent_indent="      ",
                                     break_on_hyphens=False))
    blocks.append("\n".join(entries))
    if group.epilog:
        blocks.append(group.epilog.rstrip())
    if any(_has_more(parser, summaries[name]) for name, parser in subcommands.choices.items()):
        blocks.append(f"Run '{group.prog} <subcommand> --help' for what its options do.")
    return "\n\n".join(blocks) + "\n"
