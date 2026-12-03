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
                     "text": None if i == 3 else f"m{i}", "media": "photo" if i == 3 else None, "reply_to": None})
    msgs.append({"id": 99, "date": "2025-03-01T15:00:00+00:00", "text": "old", "media": None, "reply_to": None})
    hist = {"other": msgs, "2k": msgs, "rc": msgs[:15], "optiont1": msgs[10:]}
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
        assert n.split("_")[0] in ("2k", "rc", "optiont1")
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


def test_media_only_message_written_with_empty_text(tmp_path):
    h = _history(tmp_path)
    label_days.main(["--history", str(h), "--labels-dir", str(tmp_path / "o"), "--n", "1000", "--seed", "1"])
    rows = []
    for p in (tmp_path / "o").glob("2k_2026-03-03.csv"):
        rows = list(csv.DictReader(open(p, newline="")))
    assert [r["text"] for r in rows if r["message_id"] == "3"] == [""]


def _write(d, rows):
    d.mkdir(exist_ok=True)
    with open(d / "x_2026-01-01.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["message_id", "text", "label"])
        w.writerows(rows)


def test_main_incomplete_cases(tmp_path, capsys):
    assert score_parser.main(["--labels-dir", str(tmp_path / "missing")]) == 2
    _write(tmp_path / "u", [[1, "hi", "none"], [2, "yo", ""]])
    assert score_parser.main(["--labels-dir", str(tmp_path / "u")]) == 2
    _write(tmp_path / "n", [[1, "hi", "none"]])  # no labelled entries
    assert score_parser.main(["--labels-dir", str(tmp_path / "n")]) == 2
    assert "INCOMPLETE" in capsys.readouterr().out


def test_main_pass_fail_exit_codes(tmp_path, capsys):
    good = "Sell SPX 6000P today, buy SPX 5990P collect 6.10"
    entry = score_parser.parse(good)
    assert entry, "parser should read the synthetic alert"
    e = entry[0]
    lab = f"entry:{e.underlying} {e.short:g}/{e.long:g}{e.right} {e.expiry_rule} {e.credit:.2f}"
    _write(tmp_path / "p", [[1, good, lab]])
    assert score_parser.main(["--labels-dir", str(tmp_path / "p")]) == 0
    out = capsys.readouterr().out
    assert "PASS" in out and "N/A" in out
    _write(tmp_path / "f", [[1, good, lab], [2, "nothing here", "entry:SPX 1/2P today 1.00"]])
    assert score_parser.main(["--labels-dir", str(tmp_path / "f")]) == 1
    assert "FAIL" in capsys.readouterr().out


def test_malformed_labels_name_file_and_id_not_text(tmp_path, capsys):
    for i, bad in enumerate(["entry:SPX nostrikes today 1.00", "entry:SPX 1/2P today", "bogus:xyz", "exit:weird -"]):
        d = tmp_path / f"m{i}"
        _write(d, [[77, "SECRET TEXT", bad]])
        assert score_parser.main(["--labels-dir", str(d)]) == 2
        err = capsys.readouterr().err
        assert "x_2026-01-01.csv" in err and "77" in err and "SECRET" not in err and bad not in err


class _FakeLlm:
    """Fake Anthropic client: messages.parse returns a canned Extraction per call."""

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.messages = self
        self.calls = 0

    def parse(self, **kw):
        from types import SimpleNamespace
        self.calls += 1
        usage = SimpleNamespace(input_tokens=1000, output_tokens=100, cache_read_input_tokens=5000,
                                cache_creation_input_tokens=0)
        return SimpleNamespace(stop_reason="end_turn", usage=usage, parsed_output=self.outputs.pop(0))


def _llm_dir(tmp_path):
    good = "Sell SPX 6000P today, buy SPX 5990P collect 6.10"
    _write(tmp_path / "l", [[1, good, "entry:SPX 6000/5990P today 6.10"], [2, "SECRET TEXT", "none"]])
    return tmp_path / "l", good


def test_main_llm_and_agree_with_fake_client(tmp_path, capsys, monkeypatch):
    from desk.alerts_llm import Extraction, LlmEntry
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-key")
    d, _ = _llm_dir(tmp_path)
    ent = LlmEntry(kind="entry", underlying="SPX", right="P", short=6000, long=5990,
                   expiry_rule="today", credit=6.10, flags=[])
    cache = tmp_path / "cache.jsonl"
    fake = _FakeLlm([Extraction(alerts=[ent]), Extraction(alerts=[ent])])
    rc = score_parser.main(["--labels-dir", str(d), "--parser", "llm", "--cache", str(cache)], client=fake)
    out = capsys.readouterr().out
    assert rc == 1 and fake.calls == 2           # the second row's LLM entry is a false one
    assert "false entries: 1" in out and "llm_failed: 0" in out
    assert "tokens: input 2000  output 200  cache read 10000" in out and "estimated cost: $" in out
    assert "SECRET" not in out and "Sell" not in out
    # agree mode re-uses the cache: no new calls, the LLM-only entry is not traded
    fake2 = _FakeLlm([])
    rc = score_parser.main(["--labels-dir", str(d), "--parser", "agree", "--cache", str(cache)], client=fake2)
    out = capsys.readouterr().out
    assert rc == 0 and fake2.calls == 0 and "PASS" in out
    assert "disagreements: llm_only_entry=1" in out and "cache hits: 2" in out


def test_main_llm_needs_key(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    d, _ = _llm_dir(tmp_path)
    for mode in ("llm", "agree"):
        assert score_parser.main(["--labels-dir", str(d), "--parser", mode], client=_FakeLlm([])) == 2
        cap = capsys.readouterr()
        assert "ANTHROPIC_API_KEY" in cap.err and cap.out == ""


class _FailLlm(_FakeLlm):
    def parse(self, **kw):
        self.calls += 1
        raise RuntimeError("down")


def test_main_llm_failures_over_2pct_incomplete(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-key")
    d, _ = _llm_dir(tmp_path)
    rc = score_parser.main(["--labels-dir", str(d), "--parser", "llm"], client=_FailLlm([]))
    out = capsys.readouterr().out
    assert rc == 2 and "llm_failed: 2" in out and "INCOMPLETE" in out and "PASS" not in out


def test_main_max_cost_stops(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-key")
    d, _ = _llm_dir(tmp_path)
    fake = _FakeLlm([])
    rc = score_parser.main(["--labels-dir", str(d), "--parser", "agree", "--max-cost", "0"], client=fake)
    cap = capsys.readouterr()
    assert rc == 2 and fake.calls == 0 and "--max-cost" in cap.err and "SECRET" not in cap.err + cap.out
    rc = score_parser.main(["--labels-dir", str(d), "--parser", "llm", "--model", "nope"], client=fake)
    assert rc == 2 and "price" in capsys.readouterr().err
