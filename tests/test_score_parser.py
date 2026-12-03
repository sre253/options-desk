import csv
import importlib.util
import json
import sys
from pathlib import Path

from desk.alerts_rc import EntryAlert, ExitAlert

ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


score_parser = _load("score_parser")
label_days = _load("label_days")


def _entry(short, long, right="P", credit=6.10, und="SPX", rule="today"):
    return EntryAlert(und, right, short, long, rule, credit, frozenset())


def test_score_counts():
    parsed = {
        "a": [_entry(6000, 5990)],   # labelled and parsed -> matched
        "b": [],                     # labelled, not parsed -> missed
        "c": [_entry(6100, 6110, "C")],  # parsed, labelled none -> false
    }
    rows = [
        {"text": "a", "label": "entry:SPX 6000/5990P today 6.10"},
        {"text": "b", "label": "entry:SPX 6050/6040P today 5.00"},
        {"text": "c", "label": "none"},
        {"text": "d", "label": ""},
        {"text": "e", "label": "image"},
    ]
    r = score_parser.score(rows, parse_fn=lambda t: parsed.get(t, []))
    assert (r["matched"], r["missed"], r["false"]) == (1, 1, 1)
    assert r["unlabelled"] == 1 and r["images"] == 1 and r["duplicates"] == 1  # row c parsed more than labelled


def test_dash_credit_and_duplicates_and_exits():
    rows = [
        {"text": "a", "label": "entry:SPX 6000/5990P today -"},
        {"text": "x", "label": "exit:strikes 6000/5990P | exit:underlying_side SPX C | exit:generic -"},
        {"text": "y", "label": "exit:strikes 1/2P"},
    ]
    parsed = {
        "a": [_entry(6000, 5990, credit=None), _entry(6000, 5990, credit=None)],
        "x": [ExitAlert("strikes", "SPX", "P", 6000, 5990, None),
              ExitAlert("underlying_side", "SPX", "C", None, None, None),
              ExitAlert("generic", None, None, None, None, None)],
        "y": [],
    }
    r = score_parser.score(rows, parse_fn=lambda t: parsed[t])
    assert r["matched"] == 1 and r["false"] == 1 and r["duplicates"] == 1
    assert (r["exits_labelled"], r["exits_linked"]) == (4, 3)


def _history(tmp_path):
    msgs = []
    for i in range(1, 31):
        msgs.append({"id": i, "date": f"2026-03-{i:02d}T15:00:00+00:00",
                     "text": f"m{i}", "media": None, "reply_to": None})
    msgs.append({"id": 99, "date": "2025-03-01T15:00:00+00:00", "text": "old", "media": None, "reply_to": None})
    hist = {"2k": msgs, "rc": msgs[:15], "optiont1": msgs[10:]}
    p = tmp_path / "h.json"
    p.write_text(json.dumps(hist))
    return p


def test_label_days_deterministic(tmp_path):
    h = _history(tmp_path)
    for d in ("a", "b"):
        label_days.main(["--history", str(h), "--labels-dir", str(tmp_path / d), "--n", "5", "--seed", "7"])
    fa = sorted(p.name for p in (tmp_path / "a").iterdir())
    fb = sorted(p.name for p in (tmp_path / "b").iterdir())
    assert fa == fb and len(fa) == 5
    for n in fa:
        assert (tmp_path / "a" / n).read_text() == (tmp_path / "b" / n).read_text()
        assert n.split("_")[1].startswith("2026-")
    with open(tmp_path / "a" / fa[0], newline="") as f:
        rows = list(csv.DictReader(f))
    assert [r["label"] for r in rows] == [""] * len(rows)
    ids = [int(r["message_id"]) for r in rows]
    assert ids == sorted(ids)


def test_multi_entry_labels_joined():
    rows = [{"text": "t", "label": "entry:SPX 6000/5990P today 6.10 | entry:SPX 6100/6110C today 5.00"}]
    parsed = [_entry(6000, 5990), _entry(6100, 6110, "C", 5.00)]
    r = score_parser.score(rows, parse_fn=lambda t: parsed)
    assert (r["matched"], r["missed"], r["false"]) == (2, 0, 0)
