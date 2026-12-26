from __future__ import annotations

import argparse
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import bkf_help
import bkf_plan
import insights_notes
import insights_report
import insights_repeats
import insights_signals
import insights_store
from insights_area import Scope, Window

TOP = 10


def _positive(text: str) -> int:
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError("give 1 or more")
    return number


def _sources(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", type=Path, default=Path.home() / ".claude",
                        help="the Claude Code folder to read (default: ~/.claude)")
    parser.add_argument("--codex-root", type=Path, default=Path.home() / ".codex",
                        help="the Codex folder to read (default: ~/.codex)")
    parser.add_argument("--plan-runs", type=Path, default=bkf_plan.runs_dir(os.environ),
                        help="the folder of plan runs whose units are kept (default: ~/.plan-runs)")
    parser.add_argument("--db", type=Path)


def _window(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--days", type=_positive, default=7,
                        help="length of the window that ends now; the one just before it is shown beside (default: 7)")
    parser.add_argument("--exclude", action="append", default=[], metavar="TEXT",
                        help="leave out the projects whose path contains this; may be repeated")
    parser.add_argument("--top", type=_positive, default=TOP, help=f"length of each list (default: {TOP})")


def build_parser() -> bkf_help.GroupParser:
    names = [area.name for area in insights_report.AREAS]
    parser = bkf_help.GroupParser(
        prog="bkf insights",
        description="Turn Claude Code and Codex sessions, units and checks into evidence of how the harness is doing.",
        epilog="areas:\n" + "\n".join(f"  {area.name:<14}{area.question}" for area in insights_report.AREAS))
    sub = parser.add_subparsers(dest="action", required=True)
    run = sub.add_parser("run", help="ingest, signals, repeats and the page over all areas, in that order")
    _sources(run)
    _window(run)
    report = sub.add_parser(
        "report", help="print and save one short page over all areas, or one area in depth, from what the archive holds")
    report.add_argument("area", nargs="?", choices=names, metavar="AREA", help=", ".join(names))
    report.add_argument("--db", type=Path)
    _window(report)
    for kind, summary in ((insights_notes.DECISION, "keep what the user decided about an area"),
                          (insights_notes.FOLLOWUP, "keep what must be looked at again in an area")):
        note = sub.add_parser(kind, help=summary)
        note.add_argument("area", choices=names, metavar="AREA", help=", ".join(names))
        note.add_argument("text", metavar="TEXT")
        note.add_argument("--db", type=Path)
        if kind == insights_notes.FOLLOWUP:
            note.add_argument("--on", type=date.fromisoformat, metavar="YYYY-MM-DD", help="the day it is due")
    done = sub.add_parser("done", help="close a follow-up; the reports show its ID")
    done.add_argument("id", type=int, metavar="ID")
    done.add_argument("--db", type=Path)
    flagged = sub.add_parser("flagged", help="list the sessions with the most signals")
    flagged.add_argument("--db", type=Path)
    flagged.add_argument("--project")
    flagged.add_argument("--days", type=_positive)
    flagged.add_argument("--top", type=int, default=20)
    ingest = sub.add_parser("ingest", help="read transcripts, typed prompts, units and check history into the archive")
    _sources(ingest)
    signals = sub.add_parser("signals", help="compute the failure signals of every session, replacing the last run")
    signals.add_argument("--db", type=Path)
    repeats = sub.add_parser("repeats", help="group the typed prompts that say the same thing across sessions")
    repeats.add_argument("--db", type=Path)
    repeats.add_argument("--threshold", type=float, default=0.80)
    repeats.add_argument("--min-sessions", type=int, default=3,
                         help="keep the groups found in at least this many sessions (default: 3)")
    return parser


def _report(con, db_path, args, now, area=None) -> None:
    window = Window(now - timedelta(days=args.days), now)
    scope = Scope(con, window, window.just_before(), tuple(args.exclude), args.top)
    text, path = insights_report.write(scope, db_path, area)
    print(f"{text}\n{path}")


def _act(con, db_path, args, now) -> None:
    if args.action == "ingest":
        insights_store.ingest(con, args.root, args.codex_root, args.plan_runs)
    elif args.action == "signals":
        print(f"signal scores written {insights_signals.compute(con)}")
    elif args.action == "flagged":
        since = Window(now - timedelta(days=args.days), now).stamps[0] if args.days else ""
        for row in insights_signals.flagged(con, args.project, since, top=args.top):
            print(insights_signals.format_flagged(row))
    elif args.action == "repeats":
        insights_repeats.cluster(con, args.threshold, args.min_sessions)
    elif args.action == "report":
        _report(con, db_path, args, now, insights_report.area_named(args.area) if args.area else None)
    elif args.action == insights_notes.DECISION:
        insights_notes.add(con, args.action, args.area, args.text, now)
        print(f"decision kept in {args.area}")
    elif args.action == insights_notes.FOLLOWUP:
        number = insights_notes.add(con, args.action, args.area, args.text, now, args.on)
        print(f"follow-up {number} kept in {args.area}; close it with bkf insights done {number}")
    elif args.action == "done":
        print(f"closed: {insights_notes.close(con, args.id, now).text}")
    elif args.action == "run":
        insights_store.ingest(con, args.root, args.codex_root, args.plan_runs)
        print(f"signal scores written {insights_signals.compute(con)}")
        insights_repeats.cluster(con)
        print()
        _report(con, db_path, args, now)


def main(argv=None):
    args = build_parser().parse_args(argv)
    db_path = args.db if args.db is not None else insights_store.default_db_path()
    con = insights_store.connect(db_path)
    try:
        _act(con, db_path, args, datetime.now(timezone.utc))
    except insights_notes.NoteError as error:
        print(f"bkf insights: {error}", file=sys.stderr)
        return 1
    finally:
        con.close()
    return 0
