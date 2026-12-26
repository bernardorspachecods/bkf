"""Show or change the pace of delegated work, for every session on this machine.

fast: a wave's gate holds the next integration, never a launch. A session launches every unit that can start while the
gate runs, and a unit launched alone gets a worktree when the checkout is in use. It finishes sooner and uses more,
because a red gate can cost work already started.

steady: wait for each gate before the next wave. It is slower and cheaper. This is the pace when none is set.

With no pace it prints the one in use. A change reaches every running session at its next step.
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import sys
from collections.abc import Mapping
from pathlib import Path

import bkf_settings

MEANINGS = {
    bkf_settings.Pace.FAST: "a wave's gate holds the next integration, never a launch: launch every unit that can start "
                            "while it runs; faster and with more usage, because a red gate can cost work already "
                            "started",
    bkf_settings.Pace.STEADY: "wait for each gate before the next wave; slower and cheaper",
}


def report(pace: bkf_settings.Pace, path: Path) -> str:
    return f"{pace.value}: {MEANINGS[pace]}\nfile: {path}\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bkf pace", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pace", nargs="?", choices=[pace.value for pace in bkf_settings.Pace],
                        help="the pace to set")
    return parser


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    path = bkf_settings.config_path(os.environ if environ is None else environ)
    try:
        settings = bkf_settings.read(path)
        if args.pace is not None:
            settings = dataclasses.replace(settings, pace_line=bkf_settings.Pace(args.pace))
            bkf_settings.write(path, settings)
    except (bkf_settings.SettingsError, OSError) as error:
        print(f"bkf pace: {error}", file=sys.stderr)
        return 1
    sys.stdout.write(report(settings.pace, path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
