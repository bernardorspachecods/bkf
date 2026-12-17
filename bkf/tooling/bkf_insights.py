from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

import insights_report
import insights_repeats
import insights_signals
import insights_store


def main(argv=None):
    parser = argparse.ArgumentParser(prog="bkf insights")
    sub = parser.add_subparsers(dest="action", required=True)
    ingest = sub.add_parser("ingest")
    ingest.add_argument("--root", type=Path, default=Path.home() / ".claude")
    ingest.add_argument("--codex-root", type=Path, default=Path.home() / ".codex")
    ingest.add_argument("--db", type=Path)
    signals = sub.add_parser("signals")
    signals.add_argument("--db", type=Path)
    flagged = sub.add_parser("flagged")
    flagged.add_argument("--db", type=Path)
    flagged.add_argument("--project")
    flagged.add_argument("--days", type=int)
    flagged.add_argument("--top", type=int, default=20)
    repeats = sub.add_parser("repeats")
    repeats.add_argument("--db", type=Path)
    repeats.add_argument("--threshold", type=float, default=0.80)
    repeats.add_argument("--min-sessions", type=int, default=3)
    report = sub.add_parser("report")
    report.add_argument("--db", type=Path)
    report.add_argument("--days", type=int, default=90)
    report.add_argument("--split", type=date.fromisoformat)
    report.add_argument("--exclude", action="append", default=[])
    report.add_argument("--top", type=int, default=30)
    report.add_argument("--min-sessions", type=int, default=5)
    run = sub.add_parser("run")
    run.add_argument("--root", type=Path, default=Path.home() / ".claude")
    run.add_argument("--codex-root", type=Path, default=Path.home() / ".codex")
    run.add_argument("--db", type=Path)
    run.add_argument("--split", type=date.fromisoformat)
    run.add_argument("--exclude", action="append", default=[])
    run.add_argument("--min-sessions", type=int, default=5)
    args = parser.parse_args(argv)
    db_path = args.db if args.db is not None else insights_store.default_db_path()
    con = insights_store.connect(db_path)
    try:
        if args.action == "ingest":
            insights_store.ingest(con, args.root, args.codex_root)
        elif args.action == "signals":
            print(f"signal scores written {insights_signals.compute(con)}")
        elif args.action == "flagged":
            for row in insights_signals.flagged(con, args.project, args.days, args.top):
                print(insights_signals.format_flagged(row))
        elif args.action == "repeats":
            insights_repeats.cluster(con, args.threshold, args.min_sessions)
        elif args.action == "report":
            print(insights_report.write(
                con, db_path, days=args.days, split=args.split, exclude=args.exclude, top=args.top,
                min_sessions=args.min_sessions))
        elif args.action == "run":
            insights_store.ingest(con, args.root, args.codex_root)
            print(f"signal scores written {insights_signals.compute(con)}")
            insights_repeats.cluster(con)
            print(insights_report.write(con, db_path, split=args.split, exclude=args.exclude,
                min_sessions=args.min_sessions))
    finally:
        con.close()
    return 0
