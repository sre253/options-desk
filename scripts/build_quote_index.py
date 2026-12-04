"""Build the quotes (symbol, seen_last) index on books.db once. Run it between 17:00 and 20:00 ET,
when the recorder is idle: `create index` holds the write lock for the whole build.

    sudo -u optionsdesk venv/bin/python scripts/build_quote_index.py [--db data/books.db] [--force]

It refuses unless free disk is at least 2x the db size (the index and the journal), and outside
17:00-20:00 ET unless --force. Prints the time taken.
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
import time
from datetime import datetime, time as dtime, timezone
from pathlib import Path

from desk.books.sim import ET
from desk.books.store import QUOTE_INDEX, QUOTE_INDEX_SQL

WINDOW = (dtime(17, 0), dtime(20, 0))


def main(argv=None, now=None) -> int:
    ap = argparse.ArgumentParser(prog="build_quote_index")
    ap.add_argument("--db", default="data/books.db")
    ap.add_argument("--force", action="store_true", help="run outside 17:00-20:00 ET")
    args = ap.parse_args(argv)
    db = Path(args.db)
    if not db.exists():
        print(f"no such db: {db}")
        return 2
    et = (now or datetime.now(timezone.utc)).astimezone(ET).time()
    if not (WINDOW[0] <= et < WINDOW[1]) and not args.force:
        print("outside 17:00-20:00 ET (the recorder may be writing); use --force to run anyway")
        return 2
    size = db.stat().st_size
    free = shutil.disk_usage(db.parent).free
    if free < 2 * size:
        print(f"not enough free disk: {free / 1e9:.2f} GB free, need {2 * size / 1e9:.2f} GB "
              f"(2x the db)")
        return 1
    conn = sqlite3.connect(str(db), timeout=60)
    try:
        t0 = time.monotonic()
        conn.execute(QUOTE_INDEX_SQL)
        conn.commit()
        took = time.monotonic() - t0
    finally:
        conn.close()
    print(f"index {QUOTE_INDEX} ready in {took:.1f}s (db {size / 1e9:.2f} GB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
