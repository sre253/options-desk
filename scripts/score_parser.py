"""Score desk.alerts_rc.parse against hand labels from scripts/label_days.py.

Usage: python scripts/score_parser.py [--labels-dir DIR] [--parser regex|llm|agree]
       [--model MODEL] [--cache PATH]

--parser llm scores desk.alerts_llm alone; --parser agree scores desk.alerts_agree (only alerts
the regex parser and the LLM both produced). Both need ANTHROPIC_API_KEY in the environment.

Prints counts and percentages only, never message text. Bar: <=2% false entries,
<=5% missed entries, >=95% exits linked.
"""
from __future__ import annotations

import argparse
import csv
import os
import re
from collections import Counter
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from desk.alerts_rc import EntryAlert, ExitAlert, parse  # noqa: E402

ARCHIVE = Path.home() / "Documents/Personal_Projects/rc-archive"
_STRIKES = re.compile(r"^(\d+(?:\.\d+)?)/(\d+(?:\.\d+)?)([CP])$")


class LabelError(ValueError):
    """Malformed label; message names file and message_id only, never text."""


def _entry_label(body: str):
    und, strikes, rule, credit = body.split()  # exactly 4 tokens
    m = _STRIKES.match(strikes)
    cr = None if credit == "-" else float(credit)
    return (und.upper(), float(m.group(1)), float(m.group(2)), m.group(3), rule.lower(), cr)


def _entry_matches(lab, e: EntryAlert) -> bool:
    und, short, long_, right, rule, cr = lab
    if (e.underlying, e.short, e.long, e.right, e.expiry_rule) != (und, short, long_, right, rule):
        return False
    if cr is None or e.credit is None:
        return cr is None and e.credit is None
    return abs(cr - e.credit) <= 0.005


def _exit_label(body: str):
    parts = body.split()
    scope, target = parts[0], parts[1:]
    if scope not in ("strikes", "underlying_side", "generic"):
        raise ValueError("unknown scope")
    if scope == "strikes":
        m = _STRIKES.match(target[0])
        return (scope, float(m.group(1)), float(m.group(2)), m.group(3))
    if scope == "underlying_side":
        return (scope, target[0].upper(), target[1].upper())
    return (scope,)


def _exit_matches(lab, x: ExitAlert) -> bool:
    if x.scope != lab[0]:
        return False
    if lab[0] == "strikes":
        return (x.short, x.long, x.right) == lab[1:]
    if lab[0] == "underlying_side":
        return (x.underlying, x.right) == lab[1:]
    return True


def score(rows, parse_fn=parse) -> dict:
    r = dict(matched=0, missed=0, false=0, duplicates=0, parsed_entries=0, labelled_entries=0,
             exits_labelled=0, exits_linked=0, images=0, unlabelled=0)
    for row in rows:
        label = (row.get("label") or "").strip()
        if not label:
            r["unlabelled"] += 1
            continue
        if label == "image":
            r["images"] += 1
            continue
        ent_labs, exit_labs = [], []
        for part in (p.strip() for p in label.split("|")):
            kind, _, body = part.partition(":")
            try:
                if kind == "entry":
                    ent_labs.append(_entry_label(body))
                elif kind == "exit":
                    exit_labs.append(_exit_label(body))
                elif part != "none":
                    raise ValueError("unknown label kind")
            except (ValueError, IndexError, AttributeError) as e:
                raise LabelError(
                    f"{row.get('_file', '?')} message_id {row.get('message_id', '?')}: "
                    f"malformed label ({type(e).__name__})") from None
        parsed = parse_fn(row.get("text") or "")
        entries = [a for a in parsed if isinstance(a, EntryAlert)]
        exits = [a for a in parsed if isinstance(a, ExitAlert)]
        r["parsed_entries"] += len(entries)
        r["labelled_entries"] += len(ent_labs)
        left = list(entries)
        for lab in ent_labs:
            hit = next((e for e in left if _entry_matches(lab, e)), None)
            if hit is None:
                r["missed"] += 1
            else:
                left.remove(hit)
                r["matched"] += 1
        r["false"] += len(left)
        if len(entries) > len(ent_labs):
            r["duplicates"] += 1
        left_x = list(exits)
        for lab in exit_labs:
            r["exits_labelled"] += 1
            hit = next((x for x in left_x if _exit_matches(lab, x)), None)
            if hit is not None:
                left_x.remove(hit)
                r["exits_linked"] += 1
    return r


def _pct(a, b):
    return 0.0 if b == 0 else 100.0 * a / b


def _llm_parse_fn(mode: str, ext, reasons: Counter):
    from desk.alerts_agree import parse_agreed

    if mode == "llm":
        return lambda text: ext(text)[0]

    def fn(text):
        alerts, why = parse_agreed(text, llm=ext)
        reasons.update(why)
        return alerts
    return fn


