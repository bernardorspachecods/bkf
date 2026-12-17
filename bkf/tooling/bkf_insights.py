from __future__ import annotations

import argparse
from pathlib import Path

import insights_store


def main(argv=None):
    parser = argparse.ArgumentParser(prog="bkf insights")
    sub = parser.add_subparsers(dest="action", required=True)
    ingest = sub.add_parser("ingest")
    ingest.add_argument("--root", type=Path, default=Path.home() / ".claude")
    ingest.add_argument("--db", type=Path)
    args = parser.parse_args(argv)
    con = insights_store.connect(args.db)
    try:
        insights_store.ingest(con, args.root)
    finally:
        con.close()
    return 0
