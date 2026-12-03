"""Pick random 2026 (channel, ET-day) samples from the RC archive and write blank-label CSVs.

Usage: python scripts/label_days.py --n 20 --seed 7 [--history PATH] [--labels-dir DIR]

Labels go outside the repo (they contain message text). Only file names and counts are printed.
Label format (one per message, several joined by " | " in text order):
  entry:<UND> <short>/<long><C|P> <expiry_rule> <credit|->
  exit:<scope> <target>   target = <short>/<long><C|P> | <UND> <C|P> | -
  none | image
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
CHANNELS = ("2k", "rc", "optiont1")
ARCHIVE = Path.home() / "Documents/Personal_Projects/rc-archive"


def _et_day(raw: str):
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(ET).date()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--history", type=Path, default=ARCHIVE / "channels_full_history.json")
    ap.add_argument("--labels-dir", type=Path, default=ARCHIVE / "labels")
    args = ap.parse_args(argv)

    hist = json.loads(args.history.read_text())
    days: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for channel in CHANNELS:
        msgs = hist.get(channel, [])
        for m in msgs:
            d = _et_day(m["date"])
            if d.year == 2026:
                days[(channel, d.isoformat())].append(m)
    candidates = sorted(days)
    chosen = sorted(random.Random(args.seed).sample(candidates, min(args.n, len(candidates))))

    args.labels_dir.mkdir(parents=True, exist_ok=True)
    for channel, day in chosen:
        msgs = sorted(days[(channel, day)], key=lambda m: m["id"])
        path = args.labels_dir / f"{channel}_{day}.csv"
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["message_id", "text", "label"])
            for m in msgs:
                w.writerow([m["id"], m.get("text") or "", ""])
        print(f"{path.name}: {len(msgs)} messages")
    print(f"wrote {len(chosen)} day files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
