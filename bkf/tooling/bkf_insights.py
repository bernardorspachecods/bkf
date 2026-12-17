from __future__ import annotations

import argparse
from pathlib import Path

import insights_repeats
import insights_signals
import insights_store


def main(argv=None):
    parser = argparse.ArgumentParser(prog="bkf insights")
    sub = parser.add_subparsers(dest="action", required=True)
    ingest = sub.add_parser("ingest")
    ingest.add_argument("--root", type=Path, default=Path.home() / ".claude")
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
    args = parser.parse_args(argv)
    con = insights_store.connect(args.db)
    try:
        if args.action == "ingest":
            insights_store.ingest(con, args.root)
        elif args.action == "signals":
            print(f"signal scores written {insights_signals.compute(con)}")
        elif args.action == "flagged":
            for row in insights_signals.flagged(con, args.project, args.days, args.top):
                print(insights_signals.format_flagged(row))
        elif args.action == "repeats":
            insights_repeats.cluster(con, args.threshold, args.min_sessions)
    finally:
        con.close()
    return 0