def main(argv=None, client=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--labels-dir", type=Path, default=ARCHIVE / "labels")
    ap.add_argument("--parser", choices=("regex", "llm", "agree"), default="regex")
    ap.add_argument("--model", default=None)
    ap.add_argument("--cache", type=Path, default=None)
    ap.add_argument("--max-cost", type=float, default=5.0,
                    help="USD; stop before the estimated model spend could pass this (default 5)")
    args = ap.parse_args(argv)
    ext = None
    reasons: Counter = Counter()
    parse_fn = parse
    if args.parser != "regex":
        if not os.environ.get("ANTHROPIC_API_KEY"):
            print(f"ERROR: --parser {args.parser} needs ANTHROPIC_API_KEY set in the environment",
                  file=sys.stderr)
            return 2
        from desk.alerts_llm import DEFAULT_MODEL, PRICES, Extractor
        model = args.model or DEFAULT_MODEL
        if model not in PRICES:
            print(f"ERROR: no price for model {model}; --max-cost cannot be enforced", file=sys.stderr)
            return 2
        if client is None:
            import anthropic
            client = anthropic.Anthropic()
        ext = Extractor(client=client, model=model, cache_path=args.cache, max_cost=args.max_cost)
        parse_fn = _llm_parse_fn(args.parser, ext, reasons)
    rows = []
    for p in sorted(args.labels_dir.glob("*.csv")):
        with open(p, newline="") as f:
            for row in csv.DictReader(f):
                row["_file"] = p.name
                rows.append(row)
    try:
        r = score(rows, parse_fn=parse_fn)
    except LabelError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    except Exception as e:
        from desk.alerts_llm import BudgetExceeded
        if not isinstance(e, BudgetExceeded):
            raise
        print(f"STOPPED by --max-cost: {e}", file=sys.stderr)
        _print_llm(args.parser, ext, reasons)
        return 2
    false_p = _pct(r["false"], r["parsed_entries"])
    miss_p = _pct(r["missed"], r["labelled_entries"])
    has_exits = r["exits_labelled"] > 0
    exit_p = _pct(r["exits_linked"], r["exits_labelled"])
    print(f"unlabelled: {r['unlabelled']}")
    print(f"images: {r['images']}")
    print(f"entries labelled: {r['labelled_entries']}  parsed: {r['parsed_entries']}  matched: {r['matched']}")
    print(f"false entries: {r['false']} ({false_p:.1f}% of parsed)")
    print(f"missed entries: {r['missed']} ({miss_p:.1f}% of labelled)")
    print(f"duplicate bookings: {r['duplicates']}")
    if has_exits:
        print(f"exits linked: {r['exits_linked']}/{r['exits_labelled']} ({exit_p:.1f}%)")
    else:
        print("exits linked: N/A (no exits labelled)")
    if ext is not None:
        _print_llm(args.parser, ext, reasons)
    llm_bad = ext is not None and _llm_fail_pct(ext) > MAX_LLM_FAILED_PCT
    if not rows or r["unlabelled"] > 0 or r["labelled_entries"] == 0 or llm_bad:
        print("INCOMPLETE")
        return 2
    ok = false_p <= 2 and miss_p <= 5 and (exit_p >= 95 or not has_exits)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


MAX_LLM_FAILED_PCT = 2.0    # more failed rows than this and the score is INCOMPLETE


def _llm_fail_pct(ext) -> float:
    """llm_failed as a % of rows sent to the model (answered from the cache or a call)."""
    failed = ext.statuses.get("llm_failed", 0)
    return _pct(failed, failed + ext.statuses.get("ok", 0))


def _print_llm(mode: str, ext, reasons: Counter) -> None:
    u = ext.usage
    print(f"parser: {mode}  model: {ext.model}")
    print(f"llm calls: {u.calls}  cache hits: {u.cache_hits}  llm_failed: {ext.statuses.get('llm_failed', 0)}"
          f" ({_llm_fail_pct(ext):.1f}% of rows sent)  skipped: {ext.statuses.get('skipped', 0)}")
    if mode == "agree":
        why = "  ".join(f"{k}={v}" for k, v in sorted(reasons.items())) or "none"
        print(f"disagreements: {why}")
    print(f"tokens: input {u.input_tokens}  output {u.output_tokens}  cache read "
          f"{u.cache_read_input_tokens}  cache write {u.cache_creation_input_tokens}")
    cost = u.cost(ext.model)
    print(f"estimated cost: ${cost:.4f}" if cost is not None else "estimated cost: unknown model")


if __name__ == "__main__":
    sys.exit(main())
