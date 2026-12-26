"""Check the skill packages under agent-skills/skills/ without writing anything."""

from __future__ import annotations

import argparse
from pathlib import Path

from skill_packages import validate_repository


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bkf skills", description=__doc__)
    parser.add_argument("root", nargs="?", type=Path, default=Path.cwd(), help="repository root")
    parser.add_argument("--check", action="store_true", help="check the packages (default)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = validate_repository(args.root)
    print(f"status: {report['status']}")
    print(f"packages: {report['summary']['packages']}")
    print(f"issues: {report['summary']['issues']}")
    for finding in report["issues"]:
        location = f":{finding['line']}" if finding["line"] else ""
        print(f"{finding['severity'].upper()} {finding['code']} {finding['path']}{location} — {finding['explanation']}")
    return 0 if report["status"] == "valid" else 1


if __name__ == "__main__":
    raise SystemExit(main())
